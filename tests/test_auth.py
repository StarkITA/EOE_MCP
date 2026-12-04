from __future__ import annotations

from urllib.parse import parse_qs, urlparse

import pytest

from eve_esi.auth import EVEAuth, TokenData, TokenStore
from eve_esi.config import AppConfig, SSOConfig, TokenStorageConfig


def _auth(tmp_path) -> EVEAuth:
    return EVEAuth(AppConfig(
        eve_sso=SSOConfig(client_id="abc", callback_url="https://eve.example.com/callback"),
        token_storage=TokenStorageConfig(path=str(tmp_path / "tokens.json")),
    ))


def test_authorization_url_uses_pkce(tmp_path):
    url, verifier = _auth(tmp_path).authorization_url("st")
    q = parse_qs(urlparse(url).query)
    assert q["state"] == ["st"] and q["redirect_uri"] == ["https://eve.example.com/callback"]
    assert q["code_challenge_method"] == ["S256"] and verifier


def test_login_manual_checks_state(tmp_path, monkeypatch):
    auth = _auth(tmp_path)
    seen = {}
    monkeypatch.setattr(auth, "complete_login", lambda code, v: seen.setdefault("code", code))

    def paste(url):
        state = parse_qs(urlparse(url).query)["state"][0]
        return f"https://eve.example.com/callback?code=XYZ&state={state}"
    assert auth.login_manual(paste) == "XYZ"

    with pytest.raises(RuntimeError, match="State mismatch"):
        auth.login_manual(lambda url: "https://eve.example.com/callback?code=XYZ&state=forged")
    with pytest.raises(RuntimeError, match="access_denied"):
        auth.login_manual(lambda url: "https://eve.example.com/callback?error=access_denied")


def _token(cid: int) -> TokenData:
    return TokenData(character_id=cid, character_name=f"c{cid}", access_token="a",
                     refresh_token="r", expires_at=0, scopes=[])


def test_token_stores_sharing_a_file_do_not_drop_characters(tmp_path):
    path = str(tmp_path / "tokens.json")
    a, b = TokenStore(path), TokenStore(path)
    a.save_token(_token(1))
    b.save_token(_token(2))   # b was loaded before character 1 existed
    assert set(TokenStore(path).get_all()) == {1, 2}
