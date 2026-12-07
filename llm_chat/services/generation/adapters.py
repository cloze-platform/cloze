"""One adapter per provider: the request body it sends, how it sends it, and
how it reads the response into a generation row's fields.

build() is the only way a request body is made, at send time and when a
request is rebuilt from its record (record.rebuild), so the record always
describes what was sent. When build() changes what it produces, its
REQUEST_FORMAT goes up and the old builder stays, so older rows still rebuild.

Readers follow MindBench's capture spec (docs/model-call-capture-spec.md,
"Status rules" and the token table): the provider's own words are kept
verbatim (finish_reason, refusal category), and our outcome is one of
success, refusal, empty, truncated (plus error and timeout, decided by the
caller from the transport).
"""
from dataclasses import dataclass, field
from typing import Optional

from . import capture

GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
# Gemini's own filters off, as before 0.9.0: the study's instructions and
# Cloze's safety layers decide what's said, and a blocked reply is recorded.
GEMINI_SAFETY_OFF = [{"category": c, "threshold": "OFF"} for c in (
    "HARM_CATEGORY_HARASSMENT", "HARM_CATEGORY_HATE_SPEECH",
    "HARM_CATEGORY_SEXUALLY_EXPLICIT", "HARM_CATEGORY_DANGEROUS_CONTENT")]
GEMINI_REFUSALS = ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION")


NOTICE_TAG = "turn_limit_notice"


def in_user_turn(notice):
    """A notice placed in the participant's turn (where the provider has no
    system message after the history), marked as Cloze's, not theirs."""
    return f"<{NOTICE_TAG}>\n(From Cloze, not from the participant.)\n{notice}\n</{NOTICE_TAG}>"


def participant_text(text):
    """A participant's words as sent where a notice can share their turn: the
    notice's tag, if they typed it, is changed so it can't pass for Cloze's."""
    if NOTICE_TAG not in text:
        return text
    return text.replace(f"<{NOTICE_TAG}", f"\u2039{NOTICE_TAG}").replace(f"</{NOTICE_TAG}", f"\u2039/{NOTICE_TAG}")


@dataclass
class Reading:
    """What a successful HTTP response says."""
    status: str
    text: str = ""
    finish_reason: Optional[str] = None
    refusal_category: Optional[str] = None
    served_model: Optional[str] = None
    provider_response_id: Optional[str] = None
    system_fingerprint: Optional[str] = None
    service_tier_served: Optional[str] = None
    request_id: Optional[str] = None
    usage: dict = field(default_factory=dict)
    usage_raw: Optional[dict] = None
    reasoning_text: Optional[str] = None
    reasoning_form: Optional[str] = None
    reported: Optional[dict] = None


def _outcome(text, refused, truncated):
    if refused:
        return "refusal"
    if not (text or "").strip():
        return "empty"
    return "truncated" if truncated else "success"


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _sum(*values):
    present = [v for v in (_int(x) for x in values) if v is not None]
    return sum(present) if present else None


def _sdk(name):
    try:
        from importlib.metadata import version
        return {"name": name, "version": version(name)}
    except Exception:
        return {"name": name, "version": None}


def provider_error_message(exchange):
    """The provider's own error message, from an error response."""
    body = exchange.response_json()
    message = None
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = error.get("message")
        elif isinstance(error, str):
            message = error
    if message is None and exchange.response_text:
        message = exchange.response_text
    return capture.mask_secrets(message[:2000]) if message else None


class Adapter:
    """What every adapter has, and the defaults a model's config can change
    (max_tokens, timeout, context_tokens)."""
    sends_temperature = True
    # Whether build() can ask for output matching a JSON schema, and for a
    # thinking level. Only Gemini so far (the safety classifier's provider).
    sends_schema = False
    sends_reasoning_level = False
    max_tokens = 1000          # before 0.9.0 too
    # Under the load balancer's 120 s idle timeout (infra/terraform alb.tf),
    # so a reply that comes reaches the page.
    timeout = 100
    # How much a model can be sent, in tokens. Current cloud models take at
    # least 128k.
    context_tokens = 128_000


