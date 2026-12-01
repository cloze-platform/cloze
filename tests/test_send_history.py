"""What the model is sent: the whole conversation, then the new message,
once. Past the model's context limit the oldest messages are left out, and
the record says which were sent (services/generation)."""
import json

from conftest import NOW

from llm_chat.models import Generation, Message
from llm_chat.services.generation import record


def _send_and_capture(study, db, login_as, ai, extra, size=7):
    conv = study["thoughts_conv"]                      # 4 messages: "message 0" to "message 3"
    for i in range(extra):
        db.session.add(Message(conversation_id=conv.id, role="user" if i % 2 == 0 else "assistant",
                               content=f"extra {i:02d}".ljust(size, "."), timestamp=NOW - 3000 + i))
    db.session.commit()
    assert login_as(study["patient"]).post(f"/api/conversation/{conv.id}/message",
                                           json={"message": "newest"}).status_code == 200
    return [m["content"] for m in ai.histories()[0]]


def test_a_short_conversation_sends_everything_and_the_new_message_once(study, db, login_as, ai):
    sent = _send_and_capture(study, db, login_as, ai, 0)
    assert sent == ["message 0", "message 1", "message 2", "message 3", "newest"]


def test_a_long_conversation_sends_all_of_it(study, db, login_as, ai):
    sent = _send_and_capture(study, db, login_as, ai, 60)    # 64 saved
    assert len(sent) == 65 and sent[:4] == ["message 0", "message 1", "message 2", "message 3"]
    assert sent[4] == "extra 00" and sent[-2][:8] == "extra 59" and sent[-1] == "newest"
    row = Generation.query.one()
    # Recorded as a range of the conversation's messages.
    assert set(row.history_ids()) == {"conversation_id", "from_id", "to_id"}
    assert len(record.load_history(row.history_ids())) == 65 and "history_left_out" not in row.meta()


def test_past_the_context_limit_the_oldest_are_left_out_and_recorded(study, db, login_as, ai):
    study["thoughts_conv"].model.config = json.dumps({"context_tokens": 3000, "max_tokens": 500})
    db.session.commit()
    sent = _send_and_capture(study, db, login_as, ai, 60, size=300)   # about 100 tokens each
    row = Generation.query.one()
    left_out = row.meta()["history_left_out"]
    assert left_out > 0 and len(sent) == 65 - left_out and sent[-1] == "newest"
    # It starts at a participant's turn, and the record names exactly what was sent.
    assert ai.histories()[0][0]["role"] == "user"
    first = Message.query.get(row.history_ids()["from_id"])
    assert first.content == sent[0] and first.role == "user"
