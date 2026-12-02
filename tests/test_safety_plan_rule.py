"""One rule for which safety plan counts (#25): of each status, the newest.
The participant's page, the progress counts, the API and the AI's
instructions all go through SafetyPlan.current / get_*_plan."""
import json

from llm_chat.extensions import db
from llm_chat.models import SafetyPlan
from llm_chat.services import participant_nav
from llm_chat.services.prompt_layers import layers_for


def plan(patient, status, sign):
    p = SafetyPlan(patient_id=patient.id, status=status, warning_signs=json.dumps([{"sign": sign}]))
    db.session.add(p)
    db.session.commit()
    return p


def test_the_newest_of_each_status_counts_everywhere(study, login_as):
    patient = study["patient"]
    plan(patient, "active", "Older approved")
    newest = plan(patient, "active", "Newer approved")
    plan(patient, "draft", "Older draft")
    draft = plan(patient, "draft", "Newer draft")

    assert SafetyPlan.current(patient.id) == (newest, None, draft)
    assert SafetyPlan.get_active_plan(patient.id) is newest and patient.active_safety_plan is newest
    # The AI's instructions use the same plan.
    layers = layers_for(study["provider"].id, patient_id=patient.id)
    assert layers["safety_plan"]["warning_signs"][0]["sign"] == "Newer approved"
    # And so does the participant's own API.
    body = login_as(patient).get("/api/safety-plan/").get_json()
    assert body["active"]["id"] == newest.id and body["draft"]["id"] == draft.id


def test_the_draft_counted_for_progress_is_the_one_being_written(study):
    patient = study["patient"]
    plan(patient, "draft", "")
    newest = SafetyPlan(patient_id=patient.id, status="draft",
                        warning_signs=json.dumps([{"sign": "A sign"}]),
                        coping_strategies=json.dumps([{"strategy": "Walk"}]))
    db.session.add(newest)
    db.session.commit()
    state = participant_nav.safety_plan_state(patient.id, study["provider"].id)
    assert (state.state, state.sections_done) == ("your_turn", 2)


def test_approving_leaves_exactly_one_active_plan(study, login_as):
    patient = study["patient"]
    first, second = plan(patient, "active", "One"), plan(patient, "active", "Two")
    pending = plan(patient, "pending_review", "Three")
    resp = login_as(study["provider"]).post(f"/api/safety-plan/{pending.id}/approve", json={})
    assert resp.status_code == 200, resp.get_json()
    assert [p.status for p in (first, second, pending)] == ["superseded", "superseded", "active"]
