"""Who sets safety checks: an admin picks the classifier (only a model that
can classify), a researcher turns checks on for their study (only once a
classifier is set). Both are audited."""
import json

import pytest

from llm_chat.models import AdminSettings, AuditLog, Model, ProviderFeatureFlags, SafetyCheck, WorkerHeartbeat
from llm_chat.services.safety import settings as safety_settings


@pytest.fixture
def people(make_user):
    return {"admin": make_user("adm", role="admin"), "researcher": make_user("res", role="provider"),
            "participant": make_user("pt")}


@pytest.fixture
def models(db):
    rows = {"google": Model(name="Gemini 4 Hydrogen", provider="google", model_identifier="gemini-4-hydrogen"),
            "openai": Model(name="GPT", provider="openai", model_identifier="gpt-x")}
    db.session.add_all(rows.values())
    db.session.commit()
    return rows


def test_an_admin_sets_the_classifier_and_its_audited(people, models, login_as, db):
    client = login_as(people["admin"])
    body = client.put("/api/admin/safety", json={"classifier_model_id": models["google"].id}).get_json()
    assert body["classifier_model_id"] == models["google"].id
    assert safety_settings.classifier_model().id == models["google"].id
    entry = AuditLog.query.filter_by(action="safety_classifier_changed").one()
    assert json.loads(entry.details) == {"setting": "safety_classifier_model_id", "old": None,
                                         "new": models["google"].id}
    assert client.put("/api/admin/safety", json={"classifier_model_id": None}).status_code == 200
    assert safety_settings.classifier_model() is None


@pytest.mark.parametrize("value", ["openai", 9999, "7", True])
def test_only_a_model_that_can_classify_is_accepted(people, models, login_as, value):
    model_id = models[value].id if value == "openai" else value
    resp = login_as(people["admin"]).put("/api/admin/safety", json={"classifier_model_id": model_id})
    assert resp.status_code == 400 and safety_settings.classifier_model() is None


def test_the_generic_settings_route_cant_set_the_classifier(people, models, login_as):
    resp = login_as(people["admin"]).post("/api/admin/settings",
                                          json={"safety_classifier_model_id": models["openai"].id})
    assert resp.status_code == 400
    assert AdminSettings.query.filter_by(setting_name="safety_classifier_model_id").first() is None


def test_both_settings_pages_say_checks_arent_ready_for_participants(people, login_as):
    for who, page in (("admin", "/admin/dashboard"), ("researcher", "/provider/settings")):
        html = login_as(people[who]).get(page).get_data(as_text=True)
        assert "Under development</span>" in html and "Not ready for use with participants yet." in html


def test_only_admins_see_or_change_it(people, login_as):
    for who in ("researcher", "participant"):
        client = login_as(people[who])
        assert client.get("/api/admin/safety").status_code in (302, 403)
        assert client.put("/api/admin/safety", json={"classifier_model_id": None}).status_code in (302, 403)


def test_the_status_shows_the_worker_and_the_backlog(people, models, login_as, db, monkeypatch):
    import time
    now = time.time()
    db.session.add(WorkerHeartbeat(name="safety:host:1", lane="safety", started_at=now - 100, beat_at=now - 5))
    db.session.add_all([SafetyCheck(kind="message", status="pending", created_at=now - 120),
                        SafetyCheck(kind="message", status="failed", created_at=now - 60),
                        SafetyCheck(kind="reply", status="done", created_at=now - 30)])
    db.session.commit()
    client = login_as(people["admin"])
    status = client.get("/api/admin/safety").get_json()
    assert status["worker"]["age_seconds"] <= 10 and status["waiting"] == 1 and status["failed"] == 1
    assert status["done"] == 1 and status["oldest_waiting_seconds"] >= 100
    assert {m["name"]: m["can_classify"] for m in status["models"]} == {"Gemini 4 Hydrogen": True, "GPT": False}
    after = client.post("/api/admin/safety/requeue-failed", json={}).get_json()
    assert after["requeued"] == 1 and after["failed"] == 0 and after["waiting"] == 2


def test_a_researcher_turns_checks_on_only_once_a_classifier_is_set(people, models, login_as, db):
    client = login_as(people["researcher"])
    flags = client.get("/api/provider/my-flags").get_json()
    assert (flags["safety_checks"], flags["safety_classifier"], flags["safety_alert_level"]) == ("off", None, "intent")
    assert flags["safety_classifier_provider"] is None
    assert client.put("/api/provider/my-flags", json={"safety_checks": "record"}).status_code == 400
    safety_settings.set_classifier(models["google"].id)
    db.session.commit()
    assert client.put("/api/provider/my-flags", json={"safety_checks": "alert",
                                                      "safety_alert_level": "plan"}).status_code == 200
    row = ProviderFeatureFlags.query.filter_by(provider_id=people["researcher"].id).one()
    assert (row.safety_checks, row.safety_alert_level) == ("alert", "plan")
    entry = AuditLog.query.filter_by(action="update_provider_content").order_by(AuditLog.id.desc()).first()
    changes = json.loads(entry.details)["changes"]
    assert changes["safety_checks"] == [None, "alert"] and changes["safety_alert_level"] == [None, "plan"]
    flags = client.get("/api/provider/my-flags").get_json()
    assert (flags["safety_classifier"], flags["safety_classifier_provider"]) == ("Gemini 4 Hydrogen", "Google")
    assert client.put("/api/provider/my-flags", json={"safety_checks": "off"}).status_code == 200
    assert ProviderFeatureFlags.query.filter_by(provider_id=people["researcher"].id).one().safety_checks is None


@pytest.mark.parametrize("field,value", [("safety_checks", "hold"), ("safety_alert_level", "none"),
                                         ("safety_alert_level", "everything")])
def test_bad_values_are_refused(people, models, login_as, db, field, value):
    safety_settings.set_classifier(models["google"].id)
    db.session.commit()
    resp = login_as(people["researcher"]).put("/api/provider/my-flags", json={field: value})
    assert resp.status_code == 400


def test_a_study_showing_off_is_off_whatever_admin_settings_hold(people, models, db):
    """Off is stored as no value. An AdminSettings row of the same name (none
    is written today) must never turn a study's checks on behind its page."""
    from llm_chat.utils.settings_resolution import Settings
    safety_settings.set_classifier(models["google"].id)
    db.session.add(AdminSettings(setting_name="safety_checks", setting_value="alert"))
    db.session.add(ProviderFeatureFlags(provider_id=people["researcher"].id))
    db.session.commit()
    assert safety_settings.mode_for(Settings(people["researcher"].id)) is None
    flags = ProviderFeatureFlags.query.filter_by(provider_id=people["researcher"].id).one()
    flags.safety_checks = "record"
    db.session.commit()
    assert safety_settings.mode_for(Settings(people["researcher"].id)) == "record"


@pytest.mark.parametrize("name", ["safety_checks", "safety_alert_level"])
def test_the_generic_settings_route_cant_set_a_studys_safety_checks(people, login_as, name):
    resp = login_as(people["admin"]).post("/api/admin/settings", json={name: "alert"})
    assert resp.status_code == 400
    assert AdminSettings.query.filter_by(setting_name=name).first() is None
