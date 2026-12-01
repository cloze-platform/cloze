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


def store_body(text, data_tier="restricted"):
    """Keep text once, by its sha256; returns the sha256. None for no text."""
    if text is None:
        return None
    sha = capture.sha256(text)
    values = {"sha256": sha, "text": text, "byte_length": len(text.encode("utf-8")), "data_tier": data_tier}
    dialect = db.session.get_bind().dialect.name
    insert = pg_insert if dialect == "postgresql" else sqlite_insert
    db.session.execute(insert(GenerationBody).values(**values).on_conflict_do_nothing(index_elements=["sha256"]))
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
        if [m.id for m in _in_order(conversation_id, min(ids), max(ids))] == ids:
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


def entries(messages):
    return [{"role": m.role, "content": m.content} for m in messages]


def settings_of(generation):
    return {"temperature": generation.temperature, "max_tokens": generation.max_tokens}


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
                         body_text(generation.system_prompt_sha256), join_runs(entries(load_history(history))))
    if capture.sha256(capture.canonical(body)) != generation.request_sha256:
        raise RebuildMismatch("The rebuilt request doesn't match request_sha256.")
    return body
