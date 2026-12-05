from __future__ import annotations

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from eve_esi.remote import BearerTokenMiddleware, PendingLogins, RemoteSettings


def test_settings_defaults_to_stdio(monkeypatch):
    for var in ("EVE_MCP_TRANSPORT", "EVE_MCP_HOST", "EVE_MCP_PORT", "EVE_MCP_PATH"):
        monkeypatch.delenv(var, raising=False)
    s = RemoteSettings.from_env_and_args([])
    assert (s.transport, s.host, s.port, s.path) == ("stdio", "127.0.0.1", 8000, "/mcp")


def test_settings_env_and_flags(monkeypatch):
    monkeypatch.setenv("EVE_MCP_TRANSPORT", "http")
    monkeypatch.setenv("EVE_MCP_HOST", "0.0.0.0")
    monkeypatch.setenv("EVE_MCP_ALLOWED_HOSTS", "eve.example.com, eve.example.com:443")
    s = RemoteSettings.from_env_and_args(["--port", "9000"])
    assert s.transport == "streamable-http" and s.port == 9000 and s.host == "0.0.0.0"
    assert s.allowed_hosts == ["eve.example.com", "eve.example.com:443"]
    assert RemoteSettings.from_env_and_args(["--transport", "sse"]).path == "/sse"
    with pytest.raises(ValueError):
        RemoteSettings.from_env_and_args(["--transport", "carrier-pigeon"])


def test_refuses_public_bind_without_auth():
    with pytest.raises(ValueError):
        RemoteSettings(transport="streamable-http", host="0.0.0.0").check_auth_config()
    RemoteSettings(transport="streamable-http", host="0.0.0.0", auth_token="x").check_auth_config()
    RemoteSettings(transport="streamable-http", host="0.0.0.0", allow_no_auth=True).check_auth_config()
    RemoteSettings(transport="streamable-http", host="127.0.0.1").check_auth_config()
    RemoteSettings(transport="stdio", host="0.0.0.0").check_auth_config()


def _app() -> TestClient:
    async def ok(request):
        return PlainTextResponse("ok")
    inner = Starlette(routes=[Route("/mcp", ok, methods=["GET", "POST"]), Route("/callback", ok)])
    return TestClient(BearerTokenMiddleware(inner, "s3cret", {"/callback"}))


def test_bearer_middleware():
    client = _app()
    assert client.post("/mcp").status_code == 401
    assert client.post("/mcp", headers={"Authorization": "Bearer nope"}).status_code == 401
    r = client.post("/mcp", headers={"Authorization": "Bearer s3cret"})
    assert r.status_code == 200 and r.text == "ok"
    assert client.post("/mcp", headers={"Authorization": "bearer s3cret"}).status_code == 200
    assert client.get("/callback").status_code == 200
    assert client.post("/mcp").headers["www-authenticate"].startswith("Bearer")


class FakeAuth:
    def authorization_url(self, state):
        return f"https://login.example/authorize?state={state}", "verifier"


def test_pending_logins_single_use_and_expiry(monkeypatch):
    p = PendingLogins(ttl=600)
    url = p.start(FakeAuth())
    state = url.split("state=")[1]
    assert p.pop(state) == (True, "verifier")
    assert p.pop(state) == (False, None)
    assert p.pop(None) == (False, None)

    import eve_esi.remote as remote
    url = p.start(FakeAuth())
    now = remote.time.time()
    monkeypatch.setattr(remote.time, "time", lambda: now + 601)
    assert p.pop(url.split("state=")[1]) == (False, None)