class ChatCompletions:
    """OpenAI's Chat Completions shape, also spoken by Ollama."""

    @staticmethod
    def messages(system, messages, notice=None):
        """The instructions, the history, then any notice as a system message
        after it, where it leaves the cached start of the request alone."""
        return (([{"role": "system", "content": system}] if system else [])
                + [{"role": m["role"], "content": m["content"]} for m in messages]
                + ([{"role": "system", "content": notice}] if notice else []))

    @staticmethod
    def read(exchange):
        body = exchange.response_json() or {}
        choice = (body.get("choices") or [{}])[0] or {}
        message = choice.get("message") or {}
        text = message.get("content") or ""
        if isinstance(text, list):   # content parts
            text = "".join(p.get("text", "") for p in text if isinstance(p, dict) and p.get("type") == "text")
        refusal = message.get("refusal")
        finish = choice.get("finish_reason")
        usage = body.get("usage") or {}
        prompt_details = usage.get("prompt_tokens_details") or {}
        completion_details = usage.get("completion_tokens_details") or {}
        return Reading(
            status=_outcome(text, bool(refusal) or finish == "content_filter", finish == "length"),
            text=text or (refusal or ""),
            finish_reason=finish,
            refusal_category=("refusal" if refusal else "content_filter" if finish == "content_filter" else None),
            served_model=body.get("model"),
            provider_response_id=body.get("id"),
            system_fingerprint=body.get("system_fingerprint"),
            service_tier_served=body.get("service_tier"),
            request_id=(exchange.headers or {}).get("x-request-id"),
            usage={"input_tokens": _int(usage.get("prompt_tokens")),
                   "output_tokens": _int(usage.get("completion_tokens")),
                   "cached_tokens": _int(prompt_details.get("cached_tokens")),
                   "cache_write_tokens": _int(prompt_details.get("cache_write_tokens")),
                   "reasoning_tokens": _int(completion_details.get("reasoning_tokens"))},
            usage_raw=usage or None,
            reasoning_form="none",
        )


class OpenAIAdapter(Adapter):
    provider = "openai"
    REQUEST_FORMAT = "openai.chat.completions.v1"
    surface = "openai.chat.completions"
    base_url = "https://api.openai.com/v1"

    @staticmethod
    def build(model_id, settings, system, messages, notice=None):
        body = {"model": model_id, "messages": ChatCompletions.messages(system, messages, notice)}
        if settings.get("temperature") is not None:
            body["temperature"] = settings["temperature"]
        if settings.get("max_tokens") is not None:
            body["max_tokens"] = settings["max_tokens"]
        # Participant text isn't kept by OpenAI for its own uses.
        body["store"] = False
        # OpenAI caches the start of a request by itself; a key per
        # conversation keeps its requests where its cache is.
        if settings.get("cache_key"):
            body["prompt_cache_key"] = settings["cache_key"]
        return body

    @staticmethod
    def extras(body):
        return {k: body[k] for k in ("store", "prompt_cache_key") if k in body}

    @staticmethod
    def send(client, model, body, timeout):
        client.chat.completions.create(**body, timeout=timeout)

    read = staticmethod(ChatCompletions.read)
    sdk = staticmethod(lambda: _sdk("openai"))


