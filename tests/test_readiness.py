"""An exercise that isn't ready (its model turned off or not allowed, its
guide gone) is hidden from participants who haven't started it, and can't be
started. Conversations already under way carry on. The researcher sees why."""
import json

import pytest

from llm_chat.extensions import db
from llm_chat.models import ChatTemplate, Conversation, Guide, Model, ProviderFeatureFlags, Speaker
from llm_chat.services import participant_nav, readiness


@pytest.fixture
def enrolled(design):
    db.session.add(ProviderFeatureFlags(provider_id=design.provider.id, require_safety_plan=False))
    db.session.commit()
    design.enroll()
    design.template = ChatTemplate.query.filter_by(flow_chat_id=design.chat.id).one()
    return design


def listed(patient):
    return [e.template.title for g in participant_nav.build(patient).groups for e in g.exercises]


def break_it(design, how):
    if how == "model turned off":
        design.model.visible = False
    elif how == "model not allowed":
        other = Model(name="other", provider="local", model_identifier="other")
        db.session.add(other)
        db.session.flush()
        ProviderFeatureFlags.query.filter_by(provider_id=design.provider.id).one().allowed_models = json.dumps([other.id])
    else:
        guide = Guide(owner_id=design.provider.id, title="Gone", body_md="Text", deleted_at=1.0)
        db.session.add(guide)
        db.session.flush()
        design.chat.guide_id = guide.id
        setattr(design.chat, "guide_opens_on_start" if how == "guide set to open is gone" else "guide_to_model", True)
    db.session.commit()


REASONS = {"model turned off": "model_hidden", "model not allowed": "model_not_allowed",
           "guide set to open is gone": "guide_missing", "guide for the AI is gone": "guide_missing"}


@pytest.mark.parametrize("how", REASONS)
def test_an_exercise_that_isnt_ready_is_hidden_and_cant_be_started(enrolled, login_as, how):
    assert listed(enrolled.patient) == ["Meet Sky"]
    break_it(enrolled, how)

    assert readiness.chat_problems(enrolled.chat) == [REASONS[how]]
    assert listed(enrolled.patient) == []
    client = login_as(enrolled.patient)
    assert client.post("/api/windows/start_conversation", json={"template_id": enrolled.template.id}).status_code == 404
    assert [t["title"] for w in client.get("/api/windows/").get_json() for t in w["templates"]] == []


@pytest.mark.parametrize("v2_on", [False, True])
@pytest.mark.parametrize("how, sends", [("model not allowed", 200), ("model turned off", 403)])
def test_a_conversation_under_way_stays_listed(enrolled, login_as, ai, request, v2_on, how, sends):
    """It stays with the participant and opens. It carries on, unless an admin
    has switched its model off: that stops it at the next message."""
    if v2_on:
        request.getfixturevalue("v2")
    client = login_as(enrolled.patient)
    started = client.post("/api/windows/start_conversation", json={"template_id": enrolled.template.id})
    conv = db.session.get(Conversation, started.get_json()["id"])
    conv.consent_provided = True
    db.session.commit()

    break_it(enrolled, how)
    assert listed(enrolled.patient) == ["Meet Sky"]
    again = client.post("/api/windows/start_conversation", json={"template_id": enrolled.template.id})
    assert again.get_json()["conversation_id"] == conv.id
    resp = client.post(f"/api/conversation/{conv.id}/message", json={"message": "hi", "client_message_id": "message-0001"})
    assert resp.status_code == sends, resp.get_json()


def test_fixing_it_brings_the_exercise_back(enrolled):
    break_it(enrolled, "model turned off")
    assert listed(enrolled.patient) == []
    enrolled.model.visible = True
    db.session.commit()
    assert listed(enrolled.patient) == ["Meet Sky"]
    assert readiness.chat_problems(enrolled.chat) == []


def test_a_cast_with_every_character_deleted_is_only_a_warning(enrolled):
    sky = Speaker(owner_id=enrolled.provider.id, name="Sky", deleted_at=1.0)
    db.session.add(sky)
    db.session.flush()
    enrolled.chat.speaker_ids = json.dumps([sky.id])
    db.session.commit()
    assert readiness.chat_problems(enrolled.chat) == ["cast_missing"]
    assert listed(enrolled.patient) == ["Meet Sky"]


def test_a_participants_copy_is_judged_by_the_model_it_was_enrolled_with(enrolled):
    """Changing the study design's model doesn't reach enrolled participants,
    so their copy's own model decides."""
    enrolled.model.visible = False
    fresh = Model(name="fresh", provider="local", model_identifier="fresh")
    db.session.add(fresh)
    db.session.flush()
    enrolled.chat.model_id = fresh.id
    db.session.commit()
    assert readiness.chat_problems(enrolled.chat) == []
    assert listed(enrolled.patient) == []
