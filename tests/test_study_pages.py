"""Study pages, first pass: the Home message (ProviderFeatureFlags.study_message)
and a few pages of the researcher's own (StudyPage), written in Markdown with
pictures from their media library and unlisted YouTube videos.

Saving checks images like a guide's and keeps only YouTube links Cloze can
read a video id from (services/researcher_markdown.py). The participant's
page renders the text in the browser (renderStudyMarkdown in
static/js/shared.js), so the server only ever puts it on the page escaped.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from llm_chat.extensions import db as _db
from llm_chat.models import AdminSettings, AuditLog, MediaAsset, ProviderFeatureFlags, ProviderPatient, StudyPage
from llm_chat.services import test_participants
from llm_chat.services.researcher_markdown import video_links, youtube_id

VIDEO = "dQw4w9WgXcQ"


@pytest.fixture
def people(app, make_user):
    provider = make_user("prov", role="provider")
    other = make_user("prov2", role="provider")
    patient = make_user("pt")
    theirs = make_user("pt2")
    _db.session.add_all([ProviderPatient(provider_id=provider.id, patient_id=patient.id),
                         ProviderPatient(provider_id=other.id, patient_id=theirs.id)])
    _db.session.commit()
    return {"provider": provider, "other": other, "patient": patient, "theirs": theirs}


def image(owner, kind=MediaAsset.KIND_IMAGE):
    asset = MediaAsset(owner_id=owner.id, kind=kind, status=MediaAsset.STATUS_READY, label="Picture")
    _db.session.add(asset)
    _db.session.commit()
    return asset


def make_page(owner, title="About this study", body="We're studying **how people practice**.", hidden=False,
              position=0):
    page = StudyPage(owner_id=owner.id, title=title, body_md=body, hidden=hidden, position=position)
    _db.session.add(page)
    _db.session.commit()
    return page


def logged(action):
    return [json.loads(e.details) for e in AuditLog.query.filter_by(action=action).order_by(AuditLog.id)]


# ── The researcher's API ───────────────────────────────────────

def test_adding_editing_ordering_and_deleting_pages(people, login_as):
    c = login_as(people["provider"])
    first = c.post("/api/provider/study-pages", json={"title": " About this study ", "body_md": "# Hello"})
    assert first.status_code == 201
    about = first.get_json()
    # A new page starts hidden, so it can be read with a test participant first.
    assert (about["title"], about["body_md"], about["hidden"], about["position"]) == ("About this study", "# Hello", True, 0)
    resources = c.post("/api/provider/study-pages", json={"title": "Resources", "hidden": False}).get_json()
    assert (resources["position"], resources["hidden"], resources["body_md"]) == (1, False, "")

    edited = c.put(f"/api/provider/study-pages/{about['id']}", json={"title": "About the study", "hidden": False}).get_json()
    assert (edited["title"], edited["hidden"], edited["body_md"]) == ("About the study", False, "# Hello")

    ordered = c.put("/api/provider/study-pages/order", json={"page_ids": [resources["id"], about["id"]]}).get_json()
    assert [p["title"] for p in ordered["pages"]] == ["Resources", "About the study"]
    assert [p["title"] for p in c.get("/api/provider/study-pages").get_json()["pages"]] == ["Resources", "About the study"]

    assert c.delete(f"/api/provider/study-pages/{resources['id']}", json={}).status_code == 200
    assert [p["title"] for p in c.get("/api/provider/study-pages").get_json()["pages"]] == ["About the study"]
    assert _db.session.get(StudyPage, resources["id"]).deleted_at is not None   # the text is kept


@pytest.mark.parametrize("body, why", [
    ({"title": ""}, "no title"),
    ({"title": "   "}, "a blank title"),
    ({"title": "x" * 81}, "title too long"),
    ({"title": "Fine", "body_md": "y" * 20_001}, "page too long"),
    ({"title": "Fine", "body_md": ["not text"]}, "not text"),
    ({"title": "Fine", "hidden": "yes"}, "hidden not true or false"),
])
def test_page_input_is_checked(people, login_as, body, why):
    assert login_as(people["provider"]).post("/api/provider/study-pages", json=body).status_code == 400, why


def test_a_study_has_a_few_pages_at_most(people, login_as):
    c = login_as(people["provider"])
    for n in range(StudyPage.PAGE_LIMIT):
        assert c.post("/api/provider/study-pages", json={"title": f"Page {n}"}).status_code == 201
    resp = c.post("/api/provider/study-pages", json={"title": "One more"})
    assert resp.status_code == 400 and "up to 12 pages" in resp.get_json()["error"]


@pytest.mark.parametrize("ids, why", [
    ("MINE_REVERSED_TWICE", "a page twice"),
    ("MINE_AND_THEIRS", "another researcher's page"),
    ("ONE_OF_MINE", "a page left out"),
    ("NOT_A_LIST", "not a list"),
])
def test_the_order_must_list_each_of_your_pages_once(people, login_as, ids, why):
    a, b = make_page(people["provider"], "A"), make_page(people["provider"], "B", position=1)
    theirs = make_page(people["other"], "Theirs")
    ids = {"MINE_REVERSED_TWICE": [b.id, b.id], "MINE_AND_THEIRS": [b.id, a.id, theirs.id],
           "ONE_OF_MINE": [a.id], "NOT_A_LIST": "a,b"}[ids]
    assert login_as(people["provider"]).put("/api/provider/study-pages/order", json={"page_ids": ids}).status_code == 400, why


def test_another_researchers_pages_dont_exist_for_you(people, login_as):
    theirs = make_page(people["other"])
    c = login_as(people["provider"])
    assert c.get("/api/provider/study-pages").get_json()["pages"] == []
    assert c.put(f"/api/provider/study-pages/{theirs.id}", json={"title": "Mine now"}).status_code == 404
    assert c.delete(f"/api/provider/study-pages/{theirs.id}", json={}).status_code == 404
    assert _db.session.get(StudyPage, theirs.id).title == "About this study"


def test_participants_cant_use_the_api(people, login_as):
    c = login_as(people["patient"])
    assert c.get("/api/provider/study-pages").status_code == 403
    assert c.post("/api/provider/study-pages", json={"title": "Mine"}).status_code == 403


# ── Images: only from the researcher's own library ─────────────

def _save_page(client, body):
    return client.post("/api/provider/study-pages", json={"title": "A", "body_md": body})


def _save_message(client, body):
    return client.put("/api/provider/my-flags", json={"study_message": body})


@pytest.mark.parametrize("save", [_save_page, _save_message], ids=["page", "home message"])
def test_images_must_come_from_your_own_library(people, login_as, save):
    mine, theirs = image(people["provider"]), image(people["other"])
    video = image(people["provider"], kind=MediaAsset.KIND_VIDEO)
    c = login_as(people["provider"])
    assert save(c, f"![Our team](/media/{mine.public_id})\n\n<img src=\"/media/{mine.public_id}?r=thumb\">").status_code in (200, 201)
    for body in (f"![x](/media/{theirs.public_id})",                       # another researcher's
                 f"![x](/media/{video.public_id})",                        # not an image
                 "![x](https://example.com/tracker.png)",                  # another site
                 '<img src="https://example.com/x.png">',                  # the same, as HTML
                 f'<img srcset="https://example.com/x.png 2x" src="/media/{mine.public_id}">',   # srcset
                 f"![x][t]\n\n[t]: /media/{mine.public_id}",               # by reference
                 "![x](data:image/png;base64,AAAA)"):                      # inline data
        assert save(c, body).status_code == 400, body


def test_an_image_already_on_a_page_can_stay_after_leaving_the_library(people, login_as):
    picture = image(people["provider"])
    c = login_as(people["provider"])
    page_id = _save_page(c, f"![p](/media/{picture.public_id})").get_json()["id"]
    assert _save_message(c, f"![p](/media/{picture.public_id})").status_code == 200
    picture.deleted_at = 1.0
    _db.session.commit()
    body = f"New intro.\n\n![p](/media/{picture.public_id})"
    assert c.put(f"/api/provider/study-pages/{page_id}", json={"body_md": body}).status_code == 200
    assert _save_message(c, body).status_code == 200
    # A new page can't start using it.
    assert _save_page(c, body).status_code == 400


def test_the_guide_keeps_its_own_words(people, login_as):
    """The check moved into services/researcher_markdown.py; a guide's
    messages still name a guide."""
    resp = login_as(people["provider"]).post("/api/provider/guides", json={"title": "G", "body_md": "![x](https://example.com/x.png)"})
    assert resp.get_json()["error"] == "Images in a guide must come from your media library."


# ── YouTube: only the video's id ───────────────────────────────

ACCEPTED = [
    (f"https://www.youtube.com/watch?v={VIDEO}", VIDEO),
    (f"https://youtube.com/watch?v={VIDEO}&t=30s", VIDEO),
    (f"http://m.youtube.com/watch?feature=share&v={VIDEO}", VIDEO),
    (f"https://youtu.be/{VIDEO}", VIDEO),
    (f"https://youtu.be/{VIDEO}?si=AbCdEf123", VIDEO),
    (f"https://www.youtube.com/embed/{VIDEO}", VIDEO),
    (f"https://www.youtube.com/embed/{VIDEO}?start=10", VIDEO),
    ("https://www.youtube.com/shorts/aqz-KE-bpKQ", "aqz-KE-bpKQ"),
    (f"HTTPS://WWW.YOUTUBE.COM/watch?v={VIDEO}", VIDEO),
]
REFUSED = [
    "https://www.youtube.com/watch?v=short",                       # not 11 characters
    f"https://www.youtube.com/watch?v={VIDEO}x",                   # 12
    f"https://www.youtube.com/watch?v={VIDEO[:10]}%22",            # a quote, encoded
    f"https://www.youtube.com/watch?v={VIDEO}&v=aqz-KE-bpKQ",      # two videos
    "https://www.youtube.com/watch?list=PL1234567890",             # a playlist
    "https://www.youtube.com/@cloze",                              # a channel
    f"https://www.youtube.com/v/{VIDEO}",                          # an old form
    f"https://www.youtube-nocookie.com/embed/{VIDEO}",             # not a form researchers write
    f"https://youtube.com.example.com/watch?v={VIDEO}",            # another site
    f"https://example.com/watch?v={VIDEO}",
    f"https://youtu.be/{VIDEO}/extra",
    f"https://user@youtu.be/{VIDEO}",
    f"https://youtu.be:8443/{VIDEO}",
    f"javascript://youtu.be/{VIDEO}",
    f"ftp://youtu.be/{VIDEO}",
    f"//youtu.be/{VIDEO}",
    "",
]


@pytest.mark.parametrize("url, video", ACCEPTED)
def test_known_youtube_forms_give_the_video_id(url, video):
    assert youtube_id(url) == video


@pytest.mark.parametrize("url", REFUSED)
def test_anything_else_gives_no_video(url):
    assert youtube_id(url) is None


def test_the_browser_reads_youtube_links_the_same_way():
    """static/js/shared.js youtubeVideoId, run in Node, against the same
    cases: the player is built only from an id both sides agree on."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't installed")
    shared = Path(__file__).resolve().parent.parent / "static" / "js" / "shared.js"
    cases = [url for url, _ in ACCEPTED] + REFUSED
    script = (
        "const vm = require('vm'), fs = require('fs');"
        "const ctx = {URL, console, window: {}, location: {pathname: '/', hash: ''},"
        " document: {getElementById: () => null, querySelectorAll: () => []}};"
        "vm.createContext(ctx);"
        f"vm.runInContext(fs.readFileSync({json.dumps(str(shared))}, 'utf8'), ctx);"
        f"process.stdout.write(JSON.stringify({json.dumps(cases)}.map((u) => ctx.youtubeVideoId(u))));"
    )
    out = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=30, check=True).stdout
    assert json.loads(out) == [youtube_id(url) for url in cases]


