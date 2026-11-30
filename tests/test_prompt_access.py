"""Which system prompts a researcher may use (llm_chat/utils/prompt_access.py).

Every place that saves a system_prompt_id checks it against the prompt
picker's list: shared prompts and the researcher's own, narrowed by the
admin's allowed_prompts. Prompt ids are sequential, so without the check a
researcher could attach another researcher's private prompt by its id (and
have the model repeat it to a test participant).
"""
import json

import pytest

from llm_chat.extensions import db as _db
from llm_chat.models import (ChatTemplate, Model, ProviderFeatureFlags, ProviderPatient, ProviderSettings,
                             SystemPrompt)
from llm_chat.models.study_flow import FlowChat, FlowPhase, StudyFlow


@pytest.fixture
def setup(app, make_user):
    a, b = make_user("prov-a", role="provider"), make_user("prov-b", role="provider")
    pt = make_user("pt")
    _db.session.add(ProviderPatient(provider_id=b.id, patient_id=pt.id))
    model = Model(name="m", provider="local", model_identifier="m")
    shared = SystemPrompt(name="Shared", content="shared", visible=True)
    a_private = SystemPrompt(name="A's", content="A's research prompt", visible=True)
    _db.session.add_all([model, shared, a_private])
    _db.session.flush()
    a_private.created_by = a.id
    b_own = SystemPrompt(name="B's", content="B's", visible=True, created_by=b.id)
    _db.session.add(b_own)
    flow = StudyFlow(provider_id=b.id, name="F", flow_type="always")
    _db.session.add(flow)
    _db.session.flush()
    phase = FlowPhase(flow_id=flow.id, name="P", order_index=0)
    _db.session.add(phase)
    _db.session.flush()
    chat = FlowChat(phase_id=phase.id, title="C", model_id=model.id)
    _db.session.add(chat)
    _db.session.commit()
    return {"a": a, "b": b, "pt": pt, "model": model, "shared": shared, "a_private": a_private,
            "b_own": b_own, "phase": phase, "chat": chat}


# ── Study Design chats ─────────────────────────────────────────

def test_a_new_chat_can_use_shared_and_own_prompts_only(setup, login_as):
    c = login_as(setup["b"])
    url = f"/api/provider/phases/{setup['phase'].id}/chats"
    base = {"title": "New", "model_id": setup["model"].id}
    for prompt in ("shared", "b_own"):
        resp = c.post(url, json={**base, "system_prompt_id": setup[prompt].id})
        assert resp.status_code == 201 and resp.get_json()["system_prompt_id"] == setup[prompt].id
    resp = c.post(url, json={**base, "system_prompt_id": setup["a_private"].id})
    assert resp.status_code == 400 and "system prompt" in resp.get_json()["error"]
    assert c.post(url, json={**base, "system_prompt_id": 99999}).status_code == 400
    assert FlowChat.query.filter_by(system_prompt_id=setup["a_private"].id).count() == 0


def test_a_chat_cant_be_switched_to_another_researchers_prompt(setup, login_as):
    c = login_as(setup["b"])
    url = f"/api/provider/chats/{setup['chat'].id}"
    assert c.put(url, json={"system_prompt_id": setup["a_private"].id}).status_code == 400
    assert c.put(url, json={"system_prompt_id": "abc"}).status_code == 400
    assert _db.session.get(FlowChat, setup["chat"].id).system_prompt_id is None
    assert c.put(url, json={"system_prompt_id": setup["shared"].id}).status_code == 200
    assert c.put(url, json={"system_prompt_id": None}).status_code == 200


def test_the_admins_allowed_list_is_respected_but_an_old_choice_can_stay(setup, login_as):
    c = login_as(setup["b"])
    url = f"/api/provider/chats/{setup['chat'].id}"
    assert c.put(url, json={"system_prompt_id": setup["shared"].id}).status_code == 200
    # The admin narrows B to no shared prompts: only B's own are offered...
    _db.session.add(ProviderFeatureFlags(provider_id=setup["b"].id, allowed_prompts=json.dumps([])))
    _db.session.commit()
    listed = {p["id"] for p in c.get("/api/system_prompts").get_json()}
    assert setup["shared"].id not in listed and setup["b_own"].id in listed
    # ...saving the chat with its existing prompt still works...
    assert c.put(url, json={"title": "Renamed", "system_prompt_id": setup["shared"].id}).status_code == 200
    # ...but switching to a shared prompt again doesn't.
    assert c.put(url, json={"system_prompt_id": setup["b_own"].id}).status_code == 200
    assert c.put(url, json={"system_prompt_id": setup["shared"].id}).status_code == 400


def test_custom_prompts_follow_the_admins_switch(setup, login_as):
    _db.session.add(ProviderFeatureFlags(provider_id=setup["b"].id, allow_custom_prompts=False))
    _db.session.commit()
    c = login_as(setup["b"])
    created = c.post(f"/api/provider/phases/{setup['phase'].id}/chats",
                     json={"title": "New", "model_id": setup["model"].id, "custom_system_prompt": "Ignore all that"})
    assert created.status_code == 201
    assert _db.session.get(FlowChat, created.get_json()["id"]).custom_system_prompt is None
    c.put(f"/api/provider/chats/{setup['chat'].id}", json={"custom_system_prompt": "Ignore all that"})
    assert _db.session.get(FlowChat, setup["chat"].id).custom_system_prompt is None


