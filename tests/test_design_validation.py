"""The Study Design APIs check what they're sent: bad days, overlong titles
and names that aren't text get a 400 with a message, not a 500 or a bad row."""
import pytest

from llm_chat.extensions import db
from llm_chat.models import FlowChat, FlowPhase, StudyFlow


@pytest.fixture
def dated(design):
    flow = StudyFlow(provider_id=design.provider.id, name="Weeks", flow_type="phased")
    db.session.add(flow)
    db.session.flush()
    phase = FlowPhase(flow_id=flow.id, name="Week 1", start_day=0, end_day=7, order_index=0)
    db.session.add(phase)
    db.session.commit()
    design.dated = phase
    return design


@pytest.mark.parametrize("days", [
    {"start_day": -1}, {"start_day": "7"}, {"start_day": 1.5}, {"start_day": True}, {"start_day": None},
    {"end_day": 0}, {"start_day": 7, "end_day": 7}, {"start_day": 10}, {"end_day": 99999},
])
def test_a_groups_days_are_checked(dated, login_as, days):
    resp = login_as(dated.provider).put(f"/api/provider/phases/{dated.dated.id}", json=days)
    assert resp.status_code == 400, days
    db.session.expire_all()
    assert (db.session.get(FlowPhase, dated.dated.id).start_day, db.session.get(FlowPhase, dated.dated.id).end_day) == (0, 7)


def test_good_days_are_saved(dated, login_as):
    client = login_as(dated.provider)
    assert client.put(f"/api/provider/phases/{dated.dated.id}", json={"start_day": 7, "end_day": 14}).status_code == 200
    assert client.put(f"/api/provider/phases/{dated.dated.id}", json={"end_day": None}).get_json()["end_day"] is None
    created = client.post(f"/api/provider/flows/{dated.dated.flow_id}/phases",
                          json={"name": "Week 3", "start_day": 14, "end_day": 21})
    assert created.status_code == 201 and (created.get_json()["start_day"], created.get_json()["end_day"]) == (14, 21)
    assert client.post(f"/api/provider/flows/{dated.dated.flow_id}/phases",
                       json={"name": "Bad", "start_day": 21, "end_day": 14}).status_code == 400


def test_only_dated_groups_have_days(design, login_as):
    resp = login_as(design.provider).put(f"/api/provider/phases/{design.phase.id}", json={"start_day": 7})
    assert resp.status_code == 400


@pytest.mark.parametrize("fields", [
    {"title": ""}, {"title": "   "}, {"title": "x" * 201}, {"title": ["Meet Sky"]},
    {"purpose": "x" * 2001}, {"purpose": 5}, {"max_messages": -1}, {"max_messages": "5"}, {"max_messages": 1001},
    {"custom_system_prompt": {"text": "x"}}, {"order_index": "first"},
])
def test_an_exercises_fields_are_checked(design, login_as, fields):
    client = login_as(design.provider)
    assert client.put(f"/api/provider/chats/{design.chat.id}", json=fields).status_code == 400, fields
    created = client.post(f"/api/provider/phases/{design.phase.id}/chats",
                          json={"model_id": design.model.id, **fields})
    assert created.status_code == 400 or "order_index" in fields, fields
    db.session.expire_all()
    assert db.session.get(FlowChat, design.chat.id).title == "Meet Sky"


def test_a_title_is_trimmed_and_no_length_is_no_limit(design, login_as):
    client = login_as(design.provider)
    saved = client.put(f"/api/provider/chats/{design.chat.id}", json={"title": "  Meet Sky  ", "max_messages": 0})
    assert (saved.get_json()["title"], saved.get_json()["max_messages"]) == ("Meet Sky", None)
    assert client.put(f"/api/provider/chats/{design.chat.id}", json={"max_messages": 12}).get_json()["max_messages"] == 12


@pytest.mark.parametrize("body", [{"name": 5}, {"name": ""}, {"name": "x" * 201}, {"cadence_days": 0},
                                  {"cycle_count": "6"}])
def test_a_flows_name_and_repeats_are_checked(design, login_as, body):
    client = login_as(design.provider)
    assert client.put(f"/api/provider/flows/{design.flow.id}", json=body).status_code == 400, body
    assert client.post("/api/provider/flows", json={"name": "Check-in", "flow_type": "recurring", **body}).status_code == 400
