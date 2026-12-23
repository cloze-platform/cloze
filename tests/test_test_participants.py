"""Test participants (services/test_participants.py): a researcher's own
accounts for trying the study as participants get it. Always the study as it's
saved, every group open, Start over, and kept out of the study's data."""

import time

import pytest

from llm_chat.models import (ChatTemplate, ChatWindow, Conversation, FlowChat, FlowPhase,
                             ProviderFeatureFlags, StudyFlow, User)
from llm_chat.models.study_flow import FlowEnrollment
from llm_chat.services import test_participants
from llm_chat.services.conversation_end import end
from conftest import safety_plan_off

PASSWORD = "Testing-Pass1"


def add_test(design, login_as, password=PASSWORD):
    resp = login_as(design.provider).post("/api/provider/study/test-participants", json={"password": password})
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()


def windows_of(user_id):
    return ChatWindow.query.filter_by(patient_id=user_id, visible=True).order_by(ChatWindow.id).all()


def exercises_of(user_id):
    """{flow chat id: the participant's visible copy}."""
    return {t.flow_chat_id: t for w in windows_of(user_id)
            for t in ChatTemplate.query.filter_by(window_id=w.id, visible=True)}


def open_page(login_as, user):
    """What a page load does for the participant (participant_nav.build)."""
    resp = login_as(user).get("/api/windows/current")
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def start(login_as, user, template_id):
    resp = login_as(user).post("/api/windows/start_conversation", json={"template_id": template_id})
    assert resp.status_code == 200, resp.get_json()
    conversation_id = resp.get_json()["conversation_id"]
    login_as(user).post(f"/api/conversation/{conversation_id}/consent", json={})
    return conversation_id


@pytest.fixture
def dated_and_repeating(db, design):
    """A dated group (days 7 to 14) and a repeating one (every 7 days, 4 times),
    each with an exercise."""
    phased = StudyFlow(provider_id=design.provider.id, name="Dated groups", flow_type="phased")
    recurring = StudyFlow(provider_id=design.provider.id, name="Weekly check-in", flow_type="recurring",
                          cadence_days=7, cycle_count=4)
    db.session.add_all([phased, recurring])
    db.session.flush()
    week2 = FlowPhase(flow_id=phased.id, name="Week 2", start_day=7, end_day=14, order_index=0)
    weekly = FlowPhase(flow_id=recurring.id, name="Check-in", order_index=0)
    db.session.add_all([week2, weekly])
    db.session.flush()
    db.session.add_all([FlowChat(phase_id=week2.id, title="Thought records", model_id=design.model.id, order_index=0),
                        FlowChat(phase_id=weekly.id, title="How was your week?", model_id=design.model.id,
                                 order_index=0)])
    db.session.commit()
    return phased, recurring


# ── Adding one ─────────────────────────────────────────────────

def test_a_test_participant_is_in_the_whole_study_with_every_group_open(db, design, login_as, dated_and_repeating):
    made = add_test(design, login_as)
    assert made["username"] == "provTest01" and made["password"] == PASSWORD
    user = db.session.get(User, made["id"])
    assert user.is_test and user.is_test_participant and user.check_password(PASSWORD)

    windows = windows_of(user.id)
    # One window per group, the repeating group once, every one open now.
    assert sorted(w.phase_id for w in windows) == sorted(
        [design.phase.id] + [f.phases[0].id for f in dated_and_repeating])
    assert all(w.compute_status() == "active" for w in windows)
    assert {t.title for t in exercises_of(user.id).values()} == {"Meet Sky", "Thought records", "How was your week?"}
    assert {e.flow_id for e in FlowEnrollment.query.filter_by(patient_id=user.id)} == {
        design.flow.id, *(f.id for f in dated_and_repeating)}


def test_its_password_is_made_when_none_is_given_and_checked_when_one_is(db, design, login_as):
    made = add_test(design, login_as, password="")
    assert len(made["password"]) >= 12 and db.session.get(User, made["id"]).check_password(made["password"])
    resp = login_as(design.provider).post("/api/provider/study/test-participants", json={"password": "short"})
    assert resp.status_code == 400
    assert add_test(design, login_as)["username"] == "provTest02"


def test_only_researchers_add_test_participants(design, login_as):
    resp = login_as(design.patient).post("/api/provider/study/test-participants", json={})
    assert resp.status_code in (302, 403)


# ── Always the study as it's saved ─────────────────────────────

def test_it_gets_each_change_at_its_next_page_load_but_a_participant_keeps_their_copy(db, design, login_as):
    design.enroll()
    test = db.session.get(User, add_test(design, login_as)["id"])
    design.chat.custom_system_prompt = "New instructions"
    design.chat.max_messages = 12
    db.session.commit()

    open_page(login_as, test)
    mine = exercises_of(test.id)[design.chat.id]
    assert (mine.custom_system_prompt, mine.max_messages) == ("New instructions", 12)
    theirs = exercises_of(design.patient.id)[design.chat.id]
    assert (theirs.custom_system_prompt, theirs.max_messages) == (None, None)


