"""What the model is sent: the latest 20 messages, then the new one, once."""

from llm_chat.models import Message


def _send_and_capture(study, db, login_as, ai, extra):
    conv = study["thoughts_conv"]                      # 4 messages: "message 0" to "message 3"
    for i in range(extra):
        db.session.add(Message(conversation_id=conv.id, role="user" if i % 2 == 0 else "assistant",
                               content=f"extra {i}", timestamp=1_800_000_000 + i))
    db.session.commit()
    assert login_as(study["patient"]).post(f"/api/conversation/{conv.id}/message",
                                           json={"message": "newest"}).status_code == 200
    return [m["content"] for m in ai.histories()[0]]


def test_a_short_conversation_sends_everything_and_the_new_message_once(study, db, login_as, ai):
    sent = _send_and_capture(study, db, login_as, ai, 0)
    assert sent == ["message 0", "message 1", "message 2", "message 3", "newest"]


def test_a_long_conversation_sends_the_latest_twenty(study, db, login_as, ai):
    sent = _send_and_capture(study, db, login_as, ai, 30)    # 34 saved
    assert sent == [f"extra {i}" for i in range(10, 30)] + ["newest"]
