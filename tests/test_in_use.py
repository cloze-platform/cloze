"""Characters and guides are made on the exercise and shared behind the
scenes, so each one says which exercises use it, and one that's in use can't
be deleted: the researcher takes it out of those exercises first."""
import json

import pytest

from llm_chat.extensions import db
from llm_chat.models import FlowChat, FlowPhase, Guide, Speaker, StudyFlow


@pytest.fixture
def cast(design, make_user):
    sky = Speaker(owner_id=design.provider.id, name="Sky")
    guide = Guide(owner_id=design.provider.id, title="The CBT triangle", body_md="Text")
    db.session.add_all([sky, guide])
    db.session.flush()
    design.chat.speaker_ids = json.dumps([sky.id])
    design.chat.guide_id = guide.id
    second = FlowChat(phase_id=design.phase.id, title="The CBT model", model_id=design.model.id,
                      speaker_ids=json.dumps([sky.id, sky.id]))
    # Another researcher's exercise naming the same ids doesn't count.
    other = make_user("prov2", role="provider")
    their_flow = StudyFlow(provider_id=other.id, name="Theirs", flow_type="always")
    db.session.add_all([second, their_flow])
    db.session.flush()
    their_phase = FlowPhase(flow_id=their_flow.id, name="P", order_index=0)
    db.session.add(their_phase)
    db.session.flush()
    db.session.add(FlowChat(phase_id=their_phase.id, title="Not yours", model_id=design.model.id,
                            speaker_ids=json.dumps([sky.id]), guide_id=guide.id))
    db.session.commit()
    design.sky, design.guide, design.second, design.other = sky, guide, second, other
    return design


def test_each_character_lists_the_exercises_that_use_it(cast, login_as):
    client = login_as(cast.provider)
    [sky] = client.get("/api/provider/speakers").get_json()["speakers"]
    assert [u["title"] for u in sky["used_in"]] == ["Meet Sky", "The CBT model"]

    client.put(f"/api/provider/chats/{cast.second.id}", json={"speaker_ids": []})
    [sky] = client.get("/api/provider/speakers").get_json()["speakers"]
    assert [u["title"] for u in sky["used_in"]] == ["Meet Sky"]
    assert client.put(f"/api/provider/speakers/{cast.sky.id}", json={"role": "Peer"}).get_json()["used_in"] == sky["used_in"]


def test_a_character_in_use_cant_be_deleted(cast, login_as):
    client = login_as(cast.provider)
    refused = client.delete(f"/api/provider/speakers/{cast.sky.id}", json={})
    assert refused.status_code == 409
    assert refused.get_json()["error"] == "Sky is in 2 exercises: Meet Sky, The CBT model. Remove it from them first."
    assert db.session.get(Speaker, cast.sky.id).deleted_at is None

    for chat in (cast.chat, cast.second):
        client.put(f"/api/provider/chats/{chat.id}", json={"speaker_ids": []})
    assert client.delete(f"/api/provider/speakers/{cast.sky.id}", json={}).status_code == 200


def test_a_guide_in_use_cant_be_deleted(cast, login_as):
    client = login_as(cast.provider)
    refused = client.delete(f"/api/provider/guides/{cast.guide.id}", json={})
    assert refused.status_code == 409
    assert refused.get_json()["error"] == "The CBT triangle is in 1 exercise: Meet Sky. Remove it from that exercise first."
    client.put(f"/api/provider/chats/{cast.chat.id}", json={"guide_id": None})
    assert client.delete(f"/api/provider/guides/{cast.guide.id}", json={}).status_code == 200
    assert db.session.get(Guide, cast.guide.id).deleted_at is not None


def test_someone_elses_character_or_guide_is_not_found(cast, login_as):
    client = login_as(cast.other)
    assert client.delete(f"/api/provider/speakers/{cast.sky.id}", json={}).status_code == 404
    assert client.delete(f"/api/provider/guides/{cast.guide.id}", json={}).status_code == 404
    assert client.get("/api/provider/speakers").get_json()["speakers"] == []
