"""Settings' AI behaviour: what goes into every conversation (monitoring
disclosure, persona), Cloze's own layers shown read-only, and saved prompts
with the exercises that use them. Interaction context moved to Study Design."""
from llm_chat.extensions import db
from llm_chat.models import ProviderFeatureFlags, SystemPrompt


def test_clozes_own_layers_are_listed_in_order(design, login_as):
    layers = login_as(design.provider).get("/api/provider/content-defaults").get_json()["cloze_layers"]
    ids = [layer["id"] for layer in layers]
    assert ids[-2:] == ["clinical_safety", "pii_protection"] and "ai_honesty" in ids
    honesty = next(layer for layer in layers if layer["id"] == "ai_honesty")
    assert honesty["about"] == "It says it's an AI, and never claims to be a person."
    assert honesty["when"] == "Always" and honesty["included"] and honesty["content"].strip()


def test_clinical_safety_shows_whether_its_on_for_the_account(design, login_as):
    db.session.add(ProviderFeatureFlags(provider_id=design.provider.id, is_clinical_use=False))
    db.session.commit()
    layers = login_as(design.provider).get("/api/provider/content-defaults").get_json()["cloze_layers"]
    clinical = next(layer for layer in layers if layer["id"] == "clinical_safety")
    assert not clinical["included"] and "Off for your account." in clinical["when"]


def test_saved_prompts_list_the_exercises_that_use_them(design, login_as):
    mine = SystemPrompt(name="Two voices", content="Sky and Star.", created_by=design.provider.id)
    unused = SystemPrompt(name="Spare", content="Spare.", created_by=design.provider.id)
    db.session.add_all([mine, unused])
    db.session.flush()
    design.chat.system_prompt_id = mine.id
    db.session.commit()
    prompts = {p["name"]: p for p in login_as(design.provider).get("/api/provider/prompts").get_json()}
    assert prompts["Two voices"]["used_in"] == [{"chat_id": design.chat.id, "title": "Meet Sky"}]
    assert prompts["Spare"]["used_in"] == []


def test_the_settings_page_groups_what_the_ai_is_told(design, login_as):
    page = login_as(design.provider).get("/provider/settings").get_data(as_text=True)
    for text in ("AI behaviour", "In every conversation", "Always included by Cloze", "Saved prompts",
                 "Interaction context is now Study instructions, in Study Design."):
        assert text in page, text
    # Interaction context is edited in Study Design now, not here.
    assert 'id="contextOverride"' not in page


# ── Per-participant custom instructions: never used, now out of the API ──

def test_per_participant_custom_instructions_are_gone_from_the_api(design, login_as):
    client = login_as(design.provider)
    body = {"patient_id": design.patient.id, "custom_instructions": "Never composed or shown."}
    assert client.post("/api/provider/settings", json=body).status_code == 200
    saved = client.get(f"/api/provider/settings?patient_id={design.patient.id}").get_json()
    assert "custom_instructions" not in saved
    from llm_chat.models import ProviderSettings
    assert ProviderSettings.query.filter_by(patient_id=design.patient.id).one().custom_instructions is None
    assert "custom_instructions" not in (login_as(design.patient).get("/api/provider_settings").get_json() or {})
