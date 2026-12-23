"""An exercise's final message (services/final_message.py): when the AI sends
it, the conversation ends as completed and the exercise shows as finished."""
import pytest
from conftest import chat_completion, httpx, safety_plan_off, start_exercise

from llm_chat.extensions import db
from llm_chat.models import (AuditLog, ChatTemplate, Conversation, ExerciseVersion, FlowChat, Message,
                             ProviderPatient, SystemPrompt, User)
from llm_chat.routes.conversations import BLOCKED_REPLY
from llm_chat.services import exercise_versions, final_message, participant_nav
from llm_chat.services.conversation_end import end

PHRASE = "you're done with the chat exercise"
FINAL = "**Star:** Great job! That's everything, so **you’re done with the chat exercise!** Tonight, try it yourself."


@pytest.fixture
def chatting(design, login_as, ai, v2):
    """The participant's conversation with Meet Sky, which has a final message."""
    safety_plan_off(design.provider.id)
    design.chat.final_phrase = PHRASE
    design.chat.custom_system_prompt = f"When the person has finished, say: {PHRASE}!"
    db.session.commit()
    design.enroll()
    design.client, design.conv = start_exercise(login_as, design, design.patient)
    design.template = db.session.get(ChatTemplate, design.conv.template_id)
    design.ai = ai
    return design


def send(d, n=1, text="hello"):
    return d.client.post(f"/api/conversation/{d.conv.id}/message",
                         json={"message": text, "client_message_id": f"message-{n:04d}"})


def reason(d):
    db.session.expire_all()
    return db.session.get(Conversation, d.conv.id).end_reason


# ── Matching ───────────────────────────────────────────────────

@pytest.mark.parametrize("reply", [
    FINAL,
    "YOU'RE DONE WITH THE CHAT EXERCISE",
    "_You're done_ with the\nchat  exercise.",
    "You're done with the chat **exercise**.",
    "Well done: you‛re done with the chat exercise",
    "you're\u00a0done with the\u200b chat exercise",
    "> You're done with [the chat exercise](https://example.test/next)!",
])
def test_the_wording_matches_however_its_written(reply):
    assert final_message.contains(reply, PHRASE)
    assert final_message.contains(reply, f"“{PHRASE.capitalize()}!”")


@pytest.mark.parametrize("reply", [
    "", None, "You are done with the chat exercise!", "You've finished the chat exercise!",
    "You're nearly done with the chat exercise.", "You're done.",
])
def test_other_wording_doesnt_match(reply):
    assert not final_message.contains(reply, PHRASE)


def test_a_phrase_is_checked_when_its_saved(design, login_as):
    client = login_as(design.provider)

    def save(value):
        return client.put(f"/api/provider/chats/{design.chat.id}", json={"final_phrase": value})

    saved = save("  You're done with\nthe chat exercise!  ")
    assert saved.status_code == 200 and saved.get_json()["final_phrase"] == "You're done with the chat exercise!"
    entry = AuditLog.query.filter_by(action="flow_chat_updated").order_by(AuditLog.id.desc()).first()
    assert "final_phrase" in entry.details
    for bad, why in (("great job", "at least 12"), ("**!!!!!!!!!!!!!!!**", "at least 12"), ("x" * 201, "at most 200"),
                     (["a list"], "must be text")):
        resp = save(bad)
        assert resp.status_code == 400 and why in resp.get_json()["error"]
    assert db.session.get(FlowChat, design.chat.id).final_phrase == "You're done with the chat exercise!"
    assert save("  ").get_json()["final_phrase"] is None


def test_a_new_exercise_can_have_one(design, login_as):
    resp = login_as(design.provider).post(f"/api/provider/phases/{design.phase.id}/chats", json={
        "title": "Meet Star", "model_id": design.model.id, "final_phrase": PHRASE})
    assert resp.status_code == 201 and resp.get_json()["final_phrase"] == PHRASE


