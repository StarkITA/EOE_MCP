from __future__ import annotations

from eve_esi.login_page import LoginIdentity, fetch_identity, render_error, render_success


def test_success_page_with_alliance():
    page = render_success(LoginIdentity(90000001, "Pilot <b>", 98000001, "Corp & Co", 99000001, "Alliance"))
    assert "https://images.evetech.net/characters/90000001/portrait" in page
    assert "/corporations/98000001/logo" in page and "/alliances/99000001/logo" in page
    assert "Pilot &lt;b&gt;" in page and "Corp &amp; Co" in page
    assert "<script" not in page


def test_success_page_without_alliance():
    page = render_success(LoginIdentity(90000001, "Pilot", 98000001, "Corp"))
    assert "/alliances/" not in page and "None" in page


def test_error_page_escapes():
    page = render_error("<img src=x onerror=alert(1)>")
    assert "&lt;img" in page and "<img src=x" not in page


class FakeClient:
    def get(self, path, authenticated=True, params=None):
        return {"corporation_id": 98000001, "alliance_id": 99000001}

    def post(self, path, json_data=None, authenticated=True):
        return [{"id": 98000001, "name": "Corp"}, {"id": 99000001, "name": "Alliance"}]


class BrokenClient:
    def get(self, *a, **k):
        raise RuntimeError("ESI down")


def test_fetch_identity():
    ident = fetch_identity(FakeClient(), 90000001, "Pilot")
    assert (ident.corporation_name, ident.alliance_name) == ("Corp", "Alliance")
    broken = fetch_identity(BrokenClient(), 90000001, "Pilot")
    assert broken.character_name == "Pilot" and broken.corporation_id is None


def test_success_page_links():
    ident = LoginIdentity(90000001, "Pilot", 98000001, "Corp")
    page = render_success(ident, add_url="/login", dashboard_url="https://dash.example")
    assert 'href="/login"' in page and "Add another character" in page
    assert 'href="https://dash.example"' in page and "Open the dashboard" in page
    assert "Add another character" not in render_success(ident)
