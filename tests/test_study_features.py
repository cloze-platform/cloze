"""Study features: the admin decides what a server allows, and each study
decides what it uses (services/study_features.py)."""
import json

import pytest

from llm_chat.models import AdminSettings, AuditLog, ProviderFeatureFlags, SavedSelection
from llm_chat.services import study_features as sf


def set_admin(db, key, value):
    row = AdminSettings.query.filter_by(setting_name=key).first() or AdminSettings(setting_name=key)
    row.setting_value = json.dumps(value)
    db.session.add(row)
    db.session.commit()


def set_study(db, provider, column, value):
    flags = (ProviderFeatureFlags.query.filter_by(provider_id=provider.id).first()
             or ProviderFeatureFlags(provider_id=provider.id))
    setattr(flags, column, value)
    db.session.add(flags)
    db.session.commit()


# ── The rule ──

# A floor, on the Notebook's column, to try the REQUIRE kind.
REQUIRED = sf.Feature("notebook_enabled", "test_required_everywhere", sf.REQUIRE, "Required thing")


@pytest.mark.parametrize("admin, study, on, locked", [
    (None, None, True, False),     # today's default: on everywhere, each study chooses
    (None, False, False, False),
    (True, True, True, False),
    (False, None, False, True),    # the admin's switch off: off in every study
    (False, True, False, True),
])
def test_allow_the_admin_switch_is_a_ceiling(db, make_user, admin, study, on, locked):
    prov = make_user("prov", role="provider")
    if admin is not None:
        set_admin(db, "users_can_save_selections", admin)
    if study is not None:
        set_study(db, prov, "notebook_enabled", study)
    assert sf.enabled(sf.NOTEBOOK, prov.id) is on
    assert sf.locked(sf.NOTEBOOK, prov.id) is locked
    assert sf.state(sf.NOTEBOOK, prov.id) == {"on": study is not False, "effective": on, "locked": locked}


@pytest.mark.parametrize("admin, study, on, locked", [
    (None, None, True, True),      # no admin row: required everywhere
    (True, False, True, True),     # a study can't turn it off
    (False, None, True, False),    # the admin lets each study choose; a study's NULL is on
    (False, True, True, False),
    (False, False, False, False),
])
def test_require_the_admin_switch_is_a_floor(db, make_user, admin, study, on, locked):
    prov = make_user("prov", role="provider")
    if admin is not None:
        set_admin(db, "test_required_everywhere", admin)
    if study is not None:
        set_study(db, prov, "notebook_enabled", study)
    assert sf.enabled(REQUIRED, prov.id) is on
    assert sf.locked(REQUIRED, prov.id) is locked


def test_a_study_column_of_the_same_name_doesnt_override_the_admin(db, make_user):
    # Settings.get would let the study's value win; the rule reads the admin's row only.
    prov = make_user("prov", role="provider")
    same = sf.Feature("notebook_enabled", "notebook_enabled", sf.ALLOW, "Same name")
    set_admin(db, "notebook_enabled", False)
    set_study(db, prov, "notebook_enabled", True)
    assert sf.enabled(same, prov.id) is False


# ── The researcher's choice ──

@pytest.fixture
def researcher(make_user, login_as):
    return login_as(make_user("prov", role="provider"))


def features(client):
    return client.get("/api/provider/my-flags").get_json()["study_features"]


def test_a_study_starts_with_the_notebook_on_and_can_turn_it_off(researcher):
    assert features(researcher)["notebook_enabled"] == {"on": True, "effective": True, "locked": False}
    assert researcher.put("/api/provider/my-flags", json={"notebook_enabled": False}).status_code == 200
    assert features(researcher)["notebook_enabled"] == {"on": False, "effective": False, "locked": False}
    assert researcher.put("/api/provider/my-flags", json={"notebook_enabled": True}).status_code == 200
    assert features(researcher)["notebook_enabled"]["effective"] is True


@pytest.mark.parametrize("bad", ["false", "", None, 0, 1, ["no"]])
def test_only_true_or_false_is_accepted(researcher, bad):
    researcher.put("/api/provider/my-flags", json={"notebook_enabled": False})
    assert researcher.put("/api/provider/my-flags", json={"notebook_enabled": bad}).status_code == 400
    assert features(researcher)["notebook_enabled"]["on"] is False


def test_a_study_cant_turn_on_what_the_admin_turned_off(researcher, db):
    set_admin(db, "users_can_save_selections", False)
    assert features(researcher)["notebook_enabled"] == {"on": True, "effective": False, "locked": True}
    resp = researcher.put("/api/provider/my-flags", json={"notebook_enabled": True})
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "Notebook: Your admin has turned this off on this Cloze."
    assert researcher.put("/api/provider/my-flags", json={"notebook_enabled": False}).status_code == 200


def test_the_audit_log_records_the_change(researcher):
    researcher.put("/api/provider/my-flags", json={"notebook_enabled": False})
    last = AuditLog.query.filter_by(action="update_provider_content").order_by(AuditLog.id.desc()).first()
    details = json.loads(last.details)
    assert details["notebook_enabled"] is False
    assert details["changes"]["notebook_enabled"] == [None, False]


