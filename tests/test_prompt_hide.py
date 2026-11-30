"""Saved prompts can be hidden (kept in the admin library, marked, not
offered to researchers; shown again later) or deleted (gone from every list
for good). Either way chats already using a prompt keep working, and who did
it and when is kept."""
import json

import pytest

from llm_chat.extensions import db
from llm_chat.models import AuditLog, ChatTemplate, ChatWindow, SystemPrompt
from llm_chat.utils.prompt_access import backfill_turned_off_prompts


@pytest.fixture
def library(design, make_user):
    admin = make_user("adm", role="admin")
    shared = SystemPrompt(name="Anxiety Support", content="Anxiety.", domain_prompt_id="anxiety")
    mine = SystemPrompt(name="Two voices", content="Sky and Star.", created_by=design.provider.id)
    db.session.add_all([shared, mine])
    db.session.commit()
    design.admin, design.shared, design.mine = admin, shared, mine
    return design


def offered(client):
    return {p["name"] for p in client.get("/api/system_prompts").get_json()}


def admin_list(client):
    return {p["name"]: p for p in client.get("/api/admin/prompts").get_json()}


def test_hiding_stops_offering_it_and_showing_again_undoes_it(library, login_as):
    assert "Anxiety Support" in offered(login_as(library.provider))
    resp = login_as(library.admin).put(f"/api/admin/prompts/{library.shared.id}", json={"hidden": True})
    assert resp.get_json()["prompt_status"] == "hidden"

    assert "Anxiety Support" not in offered(login_as(library.provider))
    row = admin_list(login_as(library.admin))["Anxiety Support"]
    assert (row["status"], row["hidden_by"], row["owner"]) == ("hidden", "adm", None)
    assert row["hidden_at"] is not None

    login_as(library.admin).put(f"/api/admin/prompts/{library.shared.id}", json={"hidden": False})
    assert "Anxiety Support" in offered(login_as(library.provider))
    assert [e.action for e in AuditLog.query.filter_by(target_id=library.shared.id)] == ["prompt_hidden", "prompt_shown"]


def test_the_older_visible_switch_means_the_same(library, login_as):
    login_as(library.admin).put(f"/api/admin/prompts/{library.shared.id}", json={"visible": False})
    assert db.session.get(SystemPrompt, library.shared.id).status == "hidden"
    assert login_as(library.admin).put(f"/api/admin/prompts/{library.shared.id}", json={"hidden": "yes"}).status_code == 400


def test_deleting_takes_it_out_of_every_list_for_good(library, login_as):
    admin = login_as(library.admin)
    assert admin.delete(f"/api/admin/prompts/{library.shared.id}", json={}).status_code == 200
    prompt = db.session.get(SystemPrompt, library.shared.id)
    assert (prompt.status, prompt.deleted_by, prompt.visible) == ("deleted", library.admin.id, False)
    assert "Anxiety Support" not in admin_list(login_as(library.admin))
    assert "Anxiety Support" not in offered(login_as(library.provider))
    assert login_as(library.admin).delete(f"/api/admin/prompts/{library.shared.id}", json={}).status_code == 404


def test_chats_already_using_it_keep_working(library, login_as):
    library.chat.system_prompt_id = library.mine.id
    window = ChatWindow(patient_id=library.patient.id, provider_id=library.provider.id, title="W", start_date=0, end_date=1)
    db.session.add(window)
    db.session.flush()
    copy = ChatTemplate(window_id=window.id, title="T", model_id=library.model.id, system_prompt_id=library.mine.id)
    db.session.add(copy)
    db.session.commit()

    login_as(library.admin).put(f"/api/admin/prompts/{library.mine.id}", json={"hidden": True})
    assert "Sky and Star." in copy.get_system_prompt_content()
    # The exercise can still be saved with the prompt it has.
    resp = login_as(library.provider).put(f"/api/provider/chats/{library.chat.id}",
                                          json={"title": "Renamed", "system_prompt_id": library.mine.id})
    assert resp.status_code == 200
    assert admin_list(login_as(library.admin))["Two voices"]["used_in"] == {"exercises": 1, "participant_chats": 1}


def test_a_researcher_sees_their_own_prompt_marked_when_an_admin_hides_it(library, login_as):
    login_as(library.admin).put(f"/api/admin/prompts/{library.mine.id}", json={"hidden": True})
    researcher = login_as(library.provider)
    [mine] = researcher.get("/api/provider/prompts").get_json()
    assert mine["hidden"] is True
    assert "Two voices" not in offered(researcher)
    # Their own Delete deletes it, with them as who.
    assert login_as(library.provider).delete(f"/api/provider/prompts/{library.mine.id}", json={}).status_code == 200
    assert db.session.get(SystemPrompt, library.mine.id).deleted_by == library.provider.id
    assert login_as(library.provider).get("/api/provider/prompts").get_json() == []


def test_only_admins_hide_or_delete_shared_prompts(library, login_as):
    researcher = login_as(library.provider)
    assert researcher.put(f"/api/admin/prompts/{library.shared.id}", json={"hidden": True}).status_code == 403
    assert login_as(library.provider).delete(f"/api/admin/prompts/{library.shared.id}", json={}).status_code == 403


def test_prompts_turned_off_before_are_marked_deleted_with_who_and_when(library):
    """Before these columns, Delete only turned a prompt off (visible False)."""
    library.shared.visible = False
    library.mine.visible = False
    db.session.add(AuditLog(actor_id=library.admin.id, action="prompt_deleted", target_type="system_prompt",
                            target_id=library.shared.id, details=json.dumps({"name": "Anxiety Support"}), created_at=1000.0))
    db.session.commit()
    assert backfill_turned_off_prompts() == 2
    shared, mine = db.session.get(SystemPrompt, library.shared.id), db.session.get(SystemPrompt, library.mine.id)
    assert (shared.status, shared.deleted_at, shared.deleted_by) == ("deleted", 1000.0, library.admin.id)
    assert mine.status == "deleted" and mine.deleted_by is None and mine.deleted_at is not None
    assert backfill_turned_off_prompts() == 0