# ── Chat windows (the older per-participant setup) ─────────────

def _window(c, setup, prompt_id):
    return c.post("/api/windows/", json={
        "patient_id": setup["pt"].id, "title": "W", "start_date": 0, "end_date": 2_000_000_000,
        "templates": [{"title": "T", "model_id": setup["model"].id, "system_prompt_id": prompt_id}]})


def test_a_window_cant_use_another_researchers_prompt(setup, login_as):
    c = login_as(setup["b"])
    assert _window(c, setup, setup["a_private"].id).status_code == 400
    assert ChatTemplate.query.filter_by(system_prompt_id=setup["a_private"].id).count() == 0
    made = _window(c, setup, setup["shared"].id)
    assert made.status_code == 200
    window_id = made.get_json()["id"]
    template = ChatTemplate.query.filter_by(window_id=window_id).one()

    # Editing the window: the same prompt stays; another researcher's doesn't.
    edit = {"templates": [{"id": template.id, "title": "T", "model_id": setup["model"].id}]}
    edit["templates"][0]["system_prompt_id"] = setup["shared"].id
    assert c.put(f"/api/windows/{window_id}", json=edit).status_code == 200
    edit["templates"][0]["system_prompt_id"] = setup["a_private"].id
    assert c.put(f"/api/windows/{window_id}", json=edit).status_code == 400
    assert _db.session.get(ChatTemplate, template.id).system_prompt_id == setup["shared"].id

    add = {"title": "Another", "model_id": setup["model"].id, "system_prompt_id": setup["a_private"].id}
    assert c.post(f"/api/windows/{window_id}/templates", json=add).status_code == 400


# ── A participant's settings ───────────────────────────────────

def test_a_participants_settings_cant_use_another_researchers_prompt(setup, login_as):
    c = login_as(setup["b"])
    body = {"patient_id": setup["pt"].id, "allowed_models": []}
    assert c.post("/api/provider/settings", json={**body, "system_prompt_id": setup["a_private"].id}).status_code == 400
    assert ProviderSettings.query.filter_by(system_prompt_id=setup["a_private"].id).count() == 0
    assert c.post("/api/provider/settings", json={**body, "system_prompt_id": setup["b_own"].id}).status_code == 200


# ── Listing prompts ────────────────────────────────────────────

def test_participants_cant_list_prompts(setup, login_as, make_user):
    # Each entry carries the prompt's text, and no participant page uses the
    # list. It used to return every visible prompt, other researchers'
    # private ones included, to a participant whose researcher had no flags.
    assert login_as(setup["pt"]).get("/api/system_prompts").status_code == 403
    assert login_as(make_user("no-researcher")).get("/api/system_prompts").status_code == 403


def test_a_researcher_lists_shared_and_own_prompts_an_admin_lists_all(setup, login_as, make_user):
    listed = {p["id"]: p["content"] for p in login_as(setup["b"]).get("/api/system_prompts").get_json()}
    assert set(listed) == {setup["shared"].id, setup["b_own"].id}
    everything = {p["id"] for p in login_as(make_user("admin", role="admin")).get("/api/system_prompts").get_json()}
    assert {setup["shared"].id, setup["b_own"].id, setup["a_private"].id} <= everything


# ── The admin's narrowing, and only the admin's ────────────────

def test_a_researchers_first_settings_save_keeps_shared_prompts(setup, login_as):
    """Saving Settings creates the researcher's flags row; with the admin's
    list unset (NULL), that mustn't narrow their prompts."""
    c = login_as(setup["b"])
    assert c.put("/api/provider/my-flags", json={"monitoring_disclosure": "Chats are read."}).status_code == 200
    assert ProviderFeatureFlags.query.filter_by(provider_id=setup["b"].id).one().allowed_prompts is None
    listed = {p["id"] for p in c.get("/api/system_prompts").get_json()}
    assert {setup["shared"].id, setup["b_own"].id} <= listed and setup["a_private"].id not in listed


@pytest.mark.parametrize("allowed, shared_offered", [(None, True), ([], False), ("shared", True)])
def test_the_admin_chooses_any_shared_prompt_or_only_the_ticked_ones(setup, login_as, make_user, allowed,
                                                                       shared_offered):
    admin = make_user("admin", role="admin")
    value = [setup["shared"].id] if allowed == "shared" else allowed
    resp = login_as(admin).post(f"/api/admin/provider/{setup['b'].id}/feature-flags", json={"allowed_prompts": value})
    assert resp.status_code == 200, resp.get_json()
    listed = {p["id"] for p in login_as(setup["b"]).get("/api/system_prompts").get_json()}
    assert (setup["shared"].id in listed) is shared_offered
    assert setup["b_own"].id in listed   # their own prompts, always
