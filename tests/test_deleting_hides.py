"""Deleting an exercise or a group hides it from the participants who have
it, at once: it's gone from their exercise list and pages, and a
conversation under way can't continue. The researcher keeps everything:
conversations, transcripts, and the deleted settings in the audit log."""
import json

import pytest

from llm_chat.extensions import db
from llm_chat.models import AuditLog, ChatTemplate, ChatWindow, Conversation, ProviderFeatureFlags
from llm_chat.services import participant_nav
from llm_chat.services.llm_interface import LLMInterface


@pytest.fixture
def under_way(design, login_as, monkeypatch):
    """The participant's started conversation with Meet Sky, one exchange in."""
    monkeypatch.setattr(LLMInterface, "call_llm", classmethod(lambda cls, *a, **k: ("A reply.", 0.01)))
    db.session.add(ProviderFeatureFlags(provider_id=design.provider.id, require_safety_plan=False))
    db.session.commit()
    design.enroll()
    template = ChatTemplate.query.filter_by(flow_chat_id=design.chat.id).one()
    client = login_as(design.patient)
    conv = db.session.get(Conversation, client.post("/api/windows/start_conversation",
                                                    json={"template_id": template.id}).get_json()["id"])
    conv.consent_provided = True
    db.session.commit()
    assert send(client, conv, 1).status_code == 200
    design.template, design.conv, design.client = template, conv, client
    return design


def send(client, conv, n):
    return client.post(f"/api/conversation/{conv.id}/message",
                       json={"message": f"turn {n}", "client_message_id": f"message-{n:04d}"})


def titles(patient):
    return [e.template.title for g in participant_nav.build(patient).groups for e in g.exercises]


@pytest.mark.parametrize("what", ["exercise", "group"])
def test_deleting_hides_it_from_participants_at_once(under_way, login_as, v2, what):
    d = under_way
    assert titles(d.patient) == ["Meet Sky"]
    assert d.client.get(f"/exercise/{d.conv.id}").status_code == 200

    url = f"/api/provider/chats/{d.chat.id}" if what == "exercise" else f"/api/provider/phases/{d.phase.id}"
    assert login_as(d.provider).delete(url, json={}).status_code == 200
    d.client = login_as(d.patient)   # signed in as the participant again

    assert titles(d.patient) == []
    assert d.client.get(f"/exercise/{d.conv.id}").status_code == 404
    refused = send(d.client, d.conv, 2)
    assert refused.status_code == 403
    assert refused.get_json()["error"] == ("The study team has removed this exercise." if what == "exercise"
                                           else "Chat window has expired or is no longer active")
    if what == "group":   # the whole window is hidden, history included
        assert d.client.get("/api/conversations").get_json() == []
    # The researcher keeps the conversation and its transcript.
    kept = db.session.get(Conversation, d.conv.id)
    assert kept is not None and kept.messages.count() == 2


def test_the_deleted_exercises_settings_stay_in_the_audit_log(under_way, login_as):
    d = under_way
    d.chat.custom_system_prompt = "Explain the CBT triangle."
    db.session.commit()
    login_as(d.provider).delete(f"/api/provider/chats/{d.chat.id}", json={})
    entry = AuditLog.query.filter_by(action="flow_chat_deleted").one()
    details = json.loads(entry.details)
    assert details["chat"]["custom_system_prompt"] == "Explain the CBT triangle."
    assert details["templates_hidden"] == 1
    assert db.session.get(ChatTemplate, d.template.id).visible is False


def test_deleting_a_group_hides_its_windows_and_logs_it(under_way, login_as):
    d = under_way
    window_id = d.template.window_id
    login_as(d.provider).delete(f"/api/provider/phases/{d.phase.id}", json={})
    assert db.session.get(ChatWindow, window_id).visible is False
    details = json.loads(AuditLog.query.filter_by(action="phase_deleted").one().details)
    assert details["phase"]["name"] == "Getting started" and details["windows_hidden"] == 1


@pytest.mark.parametrize("what", ["exercise", "group"])
def test_the_older_participant_page_hides_it_too(under_way, login_as, what):
    d = under_way
    url = f"/api/provider/chats/{d.chat.id}" if what == "exercise" else f"/api/provider/phases/{d.phase.id}"
    login_as(d.provider).delete(url, json={})
    d.client = login_as(d.patient)   # signed in as the participant again
    current = d.client.get("/api/windows/current").get_json()
    assert [t["title"] for w in current for t in w["templates"]] == []
    assert d.client.post("/api/windows/start_conversation", json={"template_id": d.template.id}).status_code == 404
    assert send(d.client, d.conv, 2).status_code == 403