def test_new_exercises_and_groups_appear_and_deleted_ones_go(db, design, login_as):
    test = db.session.get(User, add_test(design, login_as)["id"])
    new_phase = FlowPhase(flow_id=design.flow.id, name="Next steps", order_index=1)
    db.session.add(new_phase)
    db.session.flush()
    db.session.add(FlowChat(phase_id=new_phase.id, title="Meet Star", model_id=design.model.id, order_index=0))
    db.session.commit()
    open_page(login_as, test)
    assert {t.title for t in exercises_of(test.id).values()} == {"Meet Sky", "Meet Star"}

    resp = login_as(design.provider).delete(f"/api/provider/chats/{design.chat.id}", json={})
    assert resp.status_code == 200, resp.get_json()
    resp = login_as(design.provider).delete(f"/api/provider/phases/{new_phase.id}", json={})
    assert resp.status_code == 200, resp.get_json()
    open_page(login_as, test)
    assert exercises_of(test.id) == {}


def test_its_groups_stay_open(db, design, login_as):
    test = db.session.get(User, add_test(design, login_as)["id"])
    window = windows_of(test.id)[0]
    window.end_date = time.time() - 60
    window.status = "report_ready"
    db.session.commit()
    open_page(login_as, test)
    assert windows_of(test.id)[0].compute_status() == "active"


def test_a_test_participant_doesnt_keep_a_flow_from_being_deleted(db, design, login_as):
    add_test(design, login_as)
    resp = login_as(design.provider).delete(f"/api/provider/flows/{design.flow.id}", json={})
    assert resp.status_code == 200, resp.get_json()
    assert db.session.get(StudyFlow, design.flow.id) is None


# ── Start over ─────────────────────────────────────────────────

def test_start_over_ends_the_conversation_and_starts_one_with_the_exercise_as_saved(db, design, login_as):
    test = db.session.get(User, add_test(design, login_as)["id"])
    first = start(login_as, test, exercises_of(test.id)[design.chat.id].id)
    design.chat.custom_system_prompt = "Answer as Sky, briefly."
    db.session.commit()

    resp = login_as(test).post(f"/api/conversations/{first}/start-over", json={})
    assert resp.status_code == 201, resp.get_json()
    fresh = db.session.get(Conversation, resp.get_json()["conversation_id"])
    old = db.session.get(Conversation, first)
    assert old.end_reason == Conversation.RESTARTED and old.ended_at is not None
    assert "Answer as Sky, briefly." in fresh.system_prompt_content
    assert fresh.consent_provided and fresh.template_id == old.template_id

    # The exercise now opens the new conversation, and the old one takes no more messages.
    template = open_page(login_as, test)[0]["templates"][0]
    assert template["conversation_id"] == fresh.id
    resp = login_as(test).post(f"/api/conversation/{first}/message",
                               json={"message": "hello", "client_message_id": "start-over-0001"})
    assert resp.status_code == 403 and resp.get_json()["end_reason"] == Conversation.RESTARTED
    # Starting the exercise again finds the new conversation, not a third one.
    resp = login_as(test).post("/api/windows/start_conversation", json={"template_id": fresh.template_id})
    assert resp.get_json()["conversation_id"] == fresh.id


def test_start_over_works_on_an_exercise_that_has_ended(db, design, login_as):
    test = db.session.get(User, add_test(design, login_as)["id"])
    first = start(login_as, test, exercises_of(test.id)[design.chat.id].id)
    old = db.session.get(Conversation, first)
    end(old, Conversation.TURN_LIMIT, at=1000.0)
    db.session.commit()

    resp = login_as(test).post(f"/api/conversations/{first}/start-over", json={})
    assert resp.status_code == 201, resp.get_json()
    fresh = resp.get_json()["conversation_id"]
    db.session.expire_all()
    old = db.session.get(Conversation, first)
    assert (old.end_reason, old.ended_at) == (Conversation.RESTARTED, 1000.0)
    assert open_page(login_as, test)[0]["templates"][0]["conversation_id"] == fresh


def test_only_a_test_participant_starts_over_and_only_its_own_conversation(db, design, login_as):
    design.enroll()
    safety_plan_off(design.provider.id)
    db.session.commit()
    real = start(login_as, design.patient, exercises_of(design.patient.id)[design.chat.id].id)
    assert login_as(design.patient).post(f"/api/conversations/{real}/start-over", json={}).status_code == 404
    test = db.session.get(User, add_test(design, login_as)["id"])
    assert login_as(test).post(f"/api/conversations/{real}/start-over", json={}).status_code == 404
    mine = start(login_as, test, exercises_of(test.id)[design.chat.id].id)
    assert login_as(test).post(f"/api/conversations/{mine}/start-over", json={}).status_code == 201
    assert login_as(test).post(f"/api/conversations/{mine}/start-over", json={}).status_code == 404


