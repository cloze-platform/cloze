"""The researcher's preview of what the AI is told: the saved settings with
unsaved values laid over them, each part labelled with where it's set.
Nothing is saved."""
from llm_chat.extensions import db
from llm_chat.models import FlowChat, Guide, ProviderFeatureFlags, SystemPrompt


def preview(client, chat, **unsaved):
    resp = client.post(f"/api/provider/chats/{chat.id}/prompt-preview", json=unsaved)
    assert resp.status_code == 200, resp.get_json()
    return {s["label"]: s for s in resp.get_json()["sections"]}


def test_preview_shows_the_saved_settings(design, login_as):
    design.chat.custom_system_prompt = "Explain the CBT triangle."
    db.session.add(ProviderFeatureFlags(provider_id=design.provider.id, system_context_override="A six-week pilot."))
    db.session.commit()

    sections = preview(login_as(design.provider), design.chat)
    assert sections["Exercise instructions"] == {"label": "Exercise instructions", "source": "exercise",
                                                 "text": "## Additional Instructions\n\nExplain the CBT triangle."}
    assert sections["Study instructions"]["text"] == "A six-week pilot."


def test_unsaved_values_are_laid_over_and_nothing_is_saved(design, login_as):
    design.chat.custom_system_prompt = "Saved text."
    db.session.add(ProviderFeatureFlags(provider_id=design.provider.id, system_context_override="Saved study."))
    db.session.commit()

    sections = preview(login_as(design.provider), design.chat, custom_system_prompt="Draft text.",
                       study_instructions="Draft study.", persona="Draft persona.")
    assert sections["Exercise instructions"]["text"].endswith("Draft text.")
    assert sections["Study instructions"]["text"] == "Draft study."
    assert sections["Persona"] == {"label": "Persona", "source": "settings", "text": "Draft persona."}

    db.session.expire_all()
    assert db.session.get(FlowChat, design.chat.id).custom_system_prompt == "Saved text."
    flags = ProviderFeatureFlags.query.filter_by(provider_id=design.provider.id).one()
    assert (flags.system_context_override, flags.persona_override) == ("Saved study.", None)


def test_blank_values_fall_back_to_clozes_defaults(design, login_as):
    sections = preview(login_as(design.provider), design.chat, study_instructions="  ", custom_system_prompt="")
    assert sections["Study instructions (Cloze's default)"]["source"] == "cloze"
    assert "Exercise instructions" not in sections


def test_a_saved_prompt_linked_to_a_domain_is_the_clinical_focus(design, login_as):
    prompt = SystemPrompt(name="Anxiety", content="", domain_prompt_id="anxiety", created_by=design.provider.id)
    db.session.add(prompt)
    db.session.commit()
    sections = preview(login_as(design.provider), design.chat, system_prompt_id=prompt.id)
    assert [s["source"] for label, s in sections.items() if label.startswith("Clinical focus")] == ["exercise"]


def test_someone_elses_prompt_is_refused(design, login_as, make_user):
    other = make_user("prov2", role="provider")
    prompt = SystemPrompt(name="Theirs", content="Not yours.", created_by=other.id)
    db.session.add(prompt)
    db.session.commit()
    resp = login_as(design.provider).post(f"/api/provider/chats/{design.chat.id}/prompt-preview",
                                          json={"system_prompt_id": prompt.id})
    assert resp.status_code == 400


def test_text_that_isnt_text_is_refused(design, login_as):
    resp = login_as(design.provider).post(f"/api/provider/chats/{design.chat.id}/prompt-preview",
                                          json={"study_instructions": ["a"]})
    assert resp.status_code == 400


def test_only_the_chats_researcher_can_preview_it(design, login_as, make_user):
    url = f"/api/provider/chats/{design.chat.id}/prompt-preview"
    assert login_as(make_user("prov2", role="provider")).post(url, json={}).status_code == 404
    assert login_as(design.patient).post(url, json={}).status_code == 403


def test_the_guide_shows_last_when_the_ai_may_read_it(design, login_as, v2, make_user):
    guide = Guide(owner_id=design.provider.id, title="The CBT triangle", body_md="Thoughts, feelings, actions.")
    theirs = Guide(owner_id=make_user("prov2", role="provider").id, title="Theirs", body_md="Not yours.")
    db.session.add_all([guide, theirs])
    db.session.commit()
    design.chat.guide_id = guide.id
    db.session.commit()
    client = login_as(design.provider)

    assert "Participant support guide: The CBT triangle" not in preview(client, design.chat)
    sections = list(preview(client, design.chat, guide_to_model=True).values())
    assert sections[-1]["label"] == "Participant support guide: The CBT triangle"
    assert sections[-1]["source"] == "exercise" and "<exercise_guide>" in sections[-1]["text"]
    assert db.session.get(FlowChat, design.chat.id).guide_to_model is False   # not saved

    url = f"/api/provider/chats/{design.chat.id}/prompt-preview"
    assert client.post(url, json={"guide_id": theirs.id, "guide_to_model": True}).status_code == 400
    assert client.post(url, json={"guide_to_model": "yes"}).status_code == 400