def test_a_youtube_link_on_its_own_line_is_found():
    body = "\n".join([
        "# Videos",
        f"https://youtu.be/{VIDEO}",                                    # bare
        f"<https://youtu.be/{VIDEO}>",                                  # autolink
        f'[How to use Cloze](https://youtu.be/{VIDEO} "Optional")',     # with a title
        f"www.youtube.com/watch?v={VIDEO}",                             # without https://
        f"Watch [this](https://youtu.be/{VIDEO}) first.",               # in a sentence: a link
        "```",
        "https://youtu.be/not-checked",                                 # code
        "```",
        "    https://youtu.be/indented",                               # indented code
        "https://example.com/video",                                    # not YouTube
    ])
    assert [line for line, _ in video_links(body)] == [2, 3, 4, 5]


@pytest.mark.parametrize("save", [_save_page, _save_message], ids=["page", "home message"])
def test_a_video_link_must_be_one_cloze_can_play(people, login_as, save):
    c = login_as(people["provider"])
    good = f"Watch this first.\n\n[How to use Cloze](https://youtu.be/{VIDEO}?si=tracking)\n\nhttps://www.youtube.com/shorts/aqz-KE-bpKQ"
    assert save(c, good).status_code in (200, 201)
    # A channel or playlist in a sentence is just a link.
    assert save(c, "Find more on [our channel](https://www.youtube.com/@cloze).").status_code in (200, 201)
    resp = save(c, "Intro.\n\nhttps://www.youtube.com/watch?v=short")
    assert resp.status_code == 400
    assert resp.get_json()["error"].startswith("Line 3: Cloze can't play this YouTube link.")


