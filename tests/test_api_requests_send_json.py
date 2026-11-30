"""Every page's state-changing API request must say it's JSON (or, for an
upload, carry X-Requested-With): csrf_protect (llm_chat/__init__.py) answers
415 otherwise, and these pages didn't say so, so the button silently did
nothing (deleting a saved prompt as admin, turning a model on or off, ...)."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def fetch_calls(text):
    """The argument text of each fetch(...) call."""
    for match in re.finditer(r"fetch\(", text):
        depth, i = 1, match.end()
        while i < len(text) and depth:
            depth += {"(": 1, ")": -1}.get(text[i], 0)
            i += 1
        yield text[:match.start()].count("\n") + 1, text[match.end():i - 1]


def test_state_changing_api_requests_send_json():
    offenders = []
    for path in list((ROOT / "templates").rglob("*.html")) + list((ROOT / "static").rglob("*.js")):
        for line, call in fetch_calls(path.read_text()):
            if ("/api/" in call and re.search(r"method:\s*['\"](POST|PUT|PATCH|DELETE)['\"]", call)
                    and "Content-Type" not in call and "X-Requested-With" not in call):
                offenders.append(f"{path.relative_to(ROOT)}:{line}")
    assert offenders == []


def test_a_request_without_json_is_refused(app, make_user, login_as):
    """What the check guards against: the server refuses these with 415."""
    admin = make_user("adm", role="admin")
    from llm_chat.extensions import db
    from llm_chat.models import Model
    model = Model(name="m", provider="local", model_identifier="m")
    db.session.add(model)
    db.session.commit()
    client = login_as(admin)
    assert client.post(f"/api/admin/models/{model.id}/toggle").status_code == 415
    assert client.post(f"/api/admin/models/{model.id}/toggle", json={}).status_code == 200
