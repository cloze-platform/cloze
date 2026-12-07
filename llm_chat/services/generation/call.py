"""Calling a model, with every attempt on the record.

generate() builds the request from its record (adapters.build), sends it
through the capturing client, reads the response, and writes a generations
row for each attempt, texts in generation_bodies. It never raises for a
provider's failure: the Result says what happened.

Retries live here, not in the SDKs (which are made with max_retries=0): up to
MAX_ATTEMPTS per call on a connection error, 408, 429 or a 5xx, each one a
row linked to the one before. A participant's Try again on the same message
continues the count.
"""
import json
import time
from dataclasses import dataclass
from typing import Optional

from ...extensions import db
from ...models import Generation
from . import adapters, capture, record

httpx = capture.http_lib

MAX_ATTEMPTS = 3
BACKOFF_SECONDS = (1, 3)
# No new attempt after this long: a reply has to reach the page within the
# load balancer's 120 s, and a slow failure already used most of it.
RETRY_WITHIN_SECONDS = 20
DEFAULT_TEMPERATURE = 0.7


@dataclass
class Result:
    status: str                     # the last attempt's outcome
    text: Optional[str]             # the reply, when there is one to show
    seconds: float                  # every attempt, waits included
    generation: Generation          # the last attempt's row
    retryable: bool                 # whether the participant gets Try again (all but a refusal)
    http_status: Optional[int] = None

    @property
    def ok(self):
        return self.status in ("success", "truncated")


def settings_for(model, config_override=None, conversation_id=None):
    """(settings sent, timeout, context tokens) from the model row's config,
    else the adapter's defaults. A temperature set to null in the config isn't
    sent; nor is one to a provider whose adapter never sends it (Anthropic)."""
    config = json.loads(model.config or "{}")
    if config_override:
        config.update(config_override)
    adapter = adapters.BY_PROVIDER.get(model.provider, adapters.Adapter)
    temperature = config["temperature"] if "temperature" in config else DEFAULT_TEMPERATURE
    if not adapter.sends_temperature:
        temperature = None
    # A thinking level or a response schema the adapter can't send is refused
    # here, before anything is sent, rather than dropped without a word.
    level, schema = config.get("reasoning_level"), config.get("response_schema")
    if level and not adapter.sends_reasoning_level:
        raise ValueError(f"Cloze can't send a thinking level to {model.provider} models yet.")
    if schema and not adapter.sends_schema:
        raise ValueError(f"Cloze can't ask {model.provider} models for output matching a schema yet.")
    return (record.request_settings(temperature, config.get("max_tokens") or adapter.max_tokens, conversation_id,
                                    level, schema),
            config.get("timeout") or adapter.timeout, config.get("context_tokens") or adapter.context_tokens)


def _wait(seconds):
    time.sleep(seconds)


def _auto_retry(status, http_status, error_type):
    if status != "error":
        return False
    if http_status is not None:
        return http_status in (408, 429) or http_status >= 500
    return error_type == "connection_error"


def _is_timeout(error):
    if isinstance(error, httpx.TimeoutException) or type(error).__name__ == "APITimeoutError":
        return True
    return isinstance(getattr(error, "__cause__", None), httpx.TimeoutException)


def _is_connection(error):
    return isinstance(error, httpx.TransportError) or type(error).__name__ == "APIConnectionError"


def generate(model, system_prompt, history_ids, *, conversation_id=None, user_id=None, prompt_message_id=None,
             notice=None, purpose="target", dimensions=None, config_override=None):
    """Call model with the instructions and the messages history_ids names
    (in order, the last being the one to answer), then any notice (the
    turn-limit notice). The oldest messages are left out when they don't fit
    the model's context. Returns a Result."""
    adapter = adapters.BY_PROVIDER.get(model.provider)
    settings, timeout, context = settings_for(model, config_override, conversation_id)
    room = (context - settings["max_tokens"] - record.estimate_tokens(system_prompt)
            - record.estimate_tokens(notice))
    kept, left_out = record.fit(record.load_history({"ids": list(history_ids)}), room)
    history = record.describe_history(conversation_id, [m.id for m in kept])
    messages = record.join_runs(record.entries(kept))
    body = adapter.build(model.model_identifier, settings, system_prompt, messages, notice) if adapter else None
    meta = {"context_tokens": context}
    if left_out:
        meta["history_left_out"] = left_out
    shared = _shared(model, adapter, settings, body, purpose, messages, conversation_id=conversation_id,
                     user_id=user_id, prompt_message_id=prompt_message_id, dimensions=dimensions,
                     history_message_ids=json.dumps(history), system_prompt_sha256=record.store_body(system_prompt),
                     notice_sha256=record.store_body(notice))
    return _call(model, adapter, body, timeout, shared, meta, purpose, prompt_message_id)