def test_sso_callback_route(tmp_path, monkeypatch):
    import mcp_server
    from eve_esi.auth import EVEAuth

    before = list(mcp_server.mcp._custom_starlette_routes)
    try:
        mcp_server._register_http_routes("/cb")
        routes = mcp_server.mcp._custom_starlette_routes[len(before):]
        client = TestClient(Starlette(routes=routes))

        monkeypatch.setattr(mcp_server, "_get_config", lambda: None)
        monkeypatch.setattr(EVEAuth, "__init__", lambda self, config: None)

        class Tok:
            character_id, character_name = 42, "Lorenzo <Alt>"
        monkeypatch.setattr(EVEAuth, "complete_login", lambda self, code, v: Tok())

        class PublicClient:
            def get(self, path, authenticated=True, params=None):
                return {"corporation_id": 98000001}

            def post(self, path, json_data=None, authenticated=True):
                return [{"id": 98000001, "name": "Sample Corp"}]
        monkeypatch.setattr(mcp_server, "_get_public_client", lambda: PublicClient())

        state = mcp_server._pending_logins.start(FakeAuth()).split("state=")[1]
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/cb?code=c&state=wrong").status_code == 400
        r = client.get(f"/cb?code=c&state={state}")
        assert r.status_code == 200 and "Lorenzo &lt;Alt&gt;" in r.text
        assert "/characters/42/portrait" in r.text and "Sample Corp" in r.text
        assert client.get(f"/cb?code=c&state={state}").status_code == 400  # single use
        assert client.get("/cb?error=access_denied").status_code == 400
    finally:
        mcp_server.mcp._custom_starlette_routes[:] = before


def _login_client(monkeypatch, key):
    import mcp_server
    from eve_esi.config import AppConfig, SSOConfig

    before = list(mcp_server.mcp._custom_starlette_routes)
    mcp_server._register_http_routes("/callback", key)
    routes = mcp_server.mcp._custom_starlette_routes[len(before):]
    mcp_server.mcp._custom_starlette_routes[:] = before
    cfg = AppConfig(eve_sso=SSOConfig(client_id="abc", callback_url="https://eve.example.com/callback"))
    monkeypatch.setattr(mcp_server, "_get_config", lambda: cfg)
    return TestClient(Starlette(routes=routes), follow_redirects=False)


def test_login_page_requires_key(monkeypatch):
    client = _login_client(monkeypatch, "s3cret")
    page = client.get("/login")
    assert page.status_code == 200 and 'name="key"' in page.text
    bad = client.post("/login", data={"key": "nope"})
    assert bad.status_code == 401 and "Wrong access key" in bad.text
    ok = client.post("/login", data={"key": "s3cret"})
    assert ok.status_code == 303
    assert ok.headers["location"].startswith("https://login.eveonline.com/v2/oauth/authorize")
    assert "redirect_uri=https%3A%2F%2Feve.example.com%2Fcallback" in ok.headers["location"]


def test_login_key_remembered_for_more_characters(monkeypatch):
    client = _login_client(monkeypatch, "s3cret")
    ok = client.post("/login", data={"key": "s3cret"})
    assert ok.status_code == 303 and "eve_mcp_login" in ok.cookies
    page = client.get("/login")
    assert 'name="key"' not in page.text and "Log in with EVE Online" in page.text
    again = client.post("/login", data={})
    assert again.status_code == 303
    assert again.headers["location"].startswith("https://login.eveonline.com/")
    client.cookies.set("eve_mcp_login", "9999999999.forged", path="/login")
    assert client.post("/login", data={}).status_code == 401


def test_callback_error_offers_retry(monkeypatch):
    client = _login_client(monkeypatch, "s3cret")
    page = client.get("/callback?code=abc&state=unknown")
    assert page.status_code == 400 and 'href="/login"' in page.text and "Try again" in page.text


def test_login_page_without_key_redirects(monkeypatch):
    client = _login_client(monkeypatch, None)
    assert client.get("/login").status_code == 303