def test_it_reaches_participants_the_next_time_a_page_loads(researcher):
    changes = researcher.get("/api/provider/study/reach?fields=notebook_enabled").get_json()["changes"]
    assert [c["rule"] for c in changes] == ["page_load"]


# ── What participants get with the Notebook off ──

@pytest.fixture
def saved(study, db):
    line = SavedSelection(user_id=study["patient"].id, conversation_id=study["thoughts_conv"].id,
                          selection_text="A line I kept")
    study["thoughts_conv"].consent_provided = True
    db.session.add(line)
    db.session.commit()
    return line


def _save(client, study):
    return client.post("/api/save_selection", json={"conversation_id": study["thoughts_conv"].id,
                                                     "text": "Another line"})


def test_the_notebook_is_on_by_default(study, login_as, v2, saved):
    pt = login_as(study["patient"])
    assert 'href="/notebook"' in pt.get("/dashboard").get_data(as_text=True)
    assert pt.get("/notebook").status_code == 200
    assert f'data-save-to="{study["thoughts_conv"].id}"' in pt.get(
        f"/exercise/{study['thoughts_conv'].id}").get_data(as_text=True)
    assert _save(pt, study).status_code == 200


def test_off_hides_the_notebook_and_saving_and_keeps_what_was_saved(study, login_as, v2, saved, db):
    set_study(db, study["provider"], "notebook_enabled", False)
    pt = login_as(study["patient"])

    assert 'href="/notebook"' not in pt.get("/dashboard").get_data(as_text=True)    # menu and tabs
    assert pt.get("/notebook").status_code == 404
    assert pt.get(f"/notebook/page/{study['thoughts_conv'].id}").status_code == 404
    html = pt.get(f"/exercise/{study['thoughts_conv'].id}").get_data(as_text=True)
    assert 'id="pane-notebook"' not in html and "data-save-to" not in html
    resp = _save(pt, study)
    assert resp.status_code == 403 and resp.get_json()["error"] == "This study doesn't use the notebook."
    assert pt.get("/api/user/settings-flags").get_json()["users_can_save_selections"] is False

    assert SavedSelection.query.filter_by(user_id=study["patient"].id).count() == 1
    set_study(db, study["provider"], "notebook_enabled", True)
    assert "A line I kept" in pt.get(f"/notebook/page/{study['thoughts_conv'].id}").get_data(as_text=True)


def test_a_test_participant_gets_what_participants_get(study, login_as, v2, saved, db):
    study["patient"].is_test = True
    set_study(db, study["provider"], "notebook_enabled", False)
    assert login_as(study["patient"]).get("/notebook").status_code == 404


def test_the_researcher_can_still_save_quotes(study, login_as, v2, saved, db):
    set_study(db, study["provider"], "notebook_enabled", False)
    assert _save(login_as(study["provider"]), study).status_code == 200


def test_the_admin_switch_off_turns_it_off_in_every_study(study, login_as, v2, saved, db):
    set_admin(db, "users_can_save_selections", False)
    set_study(db, study["provider"], "notebook_enabled", True)
    pt = login_as(study["patient"])
    assert pt.get("/notebook").status_code == 404
    assert _save(pt, study).status_code == 403


# ── The safety plan: the admin's switch is a floor ──

def test_every_study_requires_a_safety_plan_until_the_admin_lets_each_choose(researcher, db):
    assert features(researcher)["require_safety_plan"] == {"on": True, "effective": True, "locked": True}
    resp = researcher.put("/api/provider/my-flags", json={"require_safety_plan": False})
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "Safety plan: Your admin requires this in every study."

    set_admin(db, "require_safety_plan", False)
    assert features(researcher)["require_safety_plan"] == {"on": True, "effective": True, "locked": False}
    assert researcher.put("/api/provider/my-flags", json={"require_safety_plan": False}).status_code == 200
    assert features(researcher)["require_safety_plan"]["effective"] is False


def test_a_study_without_a_safety_plan_has_no_tab_and_no_gate(study, login_as, v2, db):
    pt = login_as(study["patient"])
    assert 'href="/safety-plan"' in pt.get("/dashboard").get_data(as_text=True)
    assert pt.post("/api/windows/start_conversation",
                   json={"template_id": study["checkin"].id}).status_code == 403    # no approved plan yet

    set_admin(db, "require_safety_plan", False)
    set_study(db, study["provider"], "require_safety_plan", False)
    assert 'href="/safety-plan"' not in pt.get("/dashboard").get_data(as_text=True)
    assert pt.post("/api/windows/start_conversation",
                   json={"template_id": study["checkin"].id}).status_code == 200
    assert pt.get("/api/user/settings-flags").get_json()["require_safety_plan"] is False


def test_a_study_that_hasnt_chosen_requires_one(study, login_as, v2, db):
    set_admin(db, "require_safety_plan", False)    # each study chooses; this one hasn't
    pt = login_as(study["patient"])
    assert 'href="/safety-plan"' in pt.get("/dashboard").get_data(as_text=True)
    assert pt.post("/api/windows/start_conversation",
                   json={"template_id": study["checkin"].id}).status_code == 403


