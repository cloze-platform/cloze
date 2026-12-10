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
