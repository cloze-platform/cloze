"""A thinking level and a response schema (services/generation): sent only
when asked for, so every other request is built exactly as before, and
refused for a provider whose adapter can't send them."""
import json

import pytest
from test_generations import gemini_response, wire  # noqa: F401  (wire is a fixture)

from llm_chat.extensions import db
from llm_chat.models import Generation, Model
from llm_chat.services.generation import adapters, call, record

SCHEMA = {"type": "object", "properties": {"harmful": {"type": "boolean"}}, "required": ["harmful"]}


def model(provider, identifier="m-test"):
    row = Model(name=f"{provider} model", provider=provider, model_identifier=identifier, config="{}")
    db.session.add(row)
    db.session.flush()
    return row


@pytest.mark.parametrize("provider", sorted(adapters.BY_PROVIDER))
def test_a_request_without_the_new_settings_is_built_as_before(app, provider):
    adapter = adapters.BY_PROVIDER[provider]
    body = adapter.build("m-test", record.request_settings(0.7, 1000, 5), "Be kind.",
                         [{"role": "user", "content": "Hi"}])
    text = json.dumps(body)
    for key in ("thinkingConfig", "responseMimeType", "responseJsonSchema", "reasoning_effort", "response_format"):
        assert key not in text


def test_gemini_is_built_exactly_as_before_without_them(app):
    body = adapters.GeminiAdapter.build("gemini-x", record.request_settings(0.7, 1000, 5), "Be kind.",
                                        [{"role": "user", "content": "Hi"}])
    assert body == {"contents": [{"role": "user", "parts": [{"text": "Hi"}]}],
                    "systemInstruction": {"parts": [{"text": "Be kind."}]},
                    "generationConfig": {"temperature": 0.7, "maxOutputTokens": 1000},
                    "safetySettings": adapters.GEMINI_SAFETY_OFF, "store": False}


def test_gemini_asks_for_a_thinking_level_and_a_schema_when_told(app):
    settings = record.request_settings(0, 2048, None, "low", SCHEMA)
    config = adapters.GeminiAdapter.build("gemini-x", settings, None, [{"role": "user", "content": "Hi"}])[
        "generationConfig"]
    assert config["thinkingConfig"] == {"thinkingLevel": "low"}
    assert config["responseMimeType"] == "application/json"
    assert config["responseJsonSchema"] == SCHEMA
    assert config["temperature"] == 0


@pytest.mark.parametrize("provider", ["openai", "anthropic", "local"])
@pytest.mark.parametrize("override", [{"reasoning_level": "low"}, {"response_schema": SCHEMA}])
def test_other_providers_refuse_them_before_anything_is_sent(app, provider, override):
    with pytest.raises(ValueError):
        call.settings_for(model(provider), override)


def classify(m, after=None):
    return call.generate_prompt(m, "<conversation>…</conversation>", system="Check the reply.",
                                purpose="classifier", after=after,
                                config_override={"temperature": 0, "reasoning_level": "low",
                                                 "response_schema": SCHEMA, "timeout": 30})


def test_a_classifier_call_is_recorded_with_its_settings_and_kept_whole(wire, app):
    m = model("google", "gemini-4-hydrogen")
    result = classify(m)
    sent = wire.body()
    assert sent["systemInstruction"] == {"parts": [{"text": "Check the reply."}]}
    assert sent["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "low"}
    assert sent["generationConfig"]["responseJsonSchema"] == SCHEMA
    row = db.session.get(Generation, result.generation.id)
    assert (row.purpose, row.reasoning_level, row.temperature) == ("classifier", "low", 0)
    assert row.system_prompt_sha256 and row.raw_request_sha256   # kept whole: no message ids describe it
    assert record.rebuild(row) == sent


def test_a_job_tried_again_follows_its_previous_attempt(wire, app):
    m = model("google", "gemini-4-hydrogen")
    first = classify(m).generation
    second = classify(m, after=first).generation
    assert (second.attempt, second.retry_of_id) == (2, first.id)
    assert first.is_selected is False and second.is_selected is True
    assert json.loads(second.call_meta)["retry_reason"] == "job_retry"
    third = classify(m).generation   # a new job starts its own count
    assert (third.attempt, third.retry_of_id) == (1, None)
