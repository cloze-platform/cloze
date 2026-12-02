"""An /api/ request that Cloze turns down gets the reason as JSON, so the
page can say what happened; a page gets its error page or the sign-in page
as before. (QA, 2026-12-02: a settings page left open after signing in as a
participant in another tab said only "Upload failed".)"""
import io


def test_signed_in_as_someone_else_the_upload_says_so(app, make_user, login_as):
    participant = make_user("pt-other-tab")
    resp = login_as(participant).post(
        "/api/provider/media", data={"file": (io.BytesIO(b"x"), "star.png"), "label": "Star"},
        headers={"X-Requested-With": "fetch"}, content_type="multipart/form-data")
    assert resp.status_code == 403 and resp.is_json
    assert "another tab" in resp.get_json()["error"]


def test_signed_out_an_api_call_gets_a_401_and_a_page_goes_to_sign_in(client):
    from flask import g
    g.pop("_login_user", None)
    resp = client.get("/api/provider/media")
    assert resp.status_code == 401 and "signed out" in resp.get_json()["error"]
    page = client.get("/provider/settings")
    assert page.status_code == 302 and "/login" in page.headers["Location"]
    assert "next=" in page.headers["Location"]


def test_other_api_errors_are_json_and_pages_keep_their_error_pages(app, make_user, login_as):
    client = login_as(make_user("prov-errors", role="provider"))
    missing = client.get("/api/provider/chats/999999/reach?fields=title")
    assert missing.status_code == 404 and missing.get_json()["error"]
    wrong_type = client.post("/api/provider/study/enroll", data="patient_ids=1",
                             content_type="application/x-www-form-urlencoded")
    assert wrong_type.status_code == 415 and wrong_type.get_json()["error"]
    page = client.get("/no-such-page")
    assert page.status_code == 404 and not page.is_json
