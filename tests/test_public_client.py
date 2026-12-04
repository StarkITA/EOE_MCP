"""Public tools must work without config.yaml (no EVE SSO app configured)."""
from __future__ import annotations

import json

import pytest

import mcp_server
from eve_esi.client import ESIClient


class FakeResp:
    status_code = 200
    headers: dict = {}

    def json(self):
        return {"name": "Jita", "security_status": 0.95}


@pytest.fixture
def no_config(monkeypatch):
    def missing():
        raise ValueError("No config.yaml found and EVE_CLIENT_ID environment variable not set.")
    monkeypatch.setattr(mcp_server, "_get_config", missing)
    monkeypatch.setattr(mcp_server, "_clients", {})
    monkeypatch.setattr(mcp_server, "_http_mode", True)


def test_public_client_without_config(no_config, monkeypatch):
    client = mcp_server._get_public_client()
    assert isinstance(client, ESIClient) and client.auth is None
    monkeypatch.setattr(client._session, "request", lambda *a, **k: FakeResp())
    assert client.get("/universe/systems/30000142/", authenticated=False)["name"] == "Jita"
    with pytest.raises(RuntimeError, match="No EVE SSO config"):
        client.get("/characters/1/wallet/")


def test_public_tool_without_config(no_config, monkeypatch):
    monkeypatch.setattr(ESIClient, "_request", lambda self, *a, **k: FakeResp())
    out = json.loads(mcp_server.lookup_solar_system(30000142))
    assert out["name"] == "Jita"


def test_login_tool_reports_missing_config(no_config):
    assert "not configured" in json.loads(mcp_server.start_character_login())["error"]