def generate_prompt(model, prompt, *, purpose="analyst", config_override=None, system=None, after=None,
                    conversation_id=None, user_id=None):
    """A call whose request isn't a conversation's messages: one turn of text,
    such as a report's summary or a safety check, with any instructions in
    system. Recorded like every call; its request is kept whole, since no
    message ids describe it. after: the previous attempt of the same job (a
    safety check tried again), which this one follows. Returns a Result."""
    adapter = adapters.BY_PROVIDER.get(model.provider)
    settings, timeout, _ = settings_for(model, config_override)
    messages = [{"role": "user", "content": prompt}]
    body = adapter.build(model.model_identifier, settings, system, messages) if adapter else None
    shared = _shared(model, adapter, settings, body, purpose, messages, conversation_id=conversation_id,
                     user_id=user_id, system_prompt_sha256=record.store_body(system))
    return _call(model, adapter, body, timeout, shared, {}, purpose, None, after=after)


def _shared(model, adapter, settings, body, purpose, messages, **fields):
    """The fields every attempt of one call has."""
    dimensions = fields.pop("dimensions", None)
    return {
        "purpose": purpose, "dimensions": json.dumps(dimensions, sort_keys=True) if dimensions else None,
        # The condition as one string, as MindBench groups rows (cell_key).
        "cell_key": ";".join(f"{k}={v}" for k, v in sorted(dimensions.items())) if dimensions else None,
        "model_id": model.id, "model_label": model.name, "provider_slug": model.provider,
        "requested_api_model_id": model.model_identifier,
        "temperature": settings["temperature"], "max_tokens": settings["max_tokens"],
        "reasoning_level": settings.get("reasoning_level"),
        "sampling_requested": json.dumps(adapter.extras(body), sort_keys=True) if adapter else None,
        "request_format": adapter.REQUEST_FORMAT if adapter else None,
        "prompt_sha256": capture.sha256(messages[-1]["content"]) if messages and messages[-1]["role"] == "user" else None,
        **fields,
    }


def _call(model, adapter, body, timeout, shared, meta, purpose, prompt_message_id, after=None):
    """The attempts of one call, each a row; a Result for the last."""
    from ..llm_interface import LLMInterface

    previous, reason = after, "job_retry"
    if prompt_message_id is not None:
        previous = (Generation.query.filter_by(prompt_message_id=prompt_message_id, purpose=purpose)
                    .order_by(Generation.id.desc()).first())
        reason = "try_again"
    attempt, retry_of = 1, None
    if previous is not None:
        previous.is_selected = False
        attempt, retry_of = previous.attempt + 1, previous
    else:
        reason = None

    # The texts stored so far (instructions, notice) are committed before the
    # call: they're shared by content, and an uncommitted insert would make
    # another participant's request for the same text wait for this call.
    db.session.commit()
    began = time.time()
    client = LLMInterface._provider_clients.get(model.provider) if adapter else None
    for n in range(MAX_ATTEMPTS):
        row, reading = _attempt(adapter, client, model, body, timeout, shared, meta, attempt, retry_of, reason)
        db.session.commit()   # each attempt is kept, whatever happens next
        if (n == MAX_ATTEMPTS - 1 or not _auto_retry(row.status, row.http_status, row.error_type)
                or time.time() - began + BACKOFF_SECONDS[n] > RETRY_WITHIN_SECONDS):
            break
        row.is_selected = False
        _wait(BACKOFF_SECONDS[n])
        attempt, retry_of, reason = attempt + 1, row, row.error_type

    return Result(status=row.status, text=reading.text if reading is not None else None,
                  seconds=time.time() - began, generation=row,
                  retryable=row.status in ("error", "timeout", "empty"), http_status=row.http_status)