# ── Finishing ──────────────────────────────────────────────────

def test_the_final_message_finishes_the_exercise(chatting):
    assert send(chatting, 1).get_json()["ended"] is False
    chatting.ai.respond = lambda n, body: FINAL
    data = send(chatting, 2).get_json()
    assert (data["ended"], data["end_reason"], data["response"]) == (True, "completed", FINAL)
    reply = Message.query.filter_by(role="assistant").order_by(Message.id.desc()).first()
    assert db.session.get(Conversation, chatting.conv.id).ended_at == reply.timestamp

    # A repeat of that send says the same; a new message is refused.
    repeat = send(chatting, 2).get_json()
    assert (repeat["repeat"], repeat["ended"], repeat["end_reason"]) == (True, True, "completed")
    refused = send(chatting, 3)
    assert refused.status_code == 403
    assert refused.get_json() == {"error": "You've finished this exercise.", "ended": True, "end_reason": "completed"}
    assert len(chatting.ai.requests) == 2

    exercise = participant_nav.build(chatting.patient).exercise_for_conversation(chatting.conv.id)
    assert exercise.state == "finished"
    page = chatting.client.get(f"/exercise/{chatting.conv.id}").get_data(as_text=True)
    assert "You've finished this exercise" in page and 'id="composer"' not in page
    assert "Tonight, try it yourself." in page                        # the final message stays to read
    assert "call or text 988" in page.split('id="dock"', 1)[1]        # and so does crisis help


def test_only_the_ais_own_reply_counts(chatting):
    assert send(chatting, 1, f"So {PHRASE}?").get_json()["ended"] is False
    # A reply the model refused is Cloze's fixed text, whatever came with it.
    chatting.ai.respond = lambda n, body: httpx.Response(200, json=chat_completion(None, refusal=FINAL))
    data = send(chatting, 2).get_json()
    assert data["response"] == BLOCKED_REPLY and data["ended"] is False
    assert reason(chatting) is None


def test_an_exercise_without_one_goes_on(chatting):
    chatting.chat.final_phrase = None
    db.session.commit()
    chatting.ai.respond = lambda n, body: FINAL
    assert send(chatting).get_json()["ended"] is False


@pytest.mark.parametrize("reply, ended", [(FINAL, "completed"), ("Let's pause here.", "turn_limit")],
                         ids=["with it", "without it"])
def test_finishing_on_the_last_turn_is_completed(chatting, reply, ended):
    chatting.template.max_messages = 1
    db.session.commit()
    chatting.ai.respond = lambda n, body: reply
    assert send(chatting).get_json()["end_reason"] == ended


# ── Changes while a conversation is under way ──────────────────

def test_a_phrase_set_later_works_in_conversations_under_way(chatting):
    chatting.chat.final_phrase = None
    db.session.commit()
    send(chatting, 1)
    chatting.chat.final_phrase = PHRASE
    db.session.commit()
    chatting.ai.respond = lambda n, body: FINAL
    assert send(chatting, 2).get_json()["end_reason"] == "completed"


def test_a_conversation_keeps_the_ending_its_instructions_have(chatting):
    """The team rewrites the ending and its phrase: a conversation that
    started before still ends the old way."""
    chatting.chat.custom_system_prompt = "When the person has finished, say: that is the end of our session!"
    chatting.chat.final_phrase = "that is the end of our session"
    db.session.commit()
    chatting.ai.respond = lambda n, body: FINAL
    assert send(chatting).get_json()["end_reason"] == "completed"


def test_a_replaced_phrase_stops_working(chatting):
    """The new phrase is in the instructions the conversation started with
    too, so it takes the old one's place."""
    chatting.chat.final_phrase = "when the person has finished"
    db.session.commit()
    chatting.ai.respond = lambda n, body: FINAL
    assert send(chatting).get_json()["ended"] is False


# ── What the AI is told near the turn limit ────────────────────

