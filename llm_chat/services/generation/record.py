"""Storing a call's texts, describing the history it was sent, and rebuilding
a request from its record (.docs/roadmap/study-records.md, section 2a)."""
import json

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from ...extensions import db
from ...models import GenerationBody, Message
from . import adapters, capture


class RebuildMismatch(Exception):
    """The rebuilt request doesn't hash to request_sha256: it isn't offered
    as the original."""


def insert_once(model, values, key="sha256"):
    """Insert a content-addressed row unless one with its key is there
    (several requests can store the same text at once)."""
    insert = pg_insert if db.session.get_bind().dialect.name == "postgresql" else sqlite_insert
    db.session.execute(insert(model).values(**values).on_conflict_do_nothing(index_elements=[key]))


def store_body(text):
    """Keep text once, by its sha256; returns the sha256. None for no text."""
    if text is None:
        return None
    sha = capture.sha256(text)
    insert_once(GenerationBody, {"sha256": sha, "text": text, "byte_length": len(text.encode("utf-8")),
                                 "data_tier": "restricted"})
    return sha


def body_text(sha):
    if sha is None:
        return None
    body = db.session.get(GenerationBody, sha)
    if body is None:
        raise RebuildMismatch(f"Body {sha} is missing.")
    return body.text


def join_runs(entries):
    """Messages for the model, with consecutive messages from the same side
    joined: a participant message whose reply failed can sit before the next.
    Part of every request format so far."""
    joined = []
    for entry in entries:
        if joined and joined[-1]["role"] == entry["role"]:
            joined[-1] = {"role": entry["role"], "content": joined[-1]["content"] + "\n\n" + entry["content"]}
        else:
            joined.append({"role": entry["role"], "content": entry["content"]})
    return joined


def _in_order(conversation_id, low, high):
    return (Message.query.filter(Message.conversation_id == conversation_id, Message.id >= low, Message.id <= high)
            .order_by(Message.timestamp, Message.id).all())


def describe_history(conversation_id, ids):
    """The record of which messages were sent, in order: a range of the
    conversation's messages when that's exactly what was sent (Cloze never
    edits or deletes messages), else the ids."""
    ids = list(ids)
    if ids and conversation_id is not None:
        in_range = (db.session.query(Message.id)
                    .filter(Message.conversation_id == conversation_id,
                            Message.id >= min(ids), Message.id <= max(ids))
                    .order_by(Message.timestamp, Message.id))
        if [i for (i,) in in_range] == ids:
            return {"conversation_id": conversation_id, "from_id": ids[0], "to_id": ids[-1]}
    return {"ids": ids}


def load_history(described):
    """The messages a history record names, in the order they were sent."""
    if "ids" in described:
        ids = described["ids"]
        found = {m.id: m for m in Message.query.filter(Message.id.in_(ids))} if ids else {}
        missing = [i for i in ids if i not in found]
        if missing:
            raise RebuildMismatch(f"Messages {missing} are missing.")
        return [found[i] for i in ids]
    return _in_order(described["conversation_id"], described["from_id"], described["to_id"])


def estimate_tokens(text):
    """A cautious token count without a tokenizer: about 3 characters a
    token (English runs nearer 4), plus a little for the message around it."""
    return len(text) // 3 + 4 if text else 0


def fit(messages, room):
    """(the newest messages that fit in room tokens, how many older ones were
    left out). The newest is always kept. After leaving any out, the history
    starts at a participant's turn."""
    total = sum(estimate_tokens(m.content) for m in messages)
    start = 0
    while total > room and start < len(messages) - 1:
        total -= estimate_tokens(messages[start].content)
        start += 1
    if start:
        while start < len(messages) - 1 and messages[start].role != "user":
            start += 1
    return messages[start:], start


def cache_key(conversation_id):
    """The key a provider is given to keep one conversation's requests where
    its cache is (OpenAI's prompt_cache_key). An id, no text."""
    return f"cloze-conversation-{conversation_id}" if conversation_id is not None else None


def entries(messages):
    return [{"role": m.role, "content": m.content} for m in messages]


def request_settings(temperature, max_tokens, conversation_id, reasoning_level=None, response_schema=None):
    """The settings a request is built with: the same at send time
    (call.settings_for) and when it's rebuilt (settings_of). A thinking level
    and a response schema are only there when asked for, so a request without
    them is built exactly as before."""
    settings = {"temperature": temperature, "max_tokens": max_tokens, "cache_key": cache_key(conversation_id)}
    if reasoning_level:
        settings["reasoning_level"] = reasoning_level
    if response_schema:
        settings["response_schema"] = response_schema
    return settings


def settings_of(generation):
    """A request sent with a response schema (a classifier's) is kept whole
    (raw_request), so the schema isn't needed to rebuild one."""
    return request_settings(generation.temperature, generation.max_tokens, generation.conversation_id,
                            generation.reasoning_level)


def rebuild(generation):
    """The request body the generation sent, rebuilt from its record and
    checked against request_sha256. A request stored whole (raw_request) is
    returned as stored."""
    if generation.raw_request_sha256:
        return json.loads(body_text(generation.raw_request_sha256))
    adapter = adapters.BY_FORMAT.get(generation.request_format)
    if adapter is None:
        raise RebuildMismatch(f"Unknown request format {generation.request_format!r}.")
    history = generation.history_ids()
    if history is None:
        raise RebuildMismatch("No history record.")
    body = adapter.build(generation.requested_api_model_id, settings_of(generation),
                         body_text(generation.system_prompt_sha256), join_runs(entries(load_history(history))),
                         body_text(generation.notice_sha256))
    if capture.sha256(capture.canonical(body)) != generation.request_sha256:
        raise RebuildMismatch("The rebuilt request doesn't match request_sha256.")
    return body