# ── The Home message ───────────────────────────────────────────

def test_the_home_message_is_saved_with_the_studys_settings(people, login_as):
    c = login_as(people["provider"])
    assert c.get("/api/provider/my-flags").get_json()["study_message"] is None
    assert _save_message(c, "Start with **Week 1**.").status_code == 200
    assert c.get("/api/provider/my-flags").get_json()["study_message"] == "Start with **Week 1**."
    assert _save_message(c, "   \n").status_code == 200            # empty: no message
    assert c.get("/api/provider/my-flags").get_json()["study_message"] is None
    assert _save_message(c, "y" * 5_001).status_code == 400
    assert _save_message(c, ["not text"]).status_code == 400


# ── The record: before and after ───────────────────────────────

def test_page_changes_are_logged_before_and_after(people, login_as):
    c = login_as(people["provider"])
    about = c.post("/api/provider/study-pages", json={"title": "About", "body_md": "Old text."}).get_json()
    other = c.post("/api/provider/study-pages", json={"title": "Resources"}).get_json()
    c.put(f"/api/provider/study-pages/{about['id']}", json={"body_md": f"New text.\n\nhttps://youtu.be/{VIDEO}"})
    c.put(f"/api/provider/study-pages/{about['id']}", json={"body_md": f"New text.\n\nhttps://youtu.be/{VIDEO}"})   # no change
    c.put(f"/api/provider/study-pages/{about['id']}", json={"title": "About the study", "hidden": False})
    c.put("/api/provider/study-pages/order", json={"page_ids": [other["id"], about["id"]]})
    c.delete(f"/api/provider/study-pages/{other['id']}", json={})

    assert logged("study_page_created")[0] == {"title": "About", "changes": {
        "title": [None, "About"], "body_md": [None, "Old text."], "hidden": [None, True]}}
    assert [e["changes"] for e in logged("study_page_updated")] == [
        {"body_md": ["Old text.", f"New text.\n\nhttps://youtu.be/{VIDEO}"]},
        {"title": ["About", "About the study"], "hidden": [True, False]}]
    assert logged("study_pages_reordered") == [{"changes": {"order": [[about["id"], other["id"]],
                                                                      [other["id"], about["id"]]]}}]
    assert logged("study_page_deleted") == [{"title": "Resources", "changes": {"deleted": [False, True]}}]