def notice(d, turns):
    d.template.max_messages = turns
    db.session.commit()
    send(d)
    return d.ai.requests[-1]["messages"][-1]["content"]


def test_near_the_limit_the_ai_ends_the_way_its_instructions_say(chatting):
    text = notice(chatting, 3)
    assert "has 2 exchanges remaining (out of 3 total)" in text and "Keep following your instructions" in text
    chatting.template.max_messages = 2
    db.session.commit()
    send(chatting, 2)
    text = chatting.ai.requests[-1]["messages"][-1]["content"]
    assert "End it the way your instructions say" in text and "enjoyed" not in text


def test_without_a_final_message_the_notice_is_as_before(chatting):
    chatting.chat.final_phrase = None
    db.session.commit()
    assert "Let the person know you've enjoyed the conversation" in notice(chatting, 1)


# ── The record ─────────────────────────────────────────────────

def test_the_version_has_the_phrase_only_when_there_is_one(chatting):
    assert db.session.get(ExerciseVersion, chatting.conv.version_id).data()["final_phrase"] == PHRASE
    chatting.chat.final_phrase = None
    assert "final_phrase" not in exercise_versions.snapshot(chatting.template, chatting.patient)


# ── Study Design ───────────────────────────────────────────────

def past_reply(conv, text=FINAL, at=1_700_000_000.0):
    db.session.add_all([Message(conversation_id=conv.id, role="user", content="All done.", timestamp=at - 5),
                        Message(conversation_id=conv.id, role="assistant", content=text, timestamp=at),
                        Message(conversation_id=conv.id, role="assistant", content=text, timestamp=at + 60)])
    db.session.commit()


def without_a_phrase(d):
    d.chat.final_phrase = None
    db.session.commit()


def reach(client, d, phrase):
    resp = client.post(f"/api/provider/chats/{d.chat.id}/reach?fields=final_phrase", json={"final_phrase": phrase})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()["changes"][0]


def test_saving_a_phrase_finishes_the_conversations_that_already_have_it(chatting, login_as, make_user):
    without_a_phrase(chatting)
    other = make_user("pt-other")
    db.session.add(ProviderPatient(provider_id=chatting.provider.id, patient_id=other.id))
    db.session.commit()
    chatting.enroll(other)
    _, going = start_exercise(login_as, chatting, other)
    past_reply(chatting.conv)
    past_reply(going, "Shall we go on?")
    updated = db.session.get(Conversation, chatting.conv.id).updated_at

    client = login_as(chatting.provider)
    change = reach(client, chatting, PHRASE)
    assert change["reaches"] == "Everyone who has it (2 participants), from the AI's next reply."
    assert change["detail"] == ("1 conversation under way already has this message. It finishes when you save, "
                                "which can't be undone.")
    assert reason(chatting) is None                          # asking changes nothing

    assert client.put(f"/api/provider/chats/{chatting.chat.id}", json={"final_phrase": PHRASE}).status_code == 200
    db.session.expire_all()
    done = db.session.get(Conversation, chatting.conv.id)
    # Ended when the message was first sent, and still in its place in the list.
    assert (done.end_reason, done.ended_at, done.updated_at) == ("completed", 1_700_000_000.0, updated)
    assert db.session.get(Conversation, going.id).ended_at is None
    entry = AuditLog.query.filter_by(action="flow_chat_updated").order_by(AuditLog.id.desc()).first()
    assert '"conversations_finished": 1' in entry.details


def test_only_this_exercises_open_conversations_finish(chatting, login_as):
    """Not another exercise's, one that already ended, or one started over."""
    without_a_phrase(chatting)
    other = FlowChat(phase_id=chatting.phase.id, title="Meet Star", model_id=chatting.model.id, order_index=1)
    db.session.add(other)
    db.session.commit()
    past_reply(chatting.conv)
    client = login_as(chatting.provider)
    client.put(f"/api/provider/chats/{other.id}", json={"final_phrase": PHRASE})
    assert reason(chatting) is None

    end(db.session.get(Conversation, chatting.conv.id), Conversation.TURN_LIMIT)
    db.session.commit()
    assert reach(client, chatting, PHRASE)["detail"] is None
    client.put(f"/api/provider/chats/{chatting.chat.id}", json={"final_phrase": PHRASE})
    assert reason(chatting) == "turn_limit"


