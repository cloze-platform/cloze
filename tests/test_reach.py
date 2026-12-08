"""Who a change reaches. Each rule's wording is checked against what really
happens to participants enrolled before and after the change
(study-design-phase-1.md, "Who a change reaches")."""
import time

import pytest

from llm_chat.extensions import db
from llm_chat.models import (ChatTemplate, ChatWindow, Conversation, FlowChat, FlowPhase, Message,
                             ProviderFeatureFlags, ProviderPatient)
from llm_chat.services import participant_nav, reach
from llm_chat.services.greeting import greeting_for


@pytest.fixture
def two(design, make_user):
    """The design, with a second participant enrolled later in each test."""
    later = make_user("pt-later")
    db.session.add(ProviderPatient(provider_id=design.provider.id, patient_id=later.id))
    db.session.add(ProviderFeatureFlags(provider_id=design.provider.id, require_safety_plan=False))
    db.session.commit()
    design.later = later
    return design


def chat_reach(client, chat, fields):
    resp = client.get(f"/api/provider/chats/{chat.id}/reach?fields={fields}")
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def template_of(patient, chat):
    return (ChatTemplate.query.join(ChatWindow).filter(ChatWindow.patient_id == patient.id,
                                                       ChatTemplate.flow_chat_id == chat.id).one())


def start(client, template, messages=1):
    conv = Conversation(user_id=template.window.patient_id, title=template.title, model_id=template.model_id,
                        window_id=template.window_id, template_id=template.id, system_prompt_content="P")
    db.session.add(conv)
    db.session.flush()
    for i in range(messages):
        db.session.add(Message(conversation_id=conv.id, role="user", content=f"m{i}", timestamp=time.time()))
    db.session.commit()
    return conv


def test_copied_settings_reach_everyone_who_hasnt_started_it(two, login_as, make_user):
    client = login_as(two.provider)
    two.enroll()
    two.enroll(two.later)
    start(login_as(two.patient), template_of(two.patient, two.chat), messages=0)
    report = chat_reach(client, two.chat, "title,max_messages")
    assert report["changes"] == [{
        "fields": ["title", "max_messages"], "rule": "unstarted",
        "reaches": "Everyone who hasn't started it (1 participant), the next time a page loads, "
                   "and everyone you add later.",
        "detail": "The 1 participant who has started it keeps what they started with."}]

    assert client.put(f"/api/provider/chats/{two.chat.id}", json={"title": "Meet Sky again"}).status_code == 200
    newest = make_user("pt-newest")
    db.session.add(ProviderPatient(provider_id=two.provider.id, patient_id=newest.id))
    db.session.commit()
    two.enroll(newest)
    assert template_of(two.patient, two.chat).title == "Meet Sky"
    assert template_of(two.later, two.chat).title == "Meet Sky again"
    assert template_of(newest, two.chat).title == "Meet Sky again"


def test_live_settings_reach_everyone_at_their_next_page_load(two, login_as):
    client = login_as(two.provider)
    two.enroll()
    two.enroll(two.later)
    report = chat_reach(client, two.chat, "greeting_text,need_help,speaker_ids")
    assert [c["reaches"] for c in report["changes"]] == [
        "Everyone who has it (2 participants), the next time a page loads."]

    client.put(f"/api/provider/chats/{two.chat.id}", json={"greeting_text": "Hello from Sky."})
    assert greeting_for(template_of(two.patient, two.chat).id, two.patient)["text"] == "Hello from Sky."


def test_a_groups_name_reaches_everyone_in_it_at_once(two, login_as):
    # With one group, an always-available flow is shown by its own name; with
    # two, by each group's.
    later = FlowPhase(flow_id=two.flow.id, name="Later", order_index=1)
    db.session.add(later)
    db.session.flush()
    db.session.add(FlowChat(phase_id=later.id, title="Star", model_id=two.model.id))
    db.session.commit()
    client = login_as(two.provider)
    two.enroll()
    resp = client.get(f"/api/provider/phases/{two.phase.id}/reach?fields=name")
    assert resp.get_json()["changes"][0]["reaches"] == "Everyone in this group (1 participant), at once."
    two.phase.name = "First steps"
    db.session.commit()
    assert [g.name for g in participant_nav.build(two.patient).groups] == ["First steps", "Later"]


def test_a_groups_days_reach_only_participants_enrolled_after(two, login_as):
    resp = login_as(two.provider).get(f"/api/provider/phases/{two.phase.id}/reach?fields=start_day,end_day")
    assert resp.get_json()["changes"] == [{"fields": ["start_day", "end_day"], "rule": "enrollment",
                                           "reaches": "Participants enrolled after you save.", "detail": None}]


def test_study_instructions_reach_conversations_that_start_after_saving(two, login_as):
    two.enroll()
    template = template_of(two.patient, two.chat)
    under_way = start(login_as(two.patient), template)
    flags = ProviderFeatureFlags.query.filter_by(provider_id=two.provider.id).one()

    resp = login_as(two.provider).get("/api/provider/study/reach?fields=study_instructions,persona")
    assert resp.get_json()["changes"] == [{
        "fields": ["study_instructions", "persona"], "rule": "new_conversations",
        "reaches": "Every participant (1 participant), in conversations that start after you save.",
        "detail": "The 1 conversation under way keeps the instructions it started with."}]

    flags.system_context_override = "A six-week pilot."
    db.session.commit()
    assert db.session.get(Conversation, under_way.id).system_prompt_content == "P"
    assert "A six-week pilot." in template.get_system_prompt_content()


def test_the_guide_for_the_ai_is_fixed_when_a_conversation_starts(two, login_as):
    two.enroll()
    start(login_as(two.patient), template_of(two.patient, two.chat))
    change = chat_reach(login_as(two.provider), two.chat, "guide_text")["changes"][0]
    assert change["reaches"] == ("The guide panel: everyone who has it (1 participant), at once. "
                                 "The AI: conversations that start after you save.")
    assert change["detail"] == "The 1 conversation under way keeps the version it started with."


def test_conversations_under_way_count_only_open_unended_ones_with_messages(two, login_as):
    two.enroll()
    two.enroll(two.later)
    mine, theirs = template_of(two.patient, two.chat), template_of(two.later, two.chat)
    start(login_as(two.patient), mine)                       # under way
    start(login_as(two.later), theirs, messages=0)           # opened, nothing sent
    ended = start(login_as(two.later), theirs)
    ended.ended_at = 1.0
    db.session.commit()
    assert reach.for_chat(two.chat, ["delete"])["under_way"] == 1

    theirs.window.visible = False   # withdrawn: their window is hidden
    db.session.commit()
    report = reach.for_chat(two.chat, ["delete"])
    assert (report["participants"], report["under_way"]) == (1, 1)
    assert report["changes"][0]["detail"] == ("The 1 conversation under way stops at its next message. "
                                              "Their conversations stay in your data.")


def test_unknown_fields_and_other_researchers_are_refused(two, login_as, make_user):
    client = login_as(two.provider)
    assert client.get(f"/api/provider/chats/{two.chat.id}/reach?fields=title,colour").status_code == 400
    other = login_as(make_user("prov2", role="provider"))
    assert other.get(f"/api/provider/chats/{two.chat.id}/reach?fields=title").status_code == 404
    assert other.get(f"/api/provider/phases/{two.phase.id}/reach?fields=name").status_code == 404
    assert login_as(two.patient).get("/api/provider/study/reach?fields=persona").status_code == 403