def test_the_home_message_is_logged_before_and_after(people, login_as):
    c = login_as(people["provider"])
    _save_message(c, "Welcome to the pilot.")
    _save_message(c, "Welcome to the study.")
    assert [e.get("changes") for e in logged("update_provider_content")] == [
        {"study_message": [None, "Welcome to the pilot."]},
        {"study_message": ["Welcome to the pilot.", "Welcome to the study."]}]


# ── Who it reaches ─────────────────────────────────────────────

def test_the_message_and_pages_reach_participants_the_next_time_a_page_loads(study, login_as):
    report = login_as(study["provider"]).get("/api/provider/study/reach?fields=study_message,study_pages").get_json()
    people = report["participants"]
    assert people >= 1
    assert report["changes"] == [{
        "fields": ["study_message", "study_pages"], "rule": "page_load",
        "reaches": f"Everyone who has it ({people} participant{'s' if people != 1 else ''}), the next time a page loads.",
        "detail": None}]


# ── What participants see ──────────────────────────────────────

@pytest.fixture
def v2_people(people, v2):
    return people


def _html(client, path="/dashboard", status=200):
    resp = client.get(path)
    assert resp.status_code == status, path
    return resp.get_data(as_text=True)


def _main(html):
    return html[html.index("<main"):html.index("</main>")]