# ── The safety plan, and Guard ─────────────────────────────────

def test_a_test_participant_isnt_held_up_by_a_required_safety_plan(db, design, login_as):
    design.enroll()
    blocked = login_as(design.patient).post("/api/windows/start_conversation", json={
        "template_id": exercises_of(design.patient.id)[design.chat.id].id})
    assert blocked.status_code == 403
    test = db.session.get(User, add_test(design, login_as)["id"])
    start(login_as, test, exercises_of(test.id)[design.chat.id].id)


def test_a_guard_alert_from_a_test_participant_says_so(db, design, login_as, monkeypatch):
    from llm_chat.services import guard, notifications
    sent = []
    monkeypatch.setattr(notifications, "send_guard_email", lambda *a, **kw: sent.append(kw))
    db.session.add(ProviderFeatureFlags(provider_id=design.provider.id, guard_enabled=True,
                                        guard_keywords='["hopeless"]', guard_notify_email="team@example.test"))
    db.session.commit()
    test = db.session.get(User, add_test(design, login_as)["id"])
    conversation = db.session.get(Conversation, start(login_as, test, exercises_of(test.id)[design.chat.id].id))
    assert guard.scan_and_escalate(test, conversation, "I feel hopeless") is not None
    assert sent[-1]["test"] is True
    assert notifications.TEST_NOTE in notifications._text_body("u", test=True)
    assert notifications.TEST_NOTE not in notifications._html_body("u")


# ── Kept out of the study's data ───────────────────────────────

def test_the_participant_list_and_who_a_change_reaches_leave_it_out(db, design, login_as):
    test = add_test(design, login_as)
    researcher = login_as(design.provider)
    names = [p["username"] for p in researcher.get("/api/provider/study/participants").get_json()["participants"]]
    assert names == ["pt"]
    reach = researcher.get(f"/api/provider/chats/{design.chat.id}/reach?fields=title").get_json()
    assert reach["participants"] == 0
    listed = researcher.get("/api/provider/study/test-participants").get_json()["test_participants"]
    assert [t["username"] for t in listed] == [test["username"]]


def test_the_admin_total_leaves_it_out(db, design, login_as, make_user):
    add_test(design, login_as)
    admin = make_user("admin", role="admin")
    assert login_as(admin).get("/api/admin/stats").get_json()["total_patients"] == 1


def test_its_windows_get_no_scheduled_reports(db, design, login_as, monkeypatch):
    from llm_chat.services import report_utils
    made = []
    monkeypatch.setattr(report_utils.UnifiedReportGenerator, "save_report",
                        staticmethod(lambda window_id, report_type: made.append(window_id)))
    test = db.session.get(User, add_test(design, login_as)["id"])
    window = windows_of(test.id)[0]
    window.end_date = time.time() - 60
    db.session.commit()
    assert window.id in report_utils.finalize_expired_windows()
    assert made == [] and db.session.get(ChatWindow, window.id).status == "report_ready"


def test_removing_one_stops_it_signing_in_and_hides_its_groups(db, design, login_as):
    made = add_test(design, login_as)
    researcher = login_as(design.provider)
    assert researcher.delete(f"/api/provider/study/test-participants/{made['id']}", json={}).status_code == 200
    user = db.session.get(User, made["id"])
    assert not user.visible and windows_of(user.id) == []
    assert researcher.get("/api/provider/study/test-participants").get_json()["test_participants"] == []
    # Only test participants, and only the researcher's own.
    assert researcher.delete(f"/api/provider/study/test-participants/{design.patient.id}",
                             json={}).status_code == 404


def test_sync_leaves_real_participants_alone(db, design):
    design.enroll()
    assert test_participants.sync(design.patient) is False


def test_the_pages_say_test_participant_and_offer_start_over(db, design, login_as, v2):
    safety_plan_off(design.provider.id)
    db.session.commit()
    design.enroll()
    test = db.session.get(User, add_test(design, login_as)["id"])
    home = login_as(test).get("/dashboard").get_data(as_text=True)
    assert "Test participant." in home and "data-start-over" not in home
    mine = start(login_as, test, exercises_of(test.id)[design.chat.id].id)
    page = login_as(test).get(f"/exercise/{mine}").get_data(as_text=True)
    assert f'data-start-over="{mine}"' in page and "participant/start-over.js" in page
    # In the exercise's header, so it stays in reach however long the chat is.
    assert page.index("<header") < page.index("data-start-over") < page.index("</header>")

    theirs = start(login_as, design.patient, exercises_of(design.patient.id)[design.chat.id].id)
    page = login_as(design.patient).get(f"/exercise/{theirs}").get_data(as_text=True)
    assert "Test participant." not in page and "data-start-over" not in page
