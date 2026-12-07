"""Study pages, first pass: the Home message (ProviderFeatureFlags.study_message)
and a few pages of the researcher's own (StudyPage), written in Markdown with
pictures from their media library and unlisted YouTube videos.

Saving checks images like a guide's and keeps only YouTube links Cloze can
read a video id from (services/researcher_markdown.py). """
import json

import pytest

from llm_chat.extensions import db as _db
from llm_chat.models import AuditLog, MediaAsset, ProviderFeatureFlags, ProviderPatient, StudyPage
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


def make_page(owner, title="About this study", body="We're studying **how people practise**.", hidden=False,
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
