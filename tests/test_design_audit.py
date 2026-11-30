"""Study design changes are logged with what changed, before and after: the
seed for the change log. A save that changes nothing isn't logged."""
import json

from llm_chat.extensions import db
from llm_chat.models import AuditLog, Guide, Speaker


def logged(action):
    return [json.loads(e.details) for e in AuditLog.query.filter_by(action=action).order_by(AuditLog.id)]


def test_an_exercises_changes_are_logged_before_and_after(design, login_as):
    client = login_as(design.provider)
    client.put(f"/api/provider/chats/{design.chat.id}", json={"title": "Meet Sky again", "max_messages": 12,
                                                             "custom_system_prompt": "Explain the triangle."})
    client.put(f"/api/provider/chats/{design.chat.id}", json={"title": "Meet Sky again"})   # no change
    assert logged("flow_chat_updated") == [{"changes": {
        "title": ["Meet Sky", "Meet Sky again"], "max_messages": [None, 12],
        "custom_system_prompt": [None, "Explain the triangle."]}}]


def test_a_new_exercise_is_logged_with_its_settings(design, login_as):
    created = login_as(design.provider).post(f"/api/provider/phases/{design.phase.id}/chats",
                                             json={"title": "Star", "model_id": design.model.id}).get_json()
    [entry] = logged("flow_chat_created")
    assert entry["chat"]["id"] == created["id"] and entry["chat"]["title"] == "Star"


def test_group_and_flow_changes_are_logged(design, login_as):
    client = login_as(design.provider)
    client.put(f"/api/provider/phases/{design.phase.id}", json={"name": "First steps"})
    client.put(f"/api/provider/flows/{design.flow.id}", json={"name": "CBT pilot"})
    # Participants see a one-group flow under the flow's name, so that's renamed too.
    assert logged("phase_updated") == [{"changes": {"name": ["Getting started", "First steps"],
                                                    "flow_name": ["CBT skills", "First steps"]}}]
    assert logged("flow_updated") == [{"changes": {"name": ["First steps", "CBT pilot"]}}]


def test_what_the_ai_is_told_is_logged_before_and_after(design, login_as):
    client = login_as(design.provider)
    client.put("/api/provider/my-flags", json={"system_context_override": "A six-week pilot."})
    client.put("/api/provider/my-flags", json={"system_context_override": "An eight-week pilot."})
    assert [e.get("changes") for e in logged("update_provider_content")] == [
        {"system_context_override": [None, "A six-week pilot."]},
        {"system_context_override": ["A six-week pilot.", "An eight-week pilot."]}]


def test_character_and_guide_edits_are_logged_before_and_after(design, login_as):
    sky = Speaker(owner_id=design.provider.id, name="Sky", role="Peer")
    guide = Guide(owner_id=design.provider.id, title="The CBT triangle", body_md="Old text.")
    db.session.add_all([sky, guide])
    db.session.commit()
    client = login_as(design.provider)
    client.put(f"/api/provider/speakers/{sky.id}", json={"role": "Learning alongside you"})
    client.put(f"/api/provider/guides/{guide.id}", json={"body_md": "New text."})
    assert logged("speaker_updated")[0]["changes"] == {"role": ["Peer", "Learning alongside you"]}
    assert logged("guide_updated")[0]["changes"] == {"body_md": ["Old text.", "New text."]}
