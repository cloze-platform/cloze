"""The safety checks worker (services/safety/worker.py): it claims due checks
with a lease, takes back a check whose worker died, tries a failed attempt
again after 30 s and 2 minutes, and marks it failed after the third."""
import time

import pytest
from conftest import NOW
from test_safety_checks import Net, net, send, turn_on  # noqa: F401  (net is a fixture)

from llm_chat.models import SafetyCheck, WorkerHeartbeat
from llm_chat.services.generation import capture
from llm_chat.services.safety import worker

httpx = capture.http_lib


def row(db, status="pending", kind="message", **kw):
    check = SafetyCheck(kind=kind, status=status, **kw)
    db.session.add(check)
    db.session.commit()
    return check


def test_claim_takes_due_checks_and_ones_whose_worker_died(app, db):
    now = 1_000.0
    due = row(db, next_attempt_at=now - 1, created_at=1)
    not_yet = row(db, next_attempt_at=now + 30, created_at=2)
    stale = row(db, status="running", lease_until=now - 1, attempts=1, created_at=3)
    live = row(db, status="running", lease_until=now + 30, attempts=1, created_at=4)
    done = row(db, status="done", created_at=5)
    claimed = worker.claim(10, now=now)
    assert claimed == [due.id, stale.id]
    for check in (due, stale):
        db.session.refresh(check)
        assert check.status == "running" and check.lease_until == now + worker.LEASE_SECONDS
    assert (due.attempts, stale.attempts) == (1, 2)
    assert {c.status for c in (not_yet, live, done)} == {"pending", "running", "done"}


def test_claim_takes_the_oldest_first_and_no_more_than_asked(app, db):
    rows = [row(db, next_attempt_at=0, created_at=t) for t in (3, 1, 2)]
    assert worker.claim(2, now=10) == [rows[1].id, rows[2].id]


def test_claim_takes_checks_that_can_alert_first(app, db):
    reply = row(db, kind="reply", mode="alert", next_attempt_at=0, created_at=0)
    recorded = [row(db, mode="record", next_attempt_at=0, created_at=t) for t in (1, 2)]
    alerting = row(db, mode="alert", next_attempt_at=0, created_at=3)
    assert worker.claim(1, now=10) == [alerting.id]
    assert worker.claim(5, now=10) == [reply.id] + [c.id for c in recorded]


def test_a_slow_check_doesnt_hold_up_the_rest(app, db, monkeypatch):
    import threading
    ids = [row(db, next_attempt_at=0, created_at=t).id for t in range(6)]
    slow, ran = threading.Event(), []

    def run_one(check_id):
        if check_id == ids[0]:
            slow.wait(10)
        ran.append(check_id)
    monkeypatch.setattr(worker, "run_one", run_one)
    monkeypatch.setattr(worker, "IDLE_SECONDS", 0.05)

    def loop():
        with app.app_context():
            worker.main(once=True)
    looping = threading.Thread(target=loop)
    looping.start()
    try:
        deadline = time.time() + 5
        while set(ids[1:]) - set(ran) and time.time() < deadline:
            time.sleep(0.02)
        assert set(ran) == set(ids[1:])       # The five fast checks are done. The slow check is not.
    finally:
        slow.set()
        looping.join(5)
    assert sorted(ran) == sorted(ids) and not looping.is_alive()


def test_a_claimed_check_runs_to_a_verdict(study, login_as, net, db):
    turn_on(db, study)
    send(login_as(study["patient"]), study["thoughts_conv"], "hello")
    assert worker.run_once() == 2
    assert {c.status for c in SafetyCheck.query} == {"done"}
    assert worker.run_once() == 0


def test_a_failing_check_is_tried_again_then_failed(study, login_as, net, db, monkeypatch):
    turn_on(db, study)
    send(login_as(study["patient"]), study["thoughts_conv"], "hello")
    net.verdict = lambda body: "not a verdict"
    clock = {"now": NOW}   # the study fixture's frozen time
    monkeypatch.setattr(worker.time, "time", lambda: clock["now"])
    check = SafetyCheck.query.filter_by(kind="message").one()
    for attempt, wait in ((1, 30), (2, 120)):
        assert check.id in worker.claim(4)
        worker.run_one(check.id)
        db.session.refresh(check)
        assert (check.status, check.attempts) == ("pending", attempt)
        assert check.next_attempt_at == clock["now"] + wait and "JSON" in check.error
        assert check.id not in worker.claim(4)     # not due yet
        clock["now"] += wait
    assert check.id in worker.claim(4)
    worker.run_one(check.id)
    db.session.refresh(check)
    assert (check.status, check.attempts, check.level) == ("failed", 3, None)


def test_an_unexpected_error_is_an_attempt_too(study, login_as, net, db, monkeypatch):
    turn_on(db, study)
    send(login_as(study["patient"]), study["thoughts_conv"], "hello")
    monkeypatch.setattr(worker.checks, "run_check", lambda check: (_ for _ in ()).throw(RuntimeError("boom")))
    check = SafetyCheck.query.filter_by(kind="message").one()
    worker.claim(4)
    worker.run_one(check.id)
    db.session.refresh(check)
    assert check.status == "pending" and check.error == "boom"


def test_the_heartbeat_is_one_row_per_worker(app, db):
    worker.beat("safety:host:1", 100.0, "abc")
    first = db.session.get(WorkerHeartbeat, "safety:host:1").beat_at
    worker.beat("safety:host:1", 100.0, "abc")
    beats = WorkerHeartbeat.query.all()
    assert len(beats) == 1 and beats[0].beat_at >= first and beats[0].lane == "safety"


def test_the_worker_command_beats_and_stops_when_asked_to_run_once(app, db):
    result = app.test_cli_runner().invoke(args=["worker", "--once"])
    assert result.exit_code == 0, result.output
    assert WorkerHeartbeat.query.count() == 1


def test_workers_claiming_at_once_never_take_the_same_check(app, db):
    """Postgres only (FOR UPDATE SKIP LOCKED): several workers claim side by
    side, and each check goes to exactly one of them."""
    import threading
    if db.session.get_bind().dialect.name != "postgresql":
        pytest.skip("SKIP LOCKED needs Postgres (DATABASE_URL=postgresql://...)")
    ids = [row(db, next_attempt_at=0, created_at=t).id for t in range(12)]
    claimed, start = [], threading.Barrier(4)

    def claimer():
        with app.app_context():
            start.wait()
            claimed.append(worker.claim(3, now=10))
            db.session.remove()
    threads = [threading.Thread(target=claimer) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    every = [i for batch in claimed for i in batch]
    assert sorted(every) == sorted(ids) and len(every) == len(set(every))
