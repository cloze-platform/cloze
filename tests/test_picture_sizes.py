"""A picture's size in guides, study pages and the Home message: the quoted
part after its link (services/researcher_markdown.py picture_size, and
pictureSize in static/js/shared.js)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from llm_chat.extensions import db as _db
from llm_chat.models import MediaAsset
from llm_chat.services.researcher_markdown import PICTURE_SIZE_ERROR, picture_size

SIZES = [
    ("small", {"full": False, "width": 160, "height": None}),
    ("Medium", {"full": False, "width": 320, "height": None}),
    (" LARGE ", {"full": False, "width": 480, "height": None}),
    ("full", {"full": True, "width": None, "height": None}),
    ("300", {"full": False, "width": 300, "height": None}),
    ("300px", {"full": False, "width": 300, "height": None}),
    ("x200", {"full": False, "width": None, "height": 200}),
    ("300x200", {"full": False, "width": 300, "height": 200}),
    ("300 X 200", {"full": False, "width": 300, "height": 200}),
    ("300 × 200", {"full": False, "width": 300, "height": 200}),
    ("300px x 200px", {"full": False, "width": 300, "height": 200}),
    ("16x2000", {"full": False, "width": 16, "height": 2000}),
]
NOT_SIZES = [
    "", "Sky, our robot", "small robot", "px", "constructor", "toString",
    "15", "2001", "0", "300x", "x", "300x200x100", "-300", "3e2", "٣٠٠", "300\n200",
]


@pytest.mark.parametrize("title, size", SIZES)
def test_sizes(title, size):
    assert picture_size(title) == size


@pytest.mark.parametrize("title", NOT_SIZES)
def test_anything_else_is_not_a_size(title):
    assert picture_size(title) is None


def test_the_browser_reads_sizes_the_same_way():
    """pictureSize in static/js/shared.js, run in Node, against the same
    titles: the page sizes a picture only as the server checked it."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't installed")
    shared = Path(__file__).resolve().parent.parent / "static" / "js" / "shared.js"
    titles = [t for t, _ in SIZES] + NOT_SIZES
    script = (
        "const vm = require('vm'), fs = require('fs');"
        "const ctx = {URL, console, window: {}, location: {pathname: '/', hash: ''},"
        " document: {getElementById: () => null, querySelectorAll: () => []}};"
        "vm.createContext(ctx);"
        f"vm.runInContext(fs.readFileSync({json.dumps(str(shared))}, 'utf8'), ctx);"
        f"process.stdout.write(JSON.stringify({json.dumps(titles)}.map((t) => ctx.pictureSize(t))));"
    )
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout
    assert json.loads(out) == [picture_size(t) for t in titles]


# ── Saving ──

@pytest.fixture
def researcher(make_user, login_as):
    user = make_user("prov", role="provider")
    asset = MediaAsset(owner_id=user.id, kind=MediaAsset.KIND_IMAGE, status=MediaAsset.STATUS_READY, label="Sky")
    _db.session.add(asset)
    _db.session.commit()
    client = login_as(user)
    client.picture = f"/media/{asset.public_id}"
    return client


SAVES = {
    "guide": lambda c, body: c.post("/api/provider/guides", json={"title": "Thoughts", "body_md": body}),
    "study page": lambda c, body: c.post("/api/provider/study-pages", json={"title": "About", "body_md": body}),
    "home message": lambda c, body: c.put("/api/provider/my-flags", json={"study_message": body}),
}


@pytest.mark.parametrize("where", SAVES)
def test_sizes_and_tooltips_save(researcher, where):
    save = SAVES[where]
    for title in ("small", "full", "300", "x200", "300x200", "Sky, our robot"):
        body = f'Hello.\n\n![Sky]({researcher.picture} "{title}")\n'
        assert save(researcher, body).status_code in (200, 201), (title, body)
    assert save(researcher, f"![Sky]({researcher.picture} (large))").status_code in (200, 201)


@pytest.mark.parametrize("where", SAVES)
@pytest.mark.parametrize("bad", ["300x", "5000", "0", "x10", "300 x 2001px"])
def test_a_mistyped_size_is_refused_with_its_line(researcher, where, bad):
    resp = SAVES[where](researcher, f"Hello.\n\nMore.\n![Sky]({researcher.picture} '{bad}')\n")
    assert resp.status_code == 400
    assert resp.get_json()["error"] == f"Line 4: {PICTURE_SIZE_ERROR}"
