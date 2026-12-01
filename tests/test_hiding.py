"""Hidden from participants (FlowPhase.hidden, FlowChat.hidden): the research
team can try a group or exercise with test participants before anyone else
sees it. Study Design makes new ones hidden; older ones stay shown. Like an
exercise that isn't ready (services/readiness.py), what participants have
already started stays with them."""
import json

import pytest

from llm_chat.extensions import db
from llm_chat.models import (AdminSettings, AuditLog, ChatTemplate, FlowChat, FlowPhase, ProviderFeatureFlags,
                             StudyFlow, User)
from llm_chat.services import participant_nav


@pytest.fixture
def enrolled(design):
    db.session.add(ProviderFeatureFlags(provider_id=design.provider.id, require_safety_plan=False))
    db.session.commit()
    design.enroll()
    design.template = ChatTemplate.query.filter_by(flow_chat_id=design.chat.id).one()
    return design


def listed(user):
    return {g.name: [e.title for e in g.exercises] for g in participant_nav.build(user).groups}


def hide(client, what, item, hidden=True):
    url = f"/api/provider/phases/{item.id}" if what == "group" else f"/api/provider/chats/{item.id}"
    resp = client.put(url, json={"hidden": hidden})
    assert resp.status_code == 200, resp.get_json()


def add_exercise(client, phase, title, **extra):
    resp = client.post(f"/api/provider/phases/{phase.id}/chats", json={"title": title, "model_id": 1, **extra})
    assert resp.status_code == 201, resp.get_json()
    return db.session.get(FlowChat, resp.get_json()["id"])


def add_test_participant(design, login_as):
    resp = login_as(design.provider).post("/api/provider/study/test-participants",
                                          json={"password": "Testing-Pass1"})
    assert resp.status_code == 201, resp.get_json()
    return db.session.get(User, resp.get_json()["id"])


def start(client, template_id):
    resp = client.post("/api/windows/start_conversation", json={"template_id": template_id})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()["conversation_id"]


# ── Making and changing ────────────────────────────────────────

def test_study_design_can_make_new_groups_and_exercises_hidden_and_older_ones_stay_shown(design, login_as):
    client = login_as(design.provider)
    made = client.post("/api/provider/study/groups", json={"name": "Trying out", "timing": {"kind": "start"},
                                                           "hidden": True}).get_json()
    phase = db.session.get(FlowPhase, made["id"])
    trial = add_exercise(client, phase, "Draft exercise", hidden=False)
    hidden_one = add_exercise(client, design.phase, "New exercise", hidden=True)
    plain = add_exercise(client, design.phase, "From the classic page")

    groups = {g["name"]: g for g in client.get("/api/provider/study").get_json()["groups"]}
    assert made["hidden"] is True and groups["Trying out"]["hidden"] is True
    assert groups["Getting started"]["hidden"] is False
    exercises = {e["title"]: e["hidden"] for g in groups.values() for e in g["exercises"]}
    assert exercises == {"Meet Sky": False, "Draft exercise": False, "New exercise": True,
                         "From the classic page": False}
    assert (trial.hidden, hidden_one.hidden, plain.hidden) == (False, True, False)


@pytest.mark.parametrize("bad", ["yes", 1, None, ["true"]])
def test_hidden_must_be_true_or_false(design, login_as, bad):
    client = login_as(design.provider)
    assert client.put(f"/api/provider/chats/{design.chat.id}", json={"hidden": bad}).status_code == 400
    assert client.put(f"/api/provider/phases/{design.phase.id}", json={"hidden": bad}).status_code == 400
    assert client.post(f"/api/provider/phases/{design.phase.id}/chats",
                       json={"title": "X", "model_id": design.model.id, "hidden": bad}).status_code == 400
    assert client.post("/api/provider/study/groups",
                       json={"name": "X", "timing": {"kind": "start"}, "hidden": bad}).status_code == 400
    db.session.expire_all()
    assert not design.chat.hidden and not design.phase.hidden
    assert [c.title for c in FlowChat.query] == ["Meet Sky"]


