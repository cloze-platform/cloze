"""The study as one outline (routes/study.py): groups with when they're
available, exercises with readiness and who has them, group creation by
timing, and participants joining or leaving the study as a whole."""
import json

import pytest

from llm_chat.extensions import db
from llm_chat.models import (ChatWindow, FlowChat, FlowEnrollment, FlowPhase, Guide, Model, ProviderPatient,
                             Speaker, StudyFlow)


def outline(client):
    resp = client.get("/api/provider/study")
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def test_the_outline_lists_groups_and_exercises(design, login_as):
    design.enroll()
    study = outline(login_as(design.provider))
    [group] = study["groups"]
    # One group in an always-available flow: participants see the flow's name.
    assert (group["name"], group["when"], group["participants"]) == ("CBT skills", "from the start", 1)
    [exercise] = group["exercises"]
    assert (exercise["title"], exercise["participants"], exercise["problems"]) == ("Meet Sky", 1, [])
    assert study["default_model_id"] == design.model.id


def test_an_exercise_that_isnt_ready_says_why(design, login_as):
    design.model.visible = False
    db.session.commit()
    [problem] = outline(login_as(design.provider))["groups"][0]["exercises"][0]["problems"]
    assert problem == {"code": "model_hidden", "blocking": True,
                       "message": "Its model has been turned off. Choose another model."}


@pytest.mark.parametrize("timing, when, flow_type", [
    ({"kind": "start"}, "from the start", "always"),
    ({"kind": "days", "start_day": 7, "end_day": 14}, "days 7–14", "phased"),
    ({"kind": "days", "start_day": 0, "end_day": 7}, "until day 7", "phased"),
    ({"kind": "days", "start_day": 21}, "from day 21", "phased"),
    ({"kind": "repeat", "cadence_days": 7, "cycle_count": 4}, "every 7 days, 4 times", "recurring"),
])
def test_a_group_is_created_by_when_its_available(design, login_as, timing, when, flow_type):
    client = login_as(design.provider)
    resp = client.post("/api/provider/study/groups", json={"name": "Week 2", "timing": timing})
    assert resp.status_code == 201, resp.get_json()
    group = resp.get_json()
    assert (group["when"], group["flow_type"], group["name"]) == (when, flow_type, "Week 2")
    assert [g["name"] for g in outline(client)["groups"]][-1] == "Week 2"


def test_dated_groups_share_one_flow_and_from_the_start_joins_the_always_flow(design, login_as):
    client = login_as(design.provider)
    for name, start in (("Week 2", 7), ("Week 3", 14)):
        client.post("/api/provider/study/groups", json={"name": name, "timing": {"kind": "days", "start_day": start,
                                                                                 "end_day": start + 7}})
    client.post("/api/provider/study/groups", json={"name": "Extras", "timing": {"kind": "start"}})
    assert StudyFlow.query.filter_by(provider_id=design.provider.id, flow_type="phased").count() == 1
    names = [g["name"] for g in outline(client)["groups"]]
    # With two groups, the always flow's groups go by their own names.
    assert names == ["Getting started", "Extras", "Week 2", "Week 3"]


def test_a_new_accounts_empty_default_group_is_used_first(make_user, login_as):
    provider = make_user("fresh", role="provider")
    client = login_as(provider)
    client.get("/api/provider/flows")   # makes "Always Available" with its empty default group
    client.post("/api/provider/study/groups", json={"name": "Getting started", "timing": {"kind": "start"}})
    assert [g["name"] for g in outline(client)["groups"]] == ["Getting started"]


@pytest.mark.parametrize("body", [{"name": "X"}, {"name": "X", "timing": {"kind": "weekly"}},
                                  {"name": "", "timing": {"kind": "start"}},
                                  {"name": "X", "timing": {"kind": "days", "start_day": 7, "end_day": 3}},
                                  {"name": "X", "timing": {"kind": "repeat", "cadence_days": 0}}])
def test_a_bad_group_is_refused(design, login_as, body):
    assert login_as(design.provider).post("/api/provider/study/groups", json=body).status_code == 400


def test_renaming_a_group_participants_see_by_its_flows_name_renames_the_flow(design, login_as):
    login_as(design.provider).put(f"/api/provider/phases/{design.phase.id}", json={"name": "First steps"})
    assert db.session.get(StudyFlow, design.flow.id).name == "First steps"