def test_login_key_separate_from_mcp_token(monkeypatch):
    monkeypatch.delenv("EVE_MCP_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("EVE_MCP_LOGIN_KEY", "browser-key")
    monkeypatch.setenv("EVE_MCP_ALLOW_NO_AUTH", "1")
    s = RemoteSettings.from_env_and_args(["--transport", "http", "--host", "0.0.0.0"])
    s.check_auth_config()
    assert s.auth_token is None and s.effective_login_key == "browser-key"

    monkeypatch.delenv("EVE_MCP_LOGIN_KEY")
    monkeypatch.setenv("EVE_MCP_AUTH_TOKEN", "mcp-token")
    assert RemoteSettings.from_env_and_args([]).effective_login_key == "mcp-token"


def test_callback_forwards_dashboard_logins(monkeypatch):
    client = _login_client(monkeypatch, None)
    monkeypatch.setenv("EVE_DASHBOARD_PUBLIC_URL", "https://dash.example/")
    r = client.get("/callback?code=abc&state=dash-xyz")
    assert r.status_code == 303
    assert r.headers["location"] == "https://dash.example/auth/callback?code=abc&state=dash-xyz"
    # Other states are still handled by the MCP itself.
    assert client.get("/callback?code=abc&state=other").status_code == 400
    monkeypatch.delenv("EVE_DASHBOARD_PUBLIC_URL")
    assert client.get("/callback?code=abc&state=dash-xyz").status_code == 400


def test_normalize_public_url():
    from eve_esi.remote import normalize_public_url
    assert normalize_public_url("eve-dash.example.com/") == "https://eve-dash.example.com"
    assert normalize_public_url("https://x.example/") == "https://x.example"
    assert normalize_public_url("http://localhost:8001") == "http://localhost:8001"
    assert normalize_public_url("  ") is None


def test_callback_forward_without_scheme(monkeypatch):
    client = _login_client(monkeypatch, None)
    monkeypatch.setenv("EVE_DASHBOARD_PUBLIC_URL", "dash.example")
    r = client.get("/callback?code=abc&state=dash-xyz")
    assert r.headers["location"] == "https://dash.example/auth/callback?code=abc&state=dash-xyz"


def test_allowed_hosts_accept_port_and_scheme_variants():
    from eve_esi.remote import expand_allowed_hosts
    assert expand_allowed_hosts(["Eve.Example.com", "https://x.example.org/", "y.example.net:8443"]) == [
        "eve.example.com", "eve.example.com:*", "x.example.org", "x.example.org:*", "y.example.net:8443"]


@pytest.mark.parametrize("hosts,host,expected", [
    ([], "0.0.0.0", False),            # behind a proxy: no Host validation
    (["*"], "0.0.0.0", False),
    (["eve.example.com"], "0.0.0.0", True),
])
def test_transport_security_modes(hosts, host, expected):
    from eve_esi.remote import transport_security_for
    sec, _ = transport_security_for(RemoteSettings(transport="streamable-http", host=host,
                                                   allowed_hosts=hosts, auth_token="x"))
    assert sec.enable_dns_rebinding_protection is expected
    if expected:
        assert "eve.example.com:*" in sec.allowed_hosts
        assert "https://claude.ai" in sec.allowed_origins


def test_host_validation_end_to_end():
    """Requests through a proxy with the public Host (with or without port) pass;
    an unknown Host gets mcp's 421."""
    from mcp.server.fastmcp import FastMCP
    from eve_esi.remote import transport_security_for

    sec, _ = transport_security_for(RemoteSettings(transport="streamable-http", host="0.0.0.0",
                                                   allowed_hosts=["eve.example.com"], auth_token="x"))
    server = FastMCP("t", transport_security=sec)
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                       "clientInfo": {"name": "t", "version": "1"}}}
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
    with TestClient(server.streamable_http_app()) as client:
        for host, status in [("eve.example.com", 200), ("eve.example.com:443", 200),
                             ("172.18.0.1:12430", 421)]:
            r = client.post("/mcp", json=body, headers={**headers, "Host": host})
            assert r.status_code == status, (host, r.status_code, r.text)
        r = client.post("/mcp", json=body,
                        headers={**headers, "Host": "eve.example.com", "Origin": "https://claude.ai"})
        assert r.status_code == 200