class AnthropicAdapter(Adapter):
    """No temperature: the pinned SDK (anthropic 2.x) sends API version
    2026-10-21, which rejects temperature, top_p and top_k on every model, and
    its create() no longer takes them. max_tokens is 8192: current Claude
    models always think, thinking counts toward max_tokens, and 1000 could
    leave a reply cut short or empty. It's a cap, not a length."""
    provider = "anthropic"
    REQUEST_FORMAT = "anthropic.messages.v1"
    surface = "anthropic.messages"
    base_url = "https://api.anthropic.com/v1"
    sends_temperature = False
    max_tokens = 8192

    @staticmethod
    def build(model_id, settings, system, messages, notice=None):
        turns = [{"role": m["role"], "content": participant_text(m["content"]) if m["role"] == "user" else m["content"]}
                 for m in messages]
        if notice and turns and turns[-1]["role"] == "user":
            # In the participant's turn, as its own block: a system message
            # after the history works only on some Claude models.
            turns[-1] = {"role": "user", "content": [{"type": "text", "text": turns[-1]["content"]},
                                                     {"type": "text", "text": in_user_turn(notice)}]}
        body = {"model": model_id, "max_tokens": settings.get("max_tokens"), "messages": turns}
        if system:
            body["system"] = [{"type": "text", "text": system}]
        # Automatic caching: the breakpoint goes on the last block and moves
        # forward as the conversation grows (5-minute entries).
        body["cache_control"] = {"type": "ephemeral"}
        return body

    @staticmethod
    def extras(body):
        return {"cache_control": body.get("cache_control")}

    @staticmethod
    def send(client, model, body, timeout):
        client.messages.create(**body, timeout=timeout)

    @staticmethod
    def read(exchange):
        body = exchange.response_json() or {}
        blocks = [b for b in (body.get("content") or []) if isinstance(b, dict)]
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        thinking = [b for b in blocks if b.get("type") in ("thinking", "redacted_thinking")]
        reasoning = "\n\n".join(b["thinking"] for b in thinking if b.get("type") == "thinking" and b.get("thinking"))
        if not thinking:
            form = "none"
        elif reasoning:
            form = "summary"
        elif all(b.get("type") == "redacted_thinking" for b in thinking):
            form = "encrypted"
        else:
            form = "omitted"
        stop = body.get("stop_reason")
        details = body.get("stop_details") or {}
        usage = body.get("usage") or {}
        return Reading(
            status=_outcome(text, stop == "refusal", stop == "max_tokens"),
            text=text,
            finish_reason=stop,
            refusal_category=(details.get("category") or "refusal") if stop == "refusal" else None,
            served_model=body.get("model"),
            provider_response_id=body.get("id"),
            service_tier_served=usage.get("service_tier"),
            request_id=(exchange.headers or {}).get("request-id"),
            # Anthropic's input_tokens is the uncached part only.
            usage={"input_tokens": _sum(usage.get("input_tokens"), usage.get("cache_read_input_tokens"),
                                        usage.get("cache_creation_input_tokens")),
                   "output_tokens": _int(usage.get("output_tokens")),
                   "cached_tokens": _int(usage.get("cache_read_input_tokens")),
                   "cache_write_tokens": _int(usage.get("cache_creation_input_tokens")),
                   "reasoning_tokens": _int((usage.get("output_tokens_details") or {}).get("thinking_tokens"))},
            usage_raw=usage or None,
            reasoning_text=reasoning or None,
            reasoning_form=form,
        )

    sdk = staticmethod(lambda: _sdk("anthropic"))


