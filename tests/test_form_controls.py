"""Shared form controls (static/css/forms.css) and the researcher Settings page.

base.html links the stylesheet and declares the page's theme, so the browser
draws its own controls (dropdown menus, date pickers) in the same scheme.
"""


def test_researcher_pages_follow_the_device_and_admin_pages_are_dark(app, make_user, login_as):
    page = login_as(make_user("prov", role="provider")).get("/provider/settings").get_data(as_text=True)
    assert 'data-cz-theme="auto"' in page and "/static/css/forms.css" in page
    admin = login_as(make_user("adm", role="admin")).get("/dashboard").get_data(as_text=True)
    assert 'data-cz-theme="dark"' in admin and "/static/css/forms.css" in admin


def test_the_stylesheet_is_served(app):
    resp = app.test_client().get("/static/css/forms.css")
    assert resp.status_code == 200 and b".cz-switch" in resp.data
    resp.close()


def test_on_off_settings_are_switches(app, make_user, login_as):
    page = login_as(make_user("prov", role="provider")).get("/provider/settings").get_data(as_text=True)
    assert page.count('role="switch"') == 4
    assert "Use this prompt layer" in page and "Disable this prompt layer" not in page
    admin = login_as(make_user("adm", role="admin")).get("/dashboard").get_data(as_text=True)
    assert admin.count('role="switch"') == 4