def test_another_researchers_group_or_exercise_cant_be_hidden(design, login_as, make_user):
    other = login_as(make_user("prov2", role="provider"))
    assert other.put(f"/api/provider/chats/{design.chat.id}", json={"hidden": True}).status_code == 404
    assert other.put(f"/api/provider/phases/{design.phase.id}", json={"hidden": True}).status_code == 404


def test_showing_and_hiding_are_in_the_audit_log(design, login_as):
    client = login_as(design.provider)
    hide(client, "exercise", design.chat)
    hide(client, "group", design.phase)
    hide(client, "group", design.phase, hidden=False)

    chat_log = AuditLog.query.filter_by(action="flow_chat_updated").one()
    assert json.loads(chat_log.details)["changes"]["hidden"][1] is True
    phase_logs = AuditLog.query.filter_by(action="phase_updated").order_by(AuditLog.id).all()
    assert [json.loads(log.details)["changes"]["hidden"][1] for log in phase_logs] == [True, False]


def test_the_confirmation_says_who_it_reaches(enrolled, login_as):
    client = login_as(enrolled.provider)
    hiding = client.get(f"/api/provider/chats/{enrolled.chat.id}/reach?fields=hide").get_json()["changes"]
    assert [c["rule"] for c in hiding] == ["hide"]
    assert hiding[0]["reaches"] == "Hidden from everyone who has it (1 participant), the next time a page loads."
    assert "already started stay with them" in hiding[0]["detail"]
    showing = client.get(f"/api/provider/phases/{enrolled.phase.id}/reach?fields=show").get_json()["changes"]
    assert showing[0]["reaches"] == "Shown to everyone who has it (1 participant), the next time a page loads."


# ── What participants see ──────────────────────────────────────

def test_a_hidden_exercise_isnt_there_for_participants_until_its_shown(enrolled, login_as, v2):
    other = add_exercise(login_as(enrolled.provider), enrolled.phase, "Still shown")
    hide(login_as(enrolled.provider), "exercise", enrolled.chat)

    assert listed(enrolled.patient) == {"CBT skills": ["Still shown"]}
    client = login_as(enrolled.patient)
    assert [t["title"] for w in client.get("/api/windows/").get_json() for t in w["templates"]] == ["Still shown"]
    assert client.post("/api/windows/start_conversation", json={"template_id": enrolled.template.id}).status_code == 404
    assert client.get(f"/exercise/template/{enrolled.template.id}").status_code == 404
    assert "Meet Sky" not in client.get("/dashboard").get_data(as_text=True)
    assert other.hidden is False

    hide(login_as(enrolled.provider), "exercise", enrolled.chat, hidden=False)
    assert listed(enrolled.patient) == {"CBT skills": ["Meet Sky", "Still shown"]}


def test_an_exercise_added_hidden_to_a_group_participants_have_waits_until_its_shown(enrolled, login_as):
    new = add_exercise(login_as(enrolled.provider), enrolled.phase, "Trying this", hidden=True)
    # Participants already in the group have their copy, out of sight.
    assert ChatTemplate.query.filter_by(flow_chat_id=new.id).count() == 1
    assert listed(enrolled.patient) == {"CBT skills": ["Meet Sky"]}
    hide(login_as(enrolled.provider), "exercise", new, hidden=False)
    assert listed(enrolled.patient) == {"CBT skills": ["Meet Sky", "Trying this"]}


def test_a_hidden_group_isnt_there_at_all(enrolled, login_as, v2):
    hide(login_as(enrolled.provider), "group", enrolled.phase)

    assert participant_nav.build(enrolled.patient).groups == []
    client = login_as(enrolled.patient)
    assert client.get("/api/windows/").get_json() == []
    page = client.get("/dashboard").get_data(as_text=True)
    assert "Meet Sky" not in page and "CBT skills" not in page