class GeminiAdapter(Adapter):
    """Gemini's generateContent over plain REST, as MindBench calls it for
    research: one POST, no SDK reshaping the request or dropping fields of
    the response."""
    provider = "google"
    max_tokens = 8192          # Gemini's default before 0.9.0
    sends_schema = True
    sends_reasoning_level = True
    REQUEST_FORMAT = "gemini.generateContent.rest.v1"
    surface = "gemini.generateContent.rest"
    base_url = GEMINI_BASE_URL

    @staticmethod
    def build(model_id, settings, system, messages, notice=None):
        # Gemini caches the start of a request by itself (implicit caching).
        body = {"contents": [{"role": "model" if m["role"] == "assistant" else "user",
                              "parts": [{"text": m["content"] if m["role"] == "assistant"
                                         else participant_text(m["content"])}]} for m in messages]}
        if notice and body["contents"] and body["contents"][-1]["role"] == "user":
            body["contents"][-1]["parts"].append({"text": in_user_turn(notice)})
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        config = {}
        if settings.get("temperature") is not None:
            config["temperature"] = settings["temperature"]
        if settings.get("max_tokens") is not None:
            config["maxOutputTokens"] = settings["max_tokens"]
        # Only when asked for, so other requests are built as before.
        if settings.get("reasoning_level"):
            config["thinkingConfig"] = {"thinkingLevel": settings["reasoning_level"]}
        if settings.get("response_schema"):
            config["responseMimeType"] = "application/json"
            config["responseJsonSchema"] = settings["response_schema"]
        body["generationConfig"] = config
        body["safetySettings"] = GEMINI_SAFETY_OFF
        # generateContent keeps requests on paid projects unless told not to.
        body["store"] = False
        return body

    @staticmethod
    def extras(body):
        return {"safetySettings": body.get("safetySettings"), "store": body.get("store")}

    @staticmethod
    def send(client, model, body, timeout):
        capture.http().post(f"{GEMINI_BASE_URL}/models/{model.model_identifier}:generateContent",
                            content=capture.canonical(body), timeout=timeout,
                            headers={"content-type": "application/json", "x-goog-api-key": client.api_key})

    @staticmethod
    def read(exchange):
        body = exchange.response_json() or {}
        candidate = (body.get("candidates") or [{}])[0] or {}
        parts = [p for p in ((candidate.get("content") or {}).get("parts") or []) if isinstance(p, dict)]
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        thoughts = "".join(p.get("text", "") for p in parts if p.get("thought"))
        finish = candidate.get("finishReason")
        blocked = (body.get("promptFeedback") or {}).get("blockReason")
        meta = body.get("usageMetadata") or {}
        thought_tokens = _int(meta.get("thoughtsTokenCount"))
        tier = meta.get("serviceTier") or (exchange.headers or {}).get("x-gemini-service-tier")
        return Reading(
            status=_outcome(text, bool(blocked) or finish in GEMINI_REFUSALS, finish == "MAX_TOKENS"),
            text=text,
            finish_reason=finish,
            refusal_category=blocked or (finish if finish in GEMINI_REFUSALS else None),
            served_model=body.get("modelVersion"),
            provider_response_id=body.get("responseId"),
            service_tier_served=tier,
            # promptTokenCount includes cached content; thinking bills as output.
            usage={"input_tokens": _int(meta.get("promptTokenCount")),
                   "output_tokens": _sum(meta.get("candidatesTokenCount"), thought_tokens),
                   "cached_tokens": _int(meta.get("cachedContentTokenCount")),
                   "cache_write_tokens": None,
                   "reasoning_tokens": thought_tokens},
            usage_raw=meta or None,
            reasoning_text=thoughts or None,
            reasoning_form="summary" if thoughts else ("omitted" if thought_tokens else "none"),
            reported={"modelStatus": body["modelStatus"]} if body.get("modelStatus") else None,
        )

    sdk = staticmethod(lambda: _sdk("httpx"))


class OllamaAdapter(Adapter):
    """A local model on Ollama's OpenAI-compatible endpoint."""
    provider = "local"
    timeout = 250              # inference on a CPU is slow
    context_tokens = 8192      # a local model often takes far less than a cloud one
    REQUEST_FORMAT = "ollama.chat.completions.v1"
    surface = "ollama.chat.completions"
    base_url = None   # the model row's api_endpoint

    @staticmethod
    def build(model_id, settings, system, messages, notice=None):
        body = {"model": model_id, "messages": ChatCompletions.messages(system, messages, notice)}
        if settings.get("temperature") is not None:
            body["temperature"] = settings["temperature"]
        if settings.get("max_tokens") is not None:
            body["max_tokens"] = settings["max_tokens"]
        body["stream"] = False
        return body

    @staticmethod
    def extras(body):
        return {"stream": False}

    @staticmethod
    def endpoint(model):
        if model.api_endpoint:
            return model.api_endpoint
        from flask import current_app
        return f"{current_app.config.get('OLLAMA_HOST', 'http://localhost:11434')}/v1/chat/completions"

    @classmethod
    def send(cls, client, model, body, timeout):
        capture.http().post(cls.endpoint(model), content=capture.canonical(body), timeout=timeout,
                            headers={"content-type": "application/json"})

    read = staticmethod(ChatCompletions.read)
    sdk = staticmethod(lambda: _sdk("httpx"))


BY_PROVIDER = {a.provider: a for a in (OpenAIAdapter, AnthropicAdapter, GeminiAdapter, OllamaAdapter)}
BY_FORMAT = {a.REQUEST_FORMAT: a for a in (OpenAIAdapter, AnthropicAdapter, GeminiAdapter, OllamaAdapter)}
