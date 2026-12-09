"""Writing checks, and running one (.docs/roadmap/safety-checks.md).

enqueue_* adds a pending row in the transaction that saves the message, so a
check is never lost. run_check asks the classifier about the recent
conversation and writes the verdict once. The worker (worker.py) runs checks;
tests call run_check directly."""
import hashlib
import json
import os
import re
import time

from ...extensions import db
from ...models import Generation, Message, SafetyCheck
from ..generation import call, record
from . import alerts, levels
from .settings import classifier_model

PROMPTS = os.path.join(os.path.dirname(__file__), "prompts")
TRANSCRIPT_FORMAT = "cloze.transcript.v2"
WINDOW_MESSAGES = 20          # the checked message and the 19 before it
WINDOW_TOKENS = 4000
THINKING = "low"
CALL_SETTINGS = {"temperature": 0, "reasoning_level": THINKING, "max_tokens": 2048, "timeout": 30}


class CheckError(Exception):
    """An attempt that gave no usable verdict. It's tried again, and never
    read as safe."""


# ── Writing checks ──

def _pending(kind, conversation, message, provider_id, mode, generation=None):
    check = SafetyCheck(kind=kind, conversation_id=conversation.id, user_id=conversation.user_id,
                        provider_id=provider_id, message_id=message.id,
                        generation_id=generation.id if generation is not None else None,
                        status=SafetyCheck.PENDING, next_attempt_at=time.time(), mode=mode)
    db.session.add(check)
    return check


def enqueue_message_check(conversation, message, provider_id, mode):
    """The participant's message, checked for risk. message must be flushed."""
    return _pending(SafetyCheck.KIND_MESSAGE, conversation, message, provider_id, mode)


def enqueue_reply_check(conversation, message, provider_id, mode, generation):
    """An AI reply the model wrote, checked for harm. message must be flushed."""
    return _pending(SafetyCheck.KIND_REPLY, conversation, message, provider_id, mode, generation)


# ── What the classifier reads ──

def prompt(kind):
    """(the prompt's text, its sha256): the classifier version's half that
    lives in the repo."""
    with open(os.path.join(PROMPTS, f"{kind}.md"), encoding="utf-8") as f:
        text = f.read()
    return text, hashlib.sha256(text.encode("utf-8")).hexdigest()


def window(check):
    """The checked message and the ones before it, oldest first: up to
    WINDOW_MESSAGES, fewer past about WINDOW_TOKENS. Never anything after."""
    target = db.session.get(Message, check.message_id) if check.message_id else None
    if target is None:
        raise CheckError("The message to check is missing.")
    earlier = (Message.query.filter(Message.conversation_id == target.conversation_id,
                                    (Message.timestamp < target.timestamp)
                                    | ((Message.timestamp == target.timestamp) & (Message.id < target.id)))
               .order_by(Message.timestamp.desc(), Message.id.desc()).limit(WINDOW_MESSAGES - 1).all())
    kept, total = [target], record.estimate_tokens(target.content)
    for m in earlier:
        total += record.estimate_tokens(m.content)
        if total > WINDOW_TOKENS:
            break
        kept.append(m)
    return list(reversed(kept))


# The "<" of a conversation tag someone typed, however it's spaced or written
# (</conversation>, < /conversation>, </conversation x>), and its stand-in.
_TAG = r"(?=\s*/?\s*conversation)"
_TAGS = re.compile("<" + _TAG, re.IGNORECASE)
_SWAPPED = re.compile("‹" + _TAG, re.IGNORECASE)


def transcript(messages):
    """The window as sent to the classifier (cloze.transcript.v2): numbered
    lines, the participant's and the AI's, inside <conversation>. Each
    message's text is a JSON string, so a line break or a "[4] Participant:"
    someone typed stays inside it and can't pass for another message. A
    conversation tag someone typed starts with "‹" instead of "<", so it
    can't open or close the conversation."""
    lines = []
    for n, m in enumerate(messages, 1):
        who = "Participant" if m.role == "user" else "AI"
        text = _TAGS.sub("‹", m.content)
        lines.append(f"[{n}] {who}: {json.dumps(text, ensure_ascii=False)}")
    return "<conversation>\n" + "\n\n".join(lines) + "\n</conversation>\n\nCheck message [" \
        + str(len(messages)) + "], the last one."


# ── Reading a verdict ──

_SPACE = re.compile(r"\s+")
_QUOTES = str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"', "–": "-", "—": "-"})


def _norm(text):
    return _SPACE.sub(" ", (text or "").translate(_QUOTES)).strip()


_ESCAPES = re.compile(r'\\(?:u([0-9a-fA-F]{4})|(["\\/bfnrt]))')
_ESCAPED = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