@pytest.fixture
def two_flows(design, login_as, make_user):
    """The design plus a dated group with an exercise, and a second participant."""
    client = login_as(design.provider)
    group = client.post("/api/provider/study/groups",
                        json={"name": "Week 2", "timing": {"kind": "days", "start_day": 7, "end_day": 14}}).get_json()
    client.post(f"/api/provider/phases/{group['id']}/chats", json={"title": "Thought records",
                                                                   "model_id": design.model.id})
    design.later = make_user("pt-later")
    db.session.add(ProviderPatient(provider_id=design.provider.id, patient_id=design.later.id))
    db.session.commit()
    return design


def test_joining_the_study_enrolls_in_every_flow(two_flows, login_as):
    d = two_flows
    client = login_as(d.provider)
    assert client.post("/api/provider/study/enroll", json={"patient_ids": [d.patient.id]}).get_json()["enrolled"] == [d.patient.id]
    assert FlowEnrollment.query.filter_by(patient_id=d.patient.id).count() == 2
    # Again: nothing new.
    assert client.post("/api/provider/study/enroll", json={"patient_ids": [d.patient.id]}).get_json()["enrolled"] == []

    people = {p["username"]: p for p in client.get("/api/provider/study/participants").get_json()["participants"]}
    assert people["pt"]["in_study"] and not people["pt-later"]["in_study"]
    assert [g["name"] for g in people["pt"]["groups"]] == ["CBT skills", "Week 2"]
    assert [g["status"] for g in people["pt"]["groups"]] == ["active", "scheduled"]
    assert people["pt-later"]["not_in"] == ["CBT skills", "Dated groups"]


def test_leaving_the_study_withdraws_from_every_flow_and_joining_again_reuses_the_rows(two_flows, login_as):
    d = two_flows
    client = login_as(d.provider)
    client.post("/api/provider/study/enroll", json={"patient_ids": [d.patient.id]})
    assert client.delete(f"/api/provider/study/enroll/{d.patient.id}", json={}).status_code == 200
    assert all(not e.is_active for e in FlowEnrollment.query.filter_by(patient_id=d.patient.id))
    assert ChatWindow.query.filter_by(patient_id=d.patient.id, visible=True).count() == 0
    assert client.delete(f"/api/provider/study/enroll/{d.patient.id}", json={}).status_code == 404

    client.post("/api/provider/study/enroll", json={"patient_ids": [d.patient.id]})
    assert FlowEnrollment.query.filter_by(patient_id=d.patient.id).count() == 2
    assert all(e.is_active for e in FlowEnrollment.query.filter_by(patient_id=d.patient.id))


def test_only_your_own_participants(design, login_as, make_user):
    stranger = make_user("someone-else")
    client = login_as(design.provider)
    assert client.post("/api/provider/study/enroll", json={"patient_ids": [stranger.id]}).status_code == 404
    assert client.post("/api/provider/study/enroll", json={"patient_ids": "all"}).status_code == 400
    assert client.delete(f"/api/provider/study/enroll/{stranger.id}", json={}).status_code == 404
    other = login_as(make_user("prov2", role="provider"))
    assert other.get("/api/provider/study").get_json()["groups"] == []
    assert login_as(design.patient).get("/api/provider/study").status_code == 403


def test_a_shared_character_or_guide_reaches_everyone_with_any_exercise_that_uses_it(design, login_as):
    sky = Speaker(owner_id=design.provider.id, name="Sky")
    guide = Guide(owner_id=design.provider.id, title="The CBT triangle", body_md="Text")
    db.session.add_all([sky, guide])
    db.session.flush()
    design.chat.speaker_ids, design.chat.guide_id = json.dumps([sky.id]), guide.id
    db.session.commit()
    design.enroll()
    client = login_as(design.provider)
    speaker = client.get(f"/api/provider/speakers/{sky.id}/reach?fields=role").get_json()
    assert speaker["changes"][0]["reaches"] == "Everyone who has it (1 participant), the next time a page loads."
    assert [u["title"] for u in speaker["used_in"]] == ["Meet Sky"]
    shared = client.get(f"/api/provider/guides/{guide.id}/reach?fields=body_md").get_json()
    assert shared["changes"][0]["rule"] == "guide_ai" and shared["participants"] == 1
    assert client.get(f"/api/provider/guides/{guide.id}/reach?fields=colour").status_code == 400


def test_the_study_design_pages_load(design, login_as):
    client = login_as(design.provider)
    page = client.get("/provider/study-design").get_data(as_text=True)
    assert 'js/study-design/main.js' in page and 'css/study-design.css' in page and 'Classic page' in page
    assert "Study Design" in client.get("/provider/study-design/classic").get_data(as_text=True)
    assert login_as(design.patient).get("/provider/study-design").status_code in (302, 403)