def test_saving_something_else_looks_at_no_messages(chatting, login_as, monkeypatch):
    monkeypatch.setattr(final_message, "already_sent", lambda *args: pytest.fail("read the messages"))
    client = login_as(chatting.provider)
    path = f"/api/provider/chats/{chatting.chat.id}"
    assert client.put(path, json={"title": "Meet Sky again", "final_phrase": PHRASE}).status_code == 200
    assert client.put(path, json={"final_phrase": ""}).status_code == 200


def test_test_participants_conversations_are_counted_apart(chatting, login_as):
    without_a_phrase(chatting)
    client = login_as(chatting.provider)
    test = client.post("/api/provider/study/test-participants", json={"password": "Testing-Pass1"}).get_json()
    _, trying = start_exercise(login_as, chatting, db.session.get(User, test["id"]))
    past_reply(trying)
    client = login_as(chatting.provider)
    assert reach(client, chatting, PHRASE)["detail"] == (
        "1 test conversation already has this message. It finishes when you save, which can't be undone.")
    past_reply(chatting.conv)
    client = login_as(chatting.provider)
    assert reach(client, chatting, PHRASE)["detail"] == (
        "1 conversation under way already has this message, and so does 1 test conversation. They finish when "
        "you save, which can't be undone.")


def test_clearing_or_mistyping_a_phrase_before_saving(chatting, login_as):
    client = login_as(chatting.provider)
    change = reach(client, chatting, "")
    assert change["reaches"] == "Everyone who has it. Conversations no longer finish on their own."
    resp = client.post(f"/api/provider/chats/{chatting.chat.id}/reach?fields=final_phrase",
                       json={"final_phrase": "great job"})
    assert resp.status_code == 400 and "at least 12" in resp.get_json()["error"]


def test_another_researcher_cant_ask_or_set(chatting, login_as, make_user):
    client = login_as(make_user("prov-other", role="provider"))
    path = f"/api/provider/chats/{chatting.chat.id}"
    assert client.post(f"{path}/reach?fields=final_phrase", json={"final_phrase": PHRASE}).status_code == 404
    assert client.put(path, json={"final_phrase": PHRASE}).status_code == 404


def test_the_researcher_is_told_when_the_instructions_dont_have_it(chatting, login_as):
    client = login_as(chatting.provider)

    def outline():
        return client.get("/api/provider/study").get_json()["groups"][0]["exercises"][0]["problems"]

    def preview(**unsaved):
        return client.post(f"/api/provider/chats/{chatting.chat.id}/prompt-preview",
                           json=unsaved).get_json()["final_message_found"]

    assert outline() == [] and preview() is True
    assert preview(custom_system_prompt="Just chat.") is False
    assert preview(final_phrase="this is the last thing I say") is False
    assert preview(final_phrase="") is None

    client.put(f"/api/provider/chats/{chatting.chat.id}", json={"custom_system_prompt": "Just chat."})
    problem, = outline()
    assert (problem["code"], problem["blocking"]) == ("final_message_missing", False)
    # A warning only: the exercise stays with its participants.
    assert participant_nav.build(chatting.patient).exercises


def test_a_saved_prompt_counts_as_instructions(chatting, login_as):
    prompt = SystemPrompt(name="Ending", content=f"At the end, say **{PHRASE.upper()}**.")
    db.session.add(prompt)
    db.session.flush()
    chatting.chat.system_prompt_id, chatting.chat.custom_system_prompt = prompt.id, None
    db.session.commit()
    assert not final_message.missing_from_instructions(chatting.chat, chatting.provider.id)
