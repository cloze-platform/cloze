"""Exercise versions (services/exercise_versions.py): what a conversation
started with, and what the page showed when each participant message was
written. Built by the services that render the page, stored once per
distinct content, and never holding the participant's own text."""
import json

import pytest
from conftest import start_exercise

from llm_chat.extensions import db
from llm_chat.models import (ChatTemplate, Conversation, ExerciseVersion, Generation, GenerationBody, Message,
                             ProviderFeatureFlags, ProviderPatient, SafetyPlan)
from llm_chat.services import exercise_versions

PLAN_SIGN = "Pacing at night when the house is quiet"


@pytest.fixture
def setup(design, make_user, v2, ai):
    """The design with two enrolled participants and no safety plan needed."""
    db.session.add(ProviderFeatureFlags(provider_id=design.provider.id, require_safety_plan=False,
                                        greeting_text="Welcome from the team."))
    second = make_user("pt-second")
    db.session.add(ProviderPatient(provider_id=design.provider.id, patient_id=second.id))
    db.session.commit()
    design.enroll()
    design.enroll(second)
    design.second = second
    return design


def page_version(client, conv):
    html = client.get(f"/exercise/{conv.id}").get_data(as_text=True)
    marker = 'data-version-id="'
    assert marker in html
    return int(html.split(marker, 1)[1].split('"', 1)[0])


def test_a_conversation_starts_with_a_version_of_what_the_page_shows(setup, login_as):
    client, conv = start_exercise(login_as, setup, setup.patient)
    version = db.session.get(ExerciseVersion, conv.version_id)
    data = version.data()
    assert version.flow_chat_id == setup.chat.id and data["exercise"] == setup.chat.id
    assert (data["title"], data["model"]["identifier"]) == ("Meet Sky", "test")
    assert data["greeting"]["text"] == "Welcome from the team."
    assert data["agreement"] and data["writing_indicator"] and data["format"] == 1
    # The instructions it started with, kept once in the bodies.
    instructions = db.session.get(GenerationBody, data["instructions"]["sha256"]).text
    assert instructions == conv.system_prompt_content and data["instructions"]["participant_sections"] == []


def test_participants_given_the_same_exercise_share_its_version(setup, login_as):
    _, first = start_exercise(login_as, setup, setup.patient)
    _, second = start_exercise(login_as, setup, setup.second)
    assert first.version_id == second.version_id
    assert ExerciseVersion.query.count() == 1


def test_the_participants_safety_plan_is_named_but_not_copied(setup, login_as):
    db.session.add(SafetyPlan(patient_id=setup.patient.id, status="active",
                              warning_signs=json.dumps([{"sign": PLAN_SIGN}])))
    db.session.commit()
    _, conv = start_exercise(login_as, setup, setup.patient)
    assert PLAN_SIGN in conv.system_prompt_content
    version = db.session.get(ExerciseVersion, conv.version_id)
    assert version.data()["instructions"]["participant_sections"] == ["The participant's safety plan"]
    assert PLAN_SIGN not in version.content
    assert PLAN_SIGN not in db.session.get(GenerationBody, version.data()["instructions"]["sha256"]).text


def test_a_change_after_the_start_is_a_new_version_for_the_page_not_the_conversation(setup, login_as):
    client, conv = start_exercise(login_as, setup, setup.patient)
    started = conv.version_id
    assert page_version(client, conv) == started

    resp = login_as(setup.provider).put(f"/api/provider/chats/{setup.chat.id}",
                                        json={"greeting_text": "A new hello."})
    assert resp.status_code == 200
    shown = page_version(login_as(setup.patient), conv)   # signed in again: the user is cached on g
    assert shown != started and db.session.get(Conversation, conv.id).version_id == started
    now, then = (db.session.get(ExerciseVersion, v).data() for v in (shown, started))
    assert now["greeting"]["text"] == "A new hello." and now["instructions"] == then["instructions"]


def test_each_message_records_the_version_its_page_showed(setup, login_as):
    client, conv = start_exercise(login_as, setup, setup.patient)
    shown = page_version(client, conv)
    body = client.post(f"/api/conversation/{conv.id}/message",
                       json={"message": "hello", "client_message_id": "version-test-0001",
                             "version_id": shown}).get_json()
    message = db.session.get(Message, body["user_message_id"])
    assert message.version_id == shown
    # The model's call names the version the conversation started with.
    assert json.loads(Generation.query.one().dimensions)["exercise_version"] == conv.version_id


def test_a_version_with_other_instructions_is_not_recorded(setup, login_as):
    client, conv = start_exercise(login_as, setup, setup.patient)
    page_version(client, conv)
    other = exercise_versions.save(ChatTemplate.query.get(conv.template_id),
                                   {**db.session.get(ExerciseVersion, conv.version_id).data(),
                                    "instructions": {"sha256": "0" * 64, "participant_sections": []}})
    body = client.post(f"/api/conversation/{conv.id}/message",
                       json={"message": "hello", "client_message_id": "version-test-0003",
                             "version_id": other.id}).get_json()
    assert db.session.get(Message, body["user_message_id"]).version_id is None


@pytest.mark.parametrize("reported", ["other exercise", 999999, True, "12", None])
def test_a_version_that_isnt_this_exercises_is_not_recorded(setup, login_as, reported):
    from llm_chat.models import FlowChat
    other = FlowChat(phase_id=setup.phase.id, title="Meet Star", model_id=setup.model.id, order_index=1)
    db.session.add(other)
    db.session.commit()
    client, conv = start_exercise(login_as, setup, setup.patient)
    if reported == "other exercise":
        stranger = ExerciseVersion(sha256="f" * 64, flow_chat_id=other.id, content="{}")
        db.session.add(stranger)
        db.session.commit()
        reported = stranger.id
    payload = {"message": "hello", "client_message_id": "version-test-0002"}
    if reported is not None:
        payload["version_id"] = reported
    body = client.post(f"/api/conversation/{conv.id}/message", json=payload).get_json()
    assert db.session.get(Message, body["user_message_id"]).version_id is None


def test_a_conversation_from_before_versions_shows_without_instructions(setup, login_as):
    client, conv = start_exercise(login_as, setup, setup.patient)
    conv.version_id = None
    db.session.commit()
    version = db.session.get(ExerciseVersion, page_version(client, conv))
    assert version.data()["instructions"] is None


def test_starting_over_records_the_version_it_starts_with(setup, login_as):
    from llm_chat.services import test_participants
    tester = test_participants.create(setup.provider, "Test-pass-1234")
    db.session.commit()
    client, conv = start_exercise(login_as, setup, tester)
    resp = client.post(f"/api/conversations/{conv.id}/start-over", json={})
    assert resp.status_code == 201
    fresh = db.session.get(Conversation, resp.get_json()["conversation_id"])
    assert fresh.version_id == conv.version_id


def test_what_the_page_shows_is_what_the_version_says(setup, login_as):
    from llm_chat.models import Guide
    guide = Guide(owner_id=setup.provider.id, title="Thought records", body_md="Write the thought down.")
    db.session.add(guide)
    db.session.flush()
    setup.chat.guide_id, setup.chat.guide_opens_on_start = guide.id, True
    db.session.commit()
    client, conv = start_exercise(login_as, setup, setup.patient)
    data = db.session.get(ExerciseVersion, page_version(client, conv)).data()
    assert data["guide"] == {"id": guide.id, "title": "Thought records", "body": "Write the thought down.",
                             "opens_on_start": True, "to_model": False}
    html = client.get(f"/exercise/{conv.id}").get_data(as_text=True)
    assert "Thought records" in html and "Welcome from the team." in html
