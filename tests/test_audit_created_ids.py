"""An audit row for something just created names it by id."""
from llm_chat.models import AuditLog


def logged_id(action):
    return AuditLog.query.filter_by(action=action).one().target_id


def test_admin_model_and_prompt(make_user, login_as):
    admin = login_as(make_user("adm", role="admin"))
    model_id = admin.post("/api/admin/models", json={"name": "M", "provider": "google",
                                                      "model_identifier": "m-1"}).get_json()["id"]
    prompt_id = admin.post("/api/admin/prompts", json={"name": "P", "content": "Hi."}).get_json()["id"]
    assert logged_id("model_created") == model_id
    assert logged_id("prompt_created") == prompt_id


def test_researcher_prompt(make_user, login_as):
    researcher = login_as(make_user("res", role="provider"))
    prompt_id = researcher.post("/api/provider/prompts", json={"name": "P", "content": "Hi."}).get_json()["id"]
    assert logged_id("prompt_created") == prompt_id