def _rail(html):
    return html[html.index('<nav aria-label="Study"'):html.index("</nav>")]


def test_home_shows_the_message_under_welcome_and_links_the_pages(v2_people, login_as, db):
    p = v2_people
    db.session.add(ProviderFeatureFlags(provider_id=p["provider"].id, study_message="Start with **Week 1**."))
    about = make_page(p["provider"], "About this study", position=0)
    resources = make_page(p["provider"], "Resources", position=1)
    hidden = make_page(p["provider"], "Draft page", hidden=True, position=2)
    gone = make_page(p["provider"], "Old page", position=3)
    gone.deleted_at = 1.0
    db.session.commit()

    html = _html(login_as(p["patient"]))
    main = _main(html)
    assert main.index("Welcome") < main.index("data-study-md") < main.index('aria-label="Study pages"')
    assert '<div class="p-prose p-study text-base leading-[1.65] text-p-ink-2" data-study-md>Start with **Week 1**.</div>' in main
    for page in (about, resources):
        assert f'href="/pages/{page.id}"' in main and f'href="/pages/{page.id}"' in _rail(html)
    assert main.index("About this study") < main.index("Resources")
    for page in (hidden, gone):
        assert f'/pages/{page.id}"' not in html
    # Rendered in the browser, with the sanitizer.
    assert "marked.min.js" in html and "purify.min.js" in html
    assert "js/shared.js" in html and "participant/study-content.js" in html and "participant/prose.css" in html


def test_without_a_message_home_loads_no_markdown(v2_people, login_as):
    html = _html(login_as(v2_people["patient"]))
    assert "data-study-md" not in html and "study-content.js" not in html and 'aria-label="Study pages"' not in html


def test_an_admin_wide_home_message_never_reaches_a_study(v2_people, login_as, db):
    db.session.add(AdminSettings(setting_name="study_message", setting_value=json.dumps("Shown to everyone.")))
    db.session.add(ProviderFeatureFlags(provider_id=v2_people["provider"].id))     # no message of its own
    db.session.commit()
    html = _html(login_as(v2_people["patient"]))
    assert "Shown to everyone." not in html and "data-study-md" not in html


def test_the_generic_admin_settings_route_cant_set_a_home_message(make_user, login_as):
    admin = make_user("adm", role="admin")
    resp = login_as(admin).post("/api/admin/settings", json={"study_message": "Shown to everyone."})
    assert resp.status_code == 400
    assert AdminSettings.query.filter_by(setting_name="study_message").first() is None


def test_raw_html_is_never_put_on_the_page_unsanitized(v2_people, login_as, db):
    p = v2_people
    nasty = '<script>alert(1)</script><iframe src="https://example.com"></iframe><b onclick="alert(2)">Hi</b>'
    db.session.add(ProviderFeatureFlags(provider_id=p["provider"].id, study_message=nasty))
    page = make_page(p["provider"], 'A <img src=x onerror="alert(3)"> title', body=nasty)
    client = login_as(p["patient"])
    for html in (_html(client), _html(client, f"/pages/{page.id}")):
        assert "<script>alert(1)" not in html and "<iframe" not in html and "<b onclick" not in html
        assert "<img src=x" not in html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;&lt;iframe" in html


