"""What goes over the wire on a model call, recorded as it happens.

Every provider call goes through one httpx client (the OpenAI and Anthropic
SDKs are given it as their http_client; Gemini and Ollama are called on it
directly). Its event hooks copy, into the current Exchange:
- the request as sent: method, URL and the exact body bytes;
- the response as received: status, headers (without cookies or anything
  carrying a credential) and the body text.

capturing() opens an Exchange for one call. The hooks run in the calling
thread, so a ContextVar keeps calls in different threads apart.
"""
import contextlib
import contextvars
import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Optional

try:
    # The pinned SDKs (anthropic 2.x, openai 3.x; constraints.txt) take only
    # an httpx2 client. httpx2 is pydantic's fork of httpx, with the same API.
    import httpx2 as httpx
except ImportError:   # older SDKs, built on httpx
    import httpx

http_lib = httpx   # the library calls go through, for callers and tests
_current = contextvars.ContextVar("cloze_model_call", default=None)
_client = None


@dataclass
class Exchange:
    method: Optional[str] = None
    url: Optional[str] = None
    request_body: Optional[bytes] = None
    request_headers: dict = field(default_factory=dict)
    status: Optional[int] = None
    headers: Optional[dict] = None
    response_text: Optional[str] = None
    sent_at: Optional[float] = None
    received_at: Optional[float] = None

    def response_json(self):
        """The response body parsed, or None when it isn't JSON."""
        if not self.response_text:
            return None
        try:
            return json.loads(self.response_text)
        except ValueError:
            return None

    def envelope(self):
        """The raw response as MindBench keeps it: status, headers and body
        (parsed when it's JSON, else the text)."""
        if self.status is None:
            return None
        body = self.response_json()
        return {"http_status": self.status, "headers": self.headers or {},
                "body": body if body is not None else self.response_text}


def _sensitive(name):
    """Headers never kept: credentials, cookies, and which account made the call."""
    n = name.lower()
    return (n in ("cookie", "set-cookie", "set-cookie2", "authorization", "proxy-authorization",
                  "openai-organization", "openai-project", "anthropic-organization-id")
            or n.endswith("api-key"))


# Key-shaped strings a provider can echo back in an error ("Incorrect API key
# provided: sk-proj-****abcd"): OpenAI and Anthropic keys, Google API keys.
_SECRETS = re.compile(r"\b(?:sk-[A-Za-z0-9_*\-]{4,}|AIza[0-9A-Za-z_\-]{10,})")


def mask_secrets(text):
    """text with anything shaped like an API key replaced."""
    return _SECRETS.sub("[key removed]", text) if text else text


def safe_headers(headers):
    return {k.lower(): v for k, v in headers.items() if not _sensitive(k)}


def _on_request(request):
    exchange = _current.get()
    if exchange is None:
        return
    exchange.method = request.method
    # No credential travels in a URL here (keys go in headers), but be sure.
    exchange.url = str(request.url.copy_remove_param("key"))
    exchange.request_body = request.read()
    exchange.request_headers = safe_headers(request.headers)
    exchange.sent_at = time.time()


def _on_response(response):
    exchange = _current.get()
    if exchange is None:
        return
    response.read()
    exchange.status = response.status_code
    exchange.headers = safe_headers(response.headers)
    exchange.response_text = response.text
    exchange.received_at = time.time()


def http():
    """The shared client every provider call goes through."""
    global _client
    if _client is None:
        _client = _new_client()
    return _client


def _new_client(transport=None):
    return httpx.Client(transport=transport, timeout=httpx.Timeout(120.0, connect=10.0),
                        event_hooks={"request": [_on_request], "response": [_on_response]})


def reset(transport=None):
    """A new shared client, optionally over another transport (tests answer
    calls with httpx.MockTransport). SDK clients made earlier keep the old one."""
    global _client
    _client = _new_client(transport)
    return _client


@contextlib.contextmanager
def capturing():
    exchange = Exchange()
    token = _current.set(exchange)
    try:
        yield exchange
    finally:
        _current.reset(token)


def canonical(value):
    """JSON with keys sorted and no spaces, as UTF-8: the same value always
    gives the same bytes, whatever library serialized it."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return hashlib.sha256(data).hexdigest()
