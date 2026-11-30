"""An exercise's length (its max_messages, which counts turns) is enforced:
it wins over the account's turn limit, which still applies to exercises
without one."""
import pytest

from llm_chat.extensions import db
from llm_chat.models import ChatTemplate, Conversation, ProviderFeatureFlags
from llm_chat.services import participant_nav
from llm_chat.services.llm_interface import LLMInterface


@pytest.fixture
def chatting(design, login_as, monkeypatch):
    """The participant's started conversation with Meet Sky, an account limit
    of 10 turns, and the model's prompts recorded."""
    db.session.add(ProviderFeatureFlags(provider_id=design.provider.id, require_safety_plan=False,
                                        max_turns_per_conversation=10))
    db.session.commit()
    design.enroll()
    design.template = ChatTemplate.query.filter_by(flow_chat_id=design.chat.id).one()
    prompts = []

    def call(cls, model, history, system_prompt=None, config_override=None, raise_on_error=False):
        prompts.append(system_prompt)
        return "A reply.", 0.01

    monkeypatch.setattr(LLMInterface, "call_llm", classmethod(call))
    client = login_as(design.patient)

    def start():
        resp = client.post("/api/windows/start_conversation", json={"template_id": design.template.id})
        conv = db.session.get(Conversation, resp.get_json()["id"])
        conv.consent_provided = True
        db.session.commit()
        return conv

    design.client, design.prompts, design.start = client, prompts, start
    return design


def send(d, conv, n):
    return d.client.post(f"/api/conversation/{conv.id}/message",
                         json={"message": f"turn {n}", "client_message_id": f"message-{n:04d}"})


def test_the_exercises_length_wins_over_the_accounts_limit(chatting):
    chatting.template.max_messages = 2
    db.session.commit()
    conv = chatting.start()

    first = send(chatting, conv, 1).get_json()
    assert (first["max_turns"], first["turns_remaining"]) == (2, 1)
    last = send(chatting, conv, 2).get_json()
    assert last["turn_limit_reached"] and last["ended"] and last["end_reason"] == "turn_limit"
    after = send(chatting, conv, 3)
    assert after.status_code == 403 and after.get_json()["max_turns"] == 2
    assert chatting.client.get(f"/api/conversation/{conv.id}").get_json()["max_turns"] == 2


def test_without_a_length_the_accounts_limit_applies(chatting):
    conv = chatting.start()
    assert send(chatting, conv, 1).get_json()["max_turns"] == 10


def test_the_ai_is_told_when_few_turns_are_left(chatting):
    chatting.template.max_messages = 6
    db.session.commit()
    conv = chatting.start()
    send(chatting, conv, 1)
    assert "Turn Limit Notice" in chatting.prompts[-1] and "(out of 6 total)" in chatting.prompts[-1]


def test_the_participants_pages_count_the_exercises_turns(chatting, v2):
    chatting.template.max_messages = 3
    db.session.commit()
    conv = chatting.start()
    send(chatting, conv, 1)
    exercise = participant_nav.build(chatting.patient).exercise_for_conversation(conv.id)
    assert (exercise.max_turns, exercise.turns_left) == (3, 2)
    assert "2 turns left" in chatting.client.get(f"/exercise/{conv.id}").get_data(as_text=True)
