"""The worker that runs safety checks (.docs/roadmap/safety-checks.md, "How a
check runs"): its own process (`flask --app llm_chat worker`, an ECS service
in production), so a slow provider never ties up the web tier's request
threads and a deploy can't lose a check.

The loop is thin; the library is what tests call:
- claim() takes due checks with a lease: pending ones whose time has come,
  and running ones whose lease ran out (a worker that died mid-check).
  On Postgres, FOR UPDATE SKIP LOCKED, so several workers never take the same
  check; on SQLite, a plain transaction (one worker).
- run_one() runs a claimed check. A failed attempt is tried again after 30 s
  and then 2 minutes; after the third it's failed, and the admin dashboard
  says so (and can try failed checks again).
- beat() says the worker is alive, every 15 s.
"""
import os
import socket
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait

from flask import current_app
from sqlalchemy import and_, case, or_

from ...extensions import db
from ...models import SafetyCheck, WorkerHeartbeat
from . import checks

LANE = "safety"
LEASE_SECONDS = 60
RETRY_AFTER = (30, 120)        # after the 1st and 2nd failed attempts
MAX_ATTEMPTS = 3
BEAT_SECONDS = 15
IDLE_SECONDS = 2
THREADS = 4


def claim(limit, now=None):
    """Claim up to limit due checks, ones that can alert first, then oldest
    first; returns their ids. Commits."""
    now = time.time() if now is None else now
    can_alert = and_(SafetyCheck.kind == SafetyCheck.KIND_MESSAGE, SafetyCheck.mode == SafetyCheck.MODE_ALERT)
    query = (SafetyCheck.query
             .filter(or_(and_(SafetyCheck.status == SafetyCheck.PENDING,
                              or_(SafetyCheck.next_attempt_at.is_(None), SafetyCheck.next_attempt_at <= now)),
                         and_(SafetyCheck.status == SafetyCheck.RUNNING, SafetyCheck.lease_until < now)))
             .order_by(case((can_alert, 0), else_=1), SafetyCheck.created_at, SafetyCheck.id).limit(limit))
    if db.session.get_bind().dialect.name == "postgresql":
        query = query.with_for_update(skip_locked=True)
    rows = query.all()
    for row in rows:
        row.status, row.lease_until, row.attempts = SafetyCheck.RUNNING, now + LEASE_SECONDS, row.attempts + 1
    db.session.commit()
    return [row.id for row in rows]


def _give_up_or_retry(check_id, error):
    check = db.session.get(SafetyCheck, check_id)
    if check is None or check.status != SafetyCheck.RUNNING:
        return
    check.error, check.lease_until = str(error)[:2000], None
    if check.attempts >= MAX_ATTEMPTS:
        check.status = SafetyCheck.FAILED
    else:
        check.status = SafetyCheck.PENDING
        check.next_attempt_at = time.time() + RETRY_AFTER[min(check.attempts, len(RETRY_AFTER)) - 1]
    db.session.commit()


def run_one(check_id):
    """Run one claimed check. Never raises: a failed attempt is scheduled
    again, or the check is marked failed."""
    check = db.session.get(SafetyCheck, check_id)
    if check is None or check.status != SafetyCheck.RUNNING:
        return
    try:
        checks.run_check(check)
    except Exception as e:   # a CheckError, or anything else that went wrong
        db.session.rollback()
        if not isinstance(e, checks.CheckError):
            current_app.logger.exception("Safety check %s failed unexpectedly", check_id)
        _give_up_or_retry(check_id, e)


def beat(name, started_at, version=None):
    row = db.session.get(WorkerHeartbeat, name)
    if row is None:
        row = WorkerHeartbeat(name=name, lane=LANE, started_at=started_at, beat_at=time.time(), version=version)
        db.session.add(row)
    row.beat_at = time.time()
    db.session.commit()


def run_once():
    """Claims the due checks and runs them in this thread, one at a time.
    Returns the number of claimed checks."""
    ids = claim(THREADS)
    for check_id in ids:
        run_one(check_id)
    return len(ids)


def fill(pool, running):
    """Starts due checks on the free threads of the pool. Returns the checks
    that are not done and the number of claimed checks."""
    running = {f for f in running if not f.done()}
    free = THREADS - len(running)
    ids = claim(free) if free > 0 else []
    app = current_app._get_current_object()

    def work(check_id):
        with app.app_context():
            try:
                run_one(check_id)
            finally:
                db.session.remove()
    return running | {pool.submit(work, check_id) for check_id in ids}, len(ids)


def main(once=False):
    """The worker's loop. once: run what's due now and stop (for checks)."""
    name = f"{LANE}:{socket.gethostname()}:{os.getpid()}"
    started = time.time()
    version = os.environ.get("CLOZE_IMAGE_TAG") or None
    print(f"Safety checks worker {name} started", flush=True)
    last_beat, running = 0, set()
    with ThreadPoolExecutor(max_workers=THREADS, thread_name_prefix="safety") as pool:
        while True:
            if time.time() - last_beat >= BEAT_SECONDS:
                try:
                    beat(name, started, version)
                except Exception:
                    db.session.rollback()
                    current_app.logger.exception("Safety worker: heartbeat failed")
                last_beat = time.time()
            try:
                running, claimed = fill(pool, running)
            except Exception:
                db.session.rollback()
                current_app.logger.exception("Safety worker: claiming checks failed")
                claimed = 0
            if once and not running:
                return
            if claimed:
                continue
            if running:      # Wait until a thread is free or a check is due.
                wait(running, timeout=IDLE_SECONDS, return_when=FIRST_COMPLETED)
            else:
                time.sleep(IDLE_SECONDS)