def test_a_page_shows_its_text_for_the_browser_to_render(v2_people, login_as):
    page = make_page(v2_people["provider"], body=f"## Why\n\n[How to use Cloze](https://youtu.be/{VIDEO})")
    html = _html(login_as(v2_people["patient"]), f"/pages/{page.id}")
    assert '<h1 id="page-heading"' in html and "About this study" in html
    assert f"data-study-md>## Why\n\n[How to use Cloze](https://youtu.be/{VIDEO})</div>" in html
    assert "participant/study-content.js" in html and "marked.min.js" in html
    # Nothing on the page loads anything from YouTube or Google; the browser builds the player on play.
    assert "<iframe" not in html and "youtube-nocookie" not in html and "ytimg" not in html
    # The menu marks it.
    current = re.findall(r'aria-current="page"[^>]*>.*?</a>', _rail(html), re.S)
    assert len(current) == 1 and "About this study" in current[0]


def test_who_sees_which_pages(v2_people, login_as, db):
    p = v2_people
    shown = make_page(p["provider"], "Shown")
    hidden = make_page(p["provider"], "Hidden one", hidden=True)
    gone = make_page(p["provider"], "Deleted")
    gone.deleted_at = 1.0
    theirs = make_page(p["other"], "Another study's page")
    db.session.commit()

    patient = login_as(p["patient"])
    _html(patient, f"/pages/{shown.id}")
    for page in (hidden, gone, theirs):
        _html(patient, f"/pages/{page.id}", status=404)
    _html(patient, "/pages/9999", status=404)

    # Another researcher's participant sees only their own researcher's pages.
    other_patient = login_as(p["theirs"])
    _html(other_patient, f"/pages/{theirs.id}")
    _html(other_patient, f"/pages/{shown.id}", status=404)
    assert "Shown" not in _rail(_html(other_patient)) and "Another study&#39;s page" in _rail(_html(other_patient))

    # Researchers don't use the participant pages.
    _html(login_as(p["provider"]), f"/pages/{shown.id}", status=404)


def test_a_test_participant_sees_hidden_pages_marked_hidden(v2_people, login_as, db):
    p = v2_people
    hidden = make_page(p["provider"], "Draft page", hidden=True)
    tester = test_participants.create(p["provider"], "a-test-password-123")
    db.session.commit()
    client = login_as(tester)
    page = _html(client, f"/pages/{hidden.id}")
    assert "Draft page" in page and ">Hidden</span>" in page
    rail = _rail(_html(client))
    assert f'href="/pages/{hidden.id}"' in rail and "Hidden" in rail


def test_pages_dont_exist_on_v1(people, login_as):
    page = make_page(people["provider"])
    assert login_as(people["patient"]).get(f"/pages/{page.id}").status_code == 404


def test_pages_stay_open_while_the_study_is_closed(v2_people, login_as, db, monkeypatch):
    p = v2_people
    db.session.add(ProviderFeatureFlags(provider_id=p["provider"].id, access_hours_enabled=True,
                                        access_hours_start="09:00", access_hours_end="17:00"))
    page = make_page(p["provider"])
    db.session.commit()
    from llm_chat.utils import access_hours
    monkeypatch.setattr(access_hours, "within_access_window", lambda *a, **k: False)

    client = login_as(p["patient"])
    resp = client.get("/dashboard")
    assert resp.status_code == 302 and resp.headers["Location"].endswith("/closed")
    assert f'href="/pages/{page.id}"' in _html(client, "/closed")
    assert "About this study" in _html(client, f"/pages/{page.id}")


def test_the_researchers_media_is_served_to_their_participants_only(v2_people, login_as):
    """The Home message's pictures: the participant's own researcher's images
    are served to them (media/access.py), another researcher's aren't."""
    p = v2_people
    from llm_chat.media import access
    mine, theirs = image(p["provider"]), image(p["other"])
    assert access.can_view(p["patient"], mine) and not access.can_view(p["patient"], theirs)