# ── Things to avoid: the admin's switch is a ceiling ──

def _add_avoid(client):
    return client.post("/api/safety-plan/anti-pattern", json={"pattern": "No pep talks"})


def test_a_study_can_turn_off_adding_things_to_avoid(study, login_as, v2, db):
    assert _add_avoid(login_as(study["patient"])).status_code != 403
    set_study(db, study["provider"], "allow_patient_anti_patterns", False)
    resp = _add_avoid(login_as(study["patient"]))
    assert resp.status_code == 403 and resp.get_json()["error"] == "This study doesn't let you add things to avoid."


def test_the_admin_can_turn_off_things_to_avoid_everywhere(study, login_as, db):
    set_admin(db, "allow_patient_anti_patterns", False)
    set_study(db, study["provider"], "allow_patient_anti_patterns", True)
    assert _add_avoid(login_as(study["patient"])).status_code == 403
    assert features(login_as(study["provider"]))["allow_patient_anti_patterns"]["locked"] is True


@pytest.mark.parametrize("field", ["require_safety_plan", "allow_patient_anti_patterns"])
def test_both_reach_participants_the_next_time_a_page_loads(researcher, field):
    changes = researcher.get(f"/api/provider/study/reach?fields={field}").get_json()["changes"]
    assert [c["rule"] for c in changes] == ["page_load"]


def test_the_admin_no_longer_sets_them_per_researcher(make_user, login_as):
    prov = make_user("prov", role="provider")
    admin = login_as(make_user("adm", role="admin"))
    flags = admin.get(f"/api/admin/provider/{prov.id}/feature-flags").get_json()["flags"]
    assert "require_safety_plan" not in flags and "allow_patient_anti_patterns" not in flags
    admin.post(f"/api/admin/provider/{prov.id}/feature-flags", json={"require_safety_plan": False})
    assert ProviderFeatureFlags.query.filter_by(provider_id=prov.id).one().require_safety_plan is None


# ── YouTube videos: the admin's switch only ──

VIDEO_LINE = "[Welcome video](https://youtu.be/dQw4w9WgXcQ)"


@pytest.mark.parametrize("save", [
    lambda c, body: c.post("/api/provider/study-pages", json={"title": "About", "body_md": body}),
    lambda c, body: c.put("/api/provider/my-flags", json={"study_message": body}),
], ids=["page", "home message"])
def test_with_videos_off_a_video_line_is_refused(researcher, db, save):
    assert features(researcher) and researcher.get("/api/provider/my-flags").get_json()["videos_allowed"] is True
    set_admin(db, sf.VIDEOS_KEY, False)
    assert researcher.get("/api/provider/my-flags").get_json()["videos_allowed"] is False
    resp = save(researcher, f"Hello.\n\n{VIDEO_LINE}\n")
    assert resp.status_code == 400
    assert resp.get_json()["error"] == "Line 3: Videos aren't allowed on this Cloze. Your admin can turn them on."
    # A link inside a sentence isn't a video, so it's still fine.
    assert save(researcher, "See https://youtu.be/dQw4w9WgXcQ for more.").status_code in (200, 201)


def test_with_videos_off_participant_pages_build_no_player(study, login_as, v2, db):
    from llm_chat.models import StudyPage
    set_study(db, study["provider"], "study_message", f"Hello.\n\n{VIDEO_LINE}")
    page = StudyPage(owner_id=study["provider"].id, title="About", body_md=VIDEO_LINE, hidden=False, position=0)
    db.session.add(page)
    db.session.commit()
    pt = login_as(study["patient"])
    assert "data-videos" not in pt.get("/dashboard").get_data(as_text=True)

    set_admin(db, sf.VIDEOS_KEY, False)
    assert 'data-study-md data-videos="off"' in pt.get("/dashboard").get_data(as_text=True)
    assert 'data-study-md data-videos="off"' in pt.get(f"/pages/{page.id}").get_data(as_text=True)


# ── The admin's Settings page ──

@pytest.mark.parametrize("stored, on", [("False", False), ("True", True), ("false", False), ("true", True)])
def test_a_switch_stored_by_the_older_settings_page_is_read_as_a_boolean(db, make_user, stored, on):
    # Before this, "False" wasn't JSON, so it was read as the text "False": true.
    prov = make_user("prov", role="provider")
    db.session.add(AdminSettings(setting_name="users_can_save_selections", setting_value=stored))
    db.session.commit()
    assert sf.enabled(sf.NOTEBOOK, prov.id) is on


def test_the_settings_page_stores_a_switch_as_json_and_it_takes_effect(study, login_as, make_user, v2, saved):
    admin = login_as(make_user("adm", role="admin"))
    assert admin.post("/api/admin/settings", json={"users_can_save_selections": False}).status_code == 200
    assert AdminSettings.query.filter_by(setting_name="users_can_save_selections").one().setting_value == "false"
    assert admin.get("/api/admin/settings").get_json()["users_can_save_selections"] is False
    assert login_as(study["patient"]).get("/notebook").status_code == 404