def _attempt(adapter, client, model, body, timeout, shared, base_meta, attempt, retry_of, reason):
    meta = {**base_meta, "sdk_max_retries": 0, "timeout_s": timeout}
    if reason:
        meta["retry_reason"] = reason
    if adapter is not None:
        meta["endpoint"] = {"surface": adapter.surface, "base_url": adapter.base_url}
        meta["sdk"] = adapter.sdk()

    failure = None
    with capture.capturing() as exchange:
        started = time.time()
        try:
            if adapter is None:
                raise LookupError(f"Unknown provider: {model.provider}")
            if client is None and model.provider != "local":
                raise LookupError(f"The {model.provider} client isn't set up (no API key).")
            adapter.send(client, model, body, timeout)
        except Exception as e:   # the outcome is recorded, never raised
            failure = e
        completed = time.time()

    row = Generation(**shared, attempt=attempt, retry_of_id=retry_of.id if retry_of else None, is_selected=True)
    row.started_at = exchange.sent_at or started
    row.completed_at = exchange.received_at or completed
    row.generated_at = row.completed_at
    row.latency_ms = int(round((row.completed_at - row.started_at) * 1000))
    row.http_status = exchange.status

    if exchange.request_body is not None:
        sent = json.loads(exchange.request_body)
        row.request_sha256 = capture.sha256(capture.canonical(sent))
        rebuilds = row.history_message_ids is not None and (
            row.request_sha256 == capture.sha256(capture.canonical(body)))
        meta["request_rebuilds"] = rebuilds
        if not rebuilds:   # keep what went out, whole
            row.raw_request_sha256 = record.store_body(capture.canonical(sent).decode("utf-8"))
    else:   # nothing was sent: no request to describe
        row.request_format = row.history_message_ids = None
    api_version = exchange.request_headers.get("anthropic-version") or (exchange.headers or {}).get("openai-version")
    if api_version:
        meta["api_version"] = api_version

    reading = None
    if exchange.status is not None and exchange.status < 400:
        reading = adapter.read(exchange)
        row.status = reading.status
        row.finish_reason = reading.finish_reason
        row.served_model = reading.served_model
        row.provider_response_id = reading.provider_response_id
        row.system_fingerprint = reading.system_fingerprint
        row.service_tier_served = reading.service_tier_served
        row.request_id = reading.request_id
        for name, value in reading.usage.items():
            setattr(row, name, value)
        row.sampling_reported = json.dumps(reading.reported, sort_keys=True) if reading.reported else None
        row.response_sha256 = record.store_body(reading.text or None)
        row.reasoning_sha256 = record.store_body(reading.reasoning_text)
        meta.update({k: v for k, v in (("refusal_category", reading.refusal_category),
                                       ("reasoning_form", reading.reasoning_form),
                                       ("usage_raw", reading.usage_raw)) if v is not None})
    elif exchange.status is not None:
        row.status, row.error_type = "error", f"http_{exchange.status}"
        row.error_message = adapters.provider_error_message(exchange)
    elif failure is not None and _is_timeout(failure):
        row.status, row.error_type = "timeout", "timeout"
        meta["error_class"] = type(failure).__name__
    elif failure is not None:
        row.status = "error"
        row.error_type = "connection_error" if _is_connection(failure) else (
            "provider_unavailable" if isinstance(failure, LookupError) else "exception")
        row.error_message = str(failure)[:2000]
        meta["error_class"] = type(failure).__name__
    else:
        row.status, row.error_type = "error", "no_response"

    envelope = exchange.envelope()
    if envelope is not None:
        row.raw_response_sha256 = record.store_body(
            capture.mask_secrets(json.dumps(envelope, ensure_ascii=False, sort_keys=True)))
    row.call_meta = json.dumps(meta, sort_keys=True)
    db.session.add(row)
    db.session.flush()
    return row, reading
