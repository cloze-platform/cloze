"""Copies nobody has started follow the exercise (services/exercise_copies.py,
.docs/roadmap/study-records.md section 1). Conversations already started keep
what they started with; copies in a closed group stay as they were offered."""
import json
import time

import pytest

from llm_chat.extensions import db
from llm_chat.models import AuditLog, ChatTemplate, ChatWindow, Conversation, Model, ProviderPatient
from llm_chat.services import exercise_copies, reach, test_participants

DAY = 24 * 60 * 60


def copy_of(patient, chat):
    return (ChatTemplate.query.join(ChatWindow).filter(ChatWindow.patient_id == patient.id,
                                                       ChatTemplate.flow_chat_id == chat.id).one())


def begin(template):
    """Start the exercise, as opening it does: a conversation, nothing sent."""
    db.session.add(Conversation(user_id=template.window.patient_id, title=template.title,
                                model_id=template.model_id, window_id=template.window_id,
                                template_id=template.id, system_prompt_content="P"))
    db.session.commit()


@pytest.fixture
def enrolled(design, make_user):
    """The design with two participants enrolled: design.patient and design.second."""
    second = make_user("pt-second")
    db.session.add(ProviderPatient(provider_id=design.provider.id, patient_id=second.id))
    db.session.commit()
    design.enroll()
    design.enroll(second)
    design.second = second
    return design


def save(login_as, design, **fields):
    resp = login_as(design.provider).put(f"/api/provider/chats/{design.chat.id}", json=fields)
    assert resp.status_code == 200, resp.get_json()
    return resp


def test_every_copied_setting_follows_until_the_exercise_is_started(enrolled, login_as):
    other_model = Model(name="other-model", provider="local", model_identifier="other")
    db.session.add(other_model)
    db.session.commit()
    begin(copy_of(enrolled.patient, enrolled.chat))

    save(login_as, enrolled, title="Meet Sky again", purpose="Say hello", model_id=other_model.id,
         custom_system_prompt="Be kind.", max_messages=12, order_index=3)

    waiting = copy_of(enrolled.second, enrolled.chat)
    assert exercise_copies.values(enrolled.chat) == {
        "title": "Meet Sky again", "purpose": "Say hello", "model_id": other_model.id, "system_prompt_id": None,
        "custom_system_prompt": "Be kind.", "max_messages": 12, "order_index": 3}
    assert {f: getattr(waiting, f) for f in exercise_copies.COPIED} == exercise_copies.values(enrolled.chat)
    started = copy_of(enrolled.patient, enrolled.chat)
    assert (started.title, started.model_id, started.max_messages) == ("Meet Sky", enrolled.model.id, None)


def test_a_copy_in_a_closed_group_stays_as_it_was_offered(enrolled, login_as):
    window = copy_of(enrolled.second, enrolled.chat).window
    window.start_date, window.end_date = time.time() - 10 * DAY, time.time() - DAY
    db.session.commit()
    save(login_as, enrolled, title="Meet Sky again")
    assert copy_of(enrolled.second, enrolled.chat).title == "Meet Sky"
    assert copy_of(enrolled.patient, enrolled.chat).title == "Meet Sky again"


def test_withdrawn_and_removed_copies_are_left_alone(enrolled, login_as):
    assert login_as(enrolled.provider).delete(
        f"/api/provider/flows/{enrolled.flow.id}/enroll/{enrolled.second.id}", json={}).status_code == 200
    copy_of(enrolled.patient, enrolled.chat).visible = False
    db.session.commit()
    save(login_as, enrolled, title="Meet Sky again")
    assert copy_of(enrolled.second, enrolled.chat).title == "Meet Sky"
    assert copy_of(enrolled.patient, enrolled.chat).title == "Meet Sky"


def test_saving_catches_up_a_copy_left_behind_and_logs_it(enrolled, login_as):
    # A copy made before 0.9.0 and not updated since.
    copy_of(enrolled.second, enrolled.chat).title = "An old title"
    db.session.commit()

    save(login_as, enrolled, title="Meet Sky")   # unchanged
    assert copy_of(enrolled.second, enrolled.chat).title == "Meet Sky"
    log = json.loads(AuditLog.query.filter_by(action="flow_chat_updated").one().details)
    assert log == {"changes": {}, "copies_updated": 1}

    save(login_as, enrolled, title="Meet Sky again")
    logs = AuditLog.query.filter_by(action="flow_chat_updated").order_by(AuditLog.id).all()
    assert json.loads(logs[-1].details) == {"changes": {"title": ["Meet Sky", "Meet Sky again"]},
                                            "copies_updated": 2}


def test_live_settings_dont_touch_the_copies(enrolled, login_as):
    copy_of(enrolled.second, enrolled.chat).title = "An old title"
    db.session.commit()
    save(login_as, enrolled, greeting_text="Hello from Sky.")
    assert copy_of(enrolled.second, enrolled.chat).title == "An old title"
    log = json.loads(AuditLog.query.filter_by(action="flow_chat_updated").one().details)
    assert "copies_updated" not in log


def test_the_counts_leave_out_test_participants_and_say_who_started(enrolled, login_as):
    test_participants.create(enrolled.provider, "Test-pass-1234")
    db.session.commit()
    assert exercise_copies.counts(enrolled.chat, exclude=test_participants.test_ids()) == (2, 0)
    begin(copy_of(enrolled.patient, enrolled.chat))
    report = reach.for_chat(enrolled.chat, ["order_index"])
    assert report["changes"][0]["reaches"] == ("Everyone who hasn't started it (1 participant), "
                                               "the next time a page loads, and everyone you add later.")
    assert report["changes"][0]["detail"] == "The 1 participant who has started it keeps what they started with."


def test_when_everyone_has_started_it_the_change_reaches_only_people_added_later(enrolled):
    begin(copy_of(enrolled.patient, enrolled.chat))
    begin(copy_of(enrolled.second, enrolled.chat))
    [change] = reach.for_chat(enrolled.chat, ["title"])["changes"]
    assert (change["reaches"], change["detail"]) == (
        "Everyone you add later.", "The 2 participants who have started it keep what they started with.")