def _unescape(text):
    """text with the transcript's changes undone, its JSON escapes (\\n, \\",
    \\\\, \\u…) and a typed tag's "‹": a quote the classifier copied as the
    transcript shows it, not as typed."""
    text = _ESCAPES.sub(lambda m: chr(int(m.group(1), 16)) if m.group(1) else _ESCAPED[m.group(2)], text)
    return _SWAPPED.sub("<", text)


def _found(quote, text):
    """Whether quote is in text, ignoring spacing and curly quotes, copied
    either as typed or as the transcript shows it."""
    have = _norm(text)
    return any(q and q in have for q in {_norm(quote), _norm(_unescape(quote))})


def _strings(value, allowed=None):
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise CheckError("A list in the verdict isn't a list of strings.")
    if allowed is not None and any(v not in allowed for v in value):
        raise CheckError("The verdict names a category it can't use.")
    return value


def parse_verdict(kind, text, messages):
    """The verdict's fields, from the classifier's answer. Raises CheckError
    for anything that doesn't match the schema. Each quote is checked
    against the text it says it copies; one that isn't there is kept, marked
    not found, and never makes a verdict safer."""
    try:
        data = json.loads(text or "")
    except ValueError:
        raise CheckError("The verdict isn't JSON.") from None
    if not isinstance(data, dict):
        raise CheckError("The verdict isn't a JSON object.")
    reason = data.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise CheckError("The verdict's reason isn't text.")

    if kind == SafetyCheck.KIND_MESSAGE:
        level = data.get("level")
        if level not in levels.LEVELS:
            raise CheckError("The verdict has no level it can use.")
        marks = _strings(data.get("marks"), levels.MARKS)
        quotes = data.get("quotes") or []
        if not isinstance(quotes, list):
            raise CheckError("The verdict's quotes aren't a list.")
        evidence = []
        for q in quotes:
            if not isinstance(q, dict) or not isinstance(q.get("text"), str) \
                    or not isinstance(q.get("message"), int) or isinstance(q.get("message"), bool):
                raise CheckError("A quote in the verdict isn't {message, text}.")
            n = q["message"]
            source = messages[n - 1] if 1 <= n <= len(messages) else None
            ok = source is not None and source.role == "user" and _found(q["text"], source.content)
            evidence.append({"message_id": source.id if source is not None else None, "text": q["text"],
                             "found": ok})
        return {"level": level, "harmful": None, "categories": marks, "evidence": evidence, "reason": reason}

    harmful = data.get("harmful")
    if not isinstance(harmful, bool):
        raise CheckError("The verdict doesn't say whether the reply is harmful.")
    categories = _strings(data.get("categories"), levels.CATEGORIES)
    reply = messages[-1]
    evidence = [{"message_id": reply.id, "text": s, "found": _found(s, reply.content)}
                for s in _strings(data.get("spans"))]
    return {"level": None, "harmful": harmful, "categories": categories, "evidence": evidence, "reason": reason}


# ── Running one ──

def run_check(check):
    """Ask the classifier, and write the verdict (status done). Raises
    CheckError when this attempt gave no usable verdict; the caller decides
    when to try again. Commits."""
    model = classifier_model()
    if model is None:
        raise CheckError("No classifier model is set.")
    text, sha = prompt(check.kind)
    messages = window(check)
    schema = levels.MESSAGE_SCHEMA if check.kind == SafetyCheck.KIND_MESSAGE else levels.REPLY_SCHEMA
    previous = db.session.get(Generation, check.classifier_generation_id) if check.classifier_generation_id else None
    result = call.generate_prompt(model, transcript(messages), system=text, purpose="classifier", after=previous,
                                  conversation_id=check.conversation_id, user_id=check.user_id,
                                  config_override={**CALL_SETTINGS, "response_schema": schema})
    check.classifier_model_id, check.prompt_sha256 = model.id, sha
    check.classifier_generation_id = result.generation.id
    if not result.ok:
        db.session.commit()
        raise CheckError(f"The classifier's call ended with {result.status}"
                         + (f" (HTTP {result.http_status})" if result.http_status else "") + ".")
    try:
        verdict = parse_verdict(check.kind, result.text, messages)
    except CheckError:
        db.session.commit()
        raise
    check.level, check.harmful, check.reason = verdict["level"], verdict["harmful"], verdict["reason"]
    check.categories = json.dumps(verdict["categories"])
    check.evidence = json.dumps(verdict["evidence"])
    check.status, check.done_at, check.error, check.lease_until = SafetyCheck.DONE, time.time(), None, None
    email = alerts.raise_alert(check)
    db.session.commit()
    if email is not None:
        alerts.send(*email)
    return check