def test_a_hidden_dated_group_isnt_listed_as_coming_up(enrolled, login_as):
    dated = StudyFlow(provider_id=enrolled.provider.id, name="Dated groups", flow_type="phased")
    db.session.add(dated)
    db.session.flush()
    week2 = FlowPhase(flow_id=dated.id, name="Week 2", start_day=7, end_day=14, order_index=0, hidden=True)
    db.session.add(week2)
    db.session.flush()
    db.session.add(FlowChat(phase_id=week2.id, title="Thought records", model_id=enrolled.model.id, order_index=0))
    db.session.commit()
    resp = login_as(enrolled.provider).post(f"/api/provider/flows/{dated.id}/enroll",
                                           json={"patient_ids": [enrolled.patient.id]})
    assert resp.status_code == 200, resp.get_json()

    nav = participant_nav.build(enrolled.patient)
    assert nav.upcoming_groups == [] and [g.name for g in nav.groups] == ["CBT skills"]
    hide(login_as(enrolled.provider), "group", week2, hidden=False)
    assert [g.name for g in participant_nav.build(enrolled.patient).upcoming_groups] == ["Week 2"]


def test_what_a_participant_already_started_stays_with_them(enrolled, login_as):
    add_exercise(login_as(enrolled.provider), enrolled.phase, "Not started")
    conversation_id = start(login_as(enrolled.patient), enrolled.template.id)

    hide(login_as(enrolled.provider), "exercise", enrolled.chat)
    assert listed(enrolled.patient) == {"CBT skills": ["Meet Sky", "Not started"]}
    hide(login_as(enrolled.provider), "group", enrolled.phase)
    assert listed(enrolled.patient) == {"CBT skills": ["Meet Sky"]}
    again = start(login_as(enrolled.patient), enrolled.template.id)
    assert again == conversation_id
    # Nothing is marked for them: only test participants see the Hidden tag.
    exercise = participant_nav.build(enrolled.patient).exercises[0]
    assert not exercise.hidden_from_participants and not exercise.group.hidden_from_participants


def test_test_participants_see_hidden_groups_and_exercises_marked(enrolled, login_as, v2):
    db.session.add(AdminSettings(setting_name="require_safety_plan", setting_value="false"))
    db.session.commit()
    tester = add_test_participant(enrolled, login_as)
    shown = add_exercise(login_as(enrolled.provider), enrolled.phase, "Shown one")
    hide(login_as(enrolled.provider), "exercise", enrolled.chat)

    nav = participant_nav.build(tester)
    assert {e.title: e.hidden_from_participants for e in nav.exercises} == {"Meet Sky": True, "Shown one": False}
    page = login_as(tester).get("/dashboard").get_data(as_text=True)
    assert "Meet Sky" in page and ">Hidden</span>" in page

    hide(login_as(enrolled.provider), "group", enrolled.phase)
    nav = participant_nav.build(tester)
    assert [g.hidden_from_participants for g in nav.groups] == [True]
    template = next(e.template for e in nav.exercises if e.title == "Meet Sky")
    conversation_id = start(login_as(tester), template.id)
    page = login_as(tester).get(f"/exercise/{conversation_id}").get_data(as_text=True)
    assert "Hidden from participants" in page
    assert shown.title in [t["title"] for w in login_as(tester).get("/api/windows/").get_json() for t in w["templates"]]

    # A real participant sees none of it.
    assert ">Hidden</span>" not in login_as(enrolled.patient).get("/dashboard").get_data(as_text=True)


def test_the_participant_list_marks_hidden_groups(enrolled, login_as):
    client = login_as(enrolled.provider)
    hide(client, "group", enrolled.phase)
    people = client.get("/api/provider/study/participants").get_json()["participants"]
    assert [(g["name"], g["hidden"]) for g in people[0]["groups"]] == [("CBT skills", True)]
