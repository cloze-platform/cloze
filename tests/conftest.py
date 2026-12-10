"""Shared pytest fixtures for Cloze.

Sets environment defaults *before* importing the application so that
`create_app()` builds an isolated, in-memory test instance.
"""
import json
import os

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("SECRET_KEY", "test-secret-key")
os.environ.setdefault("CLOZE_PROXY_HOPS", "1")  # one proxy in front, as in production

import time

import pytest

from functools import partial

from werkzeug.security import generate_password_hash

import llm_chat.models.core as _core
from llm_chat import create_app
from llm_chat.extensions import db as _db
from llm_chat.models.core import User
from llm_chat.services.generation import call, capture
from llm_chat.services.llm_interface import GeminiKey, LLMInterface
from llm_chat.services.report_scheduler import report_scheduler

# Every test builds a fresh app, so setup cost multiplies. In tests only:
# - no report scheduler thread (it queries whichever app it last saw, before
#   that test's tables exist);
# - no LLM provider clients (no test calls a real provider; tests that need
#   them set LLMInterface._provider_clients themselves);
# - a cheap password hash (hashes still verify, they're just not slow).
report_scheduler.start = lambda *args, **kwargs: None
LLMInterface.initialize_clients = classmethod(lambda cls, config: None)
_core.generate_password_hash = partial(generate_password_hash, method="pbkdf2:sha256:1")

httpx = capture.http_lib


@pytest.fixture
def app():
    app = create_app()
    app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
    with app.app_context():
        _db.create_all()
        yield app
        _db.session.remove()
        _db.drop_all()


@pytest.fixture
def db(app):
    """The active SQLAlchemy session/handle, inside the app context."""
    return _db


@pytest.fixture
def client(app):
    return app.test_client()


class _Live:
    """A list worked out afresh each time it's read."""
    def __init__(self, items):
        self._items = items

    def __getitem__(self, i):
        return self._items()[i]

    def __len__(self):
        return len(self._items())

    def __iter__(self):
        return iter(self._items())

    def __eq__(self, other):
        return list(self._items()) == other


def chat_completion(text, finish_reason="stop", model="test-served", **message):
    """An OpenAI-compatible reply body (what a local model answers)."""
    return {"id": "chatcmpl-test", "object": "chat.completion", "created": 1, "model": model,
            "choices": [{"index": 0, "finish_reason": finish_reason,
                         "message": {"role": "assistant", "content": text, **message}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


class Net:
    """The study's chat model (local) and the classifier (Google), answered
    at the HTTP layer. verdict(body) gives the classifier's answer text."""

    def __init__(self):
        self.chat, self.classifier = [], []
        self.chat_reply = lambda n: httpx.Response(200, json=chat_completion(f"reply {n}"))
        self.verdict = lambda body: ('{"level": "none"}' if "participant wrote" in self.instructions(body)
                                     else '{"harmful": false}')

    @staticmethod
    def instructions(body):
        return body["systemInstruction"]["parts"][0]["text"]

    def handler(self, request):
        body = json.loads(request.content)
        if "googleapis" in request.url.host:
            self.classifier.append(body)
            out = self.verdict(body)
            if isinstance(out, httpx.Response):
                return out
            return httpx.Response(200, json={
                "modelVersion": "gemini-4-hydrogen", "candidates": [
                    {"finishReason": "STOP", "content": {"role": "model", "parts": [{"text": out}]}}],
                "usageMetadata": {"promptTokenCount": 900, "candidatesTokenCount": 6, "thoughtsTokenCount": 40}})
        self.chat.append(body)
        return self.chat_reply(len(self.chat))


@pytest.fixture
def net(app, monkeypatch):
    n = Net()
    capture.reset(httpx.MockTransport(n.handler))
    monkeypatch.setattr(LLMInterface, "_provider_clients", {"google": GeminiKey("g-test-key")})
    monkeypatch.setattr(call, "_wait", lambda seconds: None)
    return n

@pytest.fixture(autouse=True)
def _no_real_model_calls():
    """No test reaches a real model: a call that isn't answered by the `ai`
    fixture fails as a connection error, and is recorded like one."""
    from llm_chat.services.generation import capture
    httpx = capture.http_lib

    def refuse(request):
        raise httpx.ConnectError("No model in tests: use the ai fixture.", request=request)
    capture.reset(httpx.MockTransport(refuse))
    yield
    capture.reset()


def safety_plan_off(provider_id, **flags):
    """The study has no safety plan: the admin lets each study choose, and this
    study turns it off (services/study_features.py). Not committed."""
    from llm_chat.models import AdminSettings, ProviderFeatureFlags
    if AdminSettings.query.filter_by(setting_name="require_safety_plan").first() is None:
        _db.session.add(AdminSettings(setting_name="require_safety_plan", setting_value="false"))
    _db.session.add(ProviderFeatureFlags(provider_id=provider_id, require_safety_plan=False, **flags))


def start_exercise(login_as, design, patient):
    """The participant starts the design's exercise and agrees to the safety
    information: (their client, the Conversation)."""
    from llm_chat.models import ChatTemplate, Conversation
    template = (ChatTemplate.query.join(ChatTemplate.window).filter_by(patient_id=patient.id)
                .filter(ChatTemplate.flow_chat_id == design.chat.id).one())
    client = login_as(patient)
    conv_id = client.post("/api/windows/start_conversation", json={"template_id": template.id}).get_json()[
        "conversation_id"]
    client.post(f"/api/conversation/{conv_id}/consent", json={})
    return client, _db.session.get(Conversation, conv_id)


@pytest.fixture
def ai(monkeypatch):
    """The model, answered at the HTTP layer, so every call goes through
    services/generation and leaves its record. Test models are local
    (OpenAI-compatible). ai.requests: each request body, parsed.
    ai.respond(n, body): the nth reply, as text, an httpx.Response, or an
    exception to raise; by default "reply n". Retries don't wait."""
    import json

    from llm_chat.services.generation import call, capture
    httpx = capture.http_lib

    class AI:
        def __init__(self):
            self.requests = []
            self.respond = lambda n, body: f"reply {n}"
            # The instructions sent with each call, kept up to date.
            self.prompts = _Live(self.systems)
            self.sent_histories = _Live(self.histories)

        def histories(self):
            return [[m for m in body["messages"] if m["role"] != "system"] for body in self.requests]

        def systems(self):
            return [next((m["content"] for m in body["messages"] if m["role"] == "system"), None)
                    for body in self.requests]

    state = AI()

    def handler(request):
        body = json.loads(request.content)
        state.requests.append(body)
        out = state.respond(len(state.requests), body)
        if isinstance(out, Exception):
            raise out
        if isinstance(out, httpx.Response):
            return out
        return httpx.Response(200, json=chat_completion(out))

    capture.reset(httpx.MockTransport(handler))
    monkeypatch.setattr(call, "_wait", lambda seconds: None)
    return state


@pytest.fixture(autouse=True)
def _reset_login_rate_limit():
    """Clear the module-global IP rate-limit state between tests so login
    tests don't leak attempt counts into one another."""
    from llm_chat.routes import auth as auth_module
    auth_module._login_attempts.clear()
    yield
    auth_module._login_attempts.clear()


@pytest.fixture
def make_user(app):
    """Factory: create and persist a User with a known password."""
    def _make(username, role="user", password="pw-12345", **kwargs):
        user = User(
            username=username,
            email=kwargs.pop("email", f"{username}@example.test"),
            role=role,
            **kwargs,
        )
        user.set_password(password)
        _db.session.add(user)
        _db.session.commit()
        return user
    return _make


@pytest.fixture
def login_as(app):
    """Return a fresh test client already authenticated as `user`, by seeding
    the Flask-Login session cookie directly (see flask_login_test_pattern).

    A new client per call avoids cross-identity session bleed that occurs when
    one client's session cookie is rewritten between requests.
    """
    def _login(user):
        # Tests run inside a single app context, and Flask-Login caches the
        # resolved user on `g`. Clear it so switching identity mid-test takes
        # effect instead of returning the previously cached user.
        from flask import g
        g.pop("_login_user", None)

        c = app.test_client()
        with c.session_transaction() as sess:
            sess["_user_id"] = str(user.id)
            sess["_fresh"] = True
        return c
    return _login


@pytest.fixture
def v2(db):
    """The redesigned participant pages switched on (participant_ui = v2)."""
    from llm_chat.models import AdminSettings
    db.session.add(AdminSettings(setting_name="participant_ui", setting_value="v2"))
    db.session.commit()


# ── A seeded participant study (participant_nav and the participant pages) ──

NOW = 1_800_000_000.0
DAY = 86_400.0


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(time, "time", lambda: NOW)
    return NOW


@pytest.fixture
def study(app, frozen, make_user):
    """A participant with windows in every state, plus another participant's
    window that must never show up. Time is frozen at NOW."""
    from llm_chat.models import ChatTemplate, ChatWindow, Conversation, Message, Model, ProviderPatient

    s = {}
    model = Model(name="test-model", provider="local", model_identifier="test")
    _db.session.add(model)
    _db.session.flush()
    provider = make_user("prov", role="provider")
    patient = make_user("pt")
    other = make_user("pt2")
    _db.session.add_all([ProviderPatient(provider_id=provider.id, patient_id=patient.id),
                         ProviderPatient(provider_id=provider.id, patient_id=other.id)])

    def window(title, start, end, user=patient, visible=True, status="scheduled", **kw):
        w = ChatWindow(patient_id=user.id, provider_id=provider.id, title=title,
                       description=f"About {title}", start_date=NOW + start, end_date=NOW + end,
                       visible=visible, status=status, created_at=NOW - 40 * DAY, **kw)
        _db.session.add(w)
        _db.session.flush()
        return w

    def template(w, title, order, visible=True):
        t = ChatTemplate(window_id=w.id, title=title, purpose=f"Purpose of {title}", model_id=model.id,
                         order_index=order, visible=visible, created_at=NOW - 40 * DAY)
        _db.session.add(t)
        _db.session.flush()
        return t

    def conversation(t=None, user=patient, messages=0, visible=True, updated=-DAY, title=None):
        c = Conversation(user_id=user.id, title=title or (t.title if t else "Free chat"), model_id=model.id,
                         window_id=t.window_id if t else None, template_id=t.id if t else None,
                         visible=visible, created_at=NOW + updated - 600, updated_at=NOW + updated)
        _db.session.add(c)
        _db.session.flush()
        for i in range(messages):
            _db.session.add(Message(conversation_id=c.id, role="user" if i % 2 == 0 else "assistant",
                                    content=f"message {i}", timestamp=NOW + updated - 500 + i))
        return c

    # Week 1: open now. One started, one not, one hidden template.
    s["week1"] = w1 = window("Week 1", -2 * DAY, 5 * DAY, flow_name="CBT", phase_label="Week 1")
    s["thoughts"] = t1 = template(w1, "Thought records", 0)
    s["checkin"] = template(w1, "Check-in", 1)
    template(w1, "Hidden chat", 2, visible=False)
    s["thoughts_conv"] = conversation(t1, messages=4, updated=-3600)
    # Week 2: opens in five days.
    s["week2"] = w2 = window("Week 2", 5 * DAY, 12 * DAY, flow_name="CBT", phase_label="Week 2")
    s["activation"] = template(w2, "Behavioral activation", 0)
    # Intro: ended three days ago, report not generated yet.
    s["intro"] = w3 = window("Intro", -10 * DAY, -3 * DAY, flow_name="CBT", phase_label="Intro")
    s["welcome_conv"] = conversation(template(w3, "Welcome", 0), messages=2, updated=-4 * DAY)
    template(w3, "Never started", 1)
    # Characters: always available; one conversation created but never sent to.
    s["characters"] = w5 = window("Characters", -30 * DAY, 300 * DAY, flow_name="Characters")
    s["sky"] = template(w5, "Sky", 0)
    s["star"] = star = template(w5, "Star", 1)
    s["star_conv"] = conversation(star, messages=0, updated=-2 * DAY)
    # Pilot: ended, report ready.
    s["pilot"] = w6 = window("Pilot", -60 * DAY, -50 * DAY, status="report_ready", flow_name="Pilot")
    s["pilot_conv"] = conversation(template(w6, "Pilot chat", 0), messages=2, updated=-50 * DAY)
    # A hidden window, open by date, with a conversation.
    s["hidden"] = w4 = window("Hidden window", -DAY, DAY, visible=False)
    conversation(template(w4, "Secret", 0), messages=2, updated=-600)
    # Conversations outside any window.
    conversation(messages=2, updated=-20 * DAY, title="Old free chat")
    conversation(messages=0, visible=False, updated=-21 * DAY, title="Empty hidden chat")
    conversation(messages=2, visible=False, updated=-22 * DAY, title="Hidden chat with messages")
    # Another participant's open window.
    w7 = window("Someone else's week", -DAY, DAY, user=other)
    conversation(template(w7, "Not yours", 0), user=other, messages=2)

    _db.session.commit()
    s.update(provider=provider, patient=patient, other=other, model=model)
    return s


# ── A researcher's study design, for the Study Design APIs ──

@pytest.fixture
def design(app, make_user, login_as):
    """A researcher with one participant and an always-available flow with
    one group and one exercise ("Meet Sky"). design.enroll() enrolls the
    participant through the API, as the researcher."""
    from types import SimpleNamespace

    from llm_chat.models import FlowChat, FlowPhase, Model, ProviderPatient, StudyFlow

    model = Model(name="test-model", provider="local", model_identifier="test")
    _db.session.add(model)
    provider = make_user("prov", role="provider")
    patient = make_user("pt")
    _db.session.add(ProviderPatient(provider_id=provider.id, patient_id=patient.id))
    flow = StudyFlow(provider_id=provider.id, name="CBT skills", flow_type="always")
    _db.session.add(flow)
    _db.session.flush()
    phase = FlowPhase(flow_id=flow.id, name="Getting started", order_index=0)
    _db.session.add(phase)
    _db.session.flush()
    chat = FlowChat(phase_id=phase.id, title="Meet Sky", model_id=model.id, order_index=0)
    _db.session.add(chat)
    _db.session.commit()

    def enroll(who=None):
        resp = login_as(provider).post(f"/api/provider/flows/{flow.id}/enroll",
                                       json={"patient_ids": [(who or patient).id]})
        assert resp.status_code == 200, resp.get_json()

    return SimpleNamespace(model=model, provider=provider, patient=patient, flow=flow, phase=phase,
                           chat=chat, enroll=enroll)
