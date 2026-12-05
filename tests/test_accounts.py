from __future__ import annotations

import base64
import json
import os
import sqlite3

from eve_esi.accounts import AccountsDB
from eve_esi.auth import EVEAuth, TokenData, TokenStore
from eve_esi.config import AppConfig, SSOConfig, TokenStorageConfig
from eve_esi.facilities import FacilityProfile, FacilityStore


def _legacy(cid: int, name: str, refresh: str = "r") -> dict:
    return {"character_id": cid, "character_name": name, "access_token": f"a{cid}",
            "refresh_token": f"{refresh}{cid}", "expires_at": 123.0, "scopes": ["s1"]}


def _write_tokens(path, *tokens) -> None:
    path.write_text(json.dumps({str(t["character_id"]): t for t in tokens}))


def test_tokens_json_is_imported_encrypted_with_caitlin_as_main(tmp_path, monkeypatch):
    monkeypatch.delenv("EVE_MIGRATION_MAIN", raising=False)
    path = tmp_path / "tokens.json"
    _write_tokens(path, _legacy(1, "Delar Kev"), _legacy(2, "Caitlin Kev"), _legacy(3, "Useless Kev"))

    store = TokenStore(str(path))
    assert list(store.get_all()) == [1, 2, 3]  # file order kept
    assert store.get(2).refresh_token == "r2" and store.get(2).scopes == ["s1"]

    [account] = store.db.accounts()
    assert account["main_character_id"] == 2 and account["is_admin"] == 1
    assert {c["account_id"] for c in store.db.characters()} == {account["id"]}

    # legacy file retired, with a backup copy
    assert not path.exists() and (tmp_path / "tokens.json.migrated").exists()
    assert len(list(tmp_path.glob("backup-*/tokens.json"))) == 1
    # tokens are not readable in the database file
    raw = (tmp_path / "accounts.db").read_bytes()
    assert b"r2" not in raw and b"a2" not in raw
    assert oct(os.stat(tmp_path / "token_key").st_mode & 0o777) == "0o600"


def test_migration_main_from_env_and_import_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("EVE_MIGRATION_MAIN", "3")
    path = tmp_path / "tokens.json"
    _write_tokens(path, _legacy(1, "Delar Kev"), _legacy(3, "Useless Kev"))
    store = TokenStore(str(path))
    assert store.db.accounts()[0]["main_character_id"] == 3

    # a newer token in the database wins over a tokens.json that reappears
    store.save_token(TokenData(**dict(_legacy(1, "Delar Kev"), refresh_token="fresh")))
    _write_tokens(path, _legacy(1, "Delar Kev", refresh="stale"), _legacy(4, "New Kev"))
    store = TokenStore(str(path))
    assert store.get(1).refresh_token == "fresh" and 4 in store.get_all()
    assert len(store.db.accounts()) == 1


def test_changed_token_key_skips_unreadable_tokens(tmp_path, monkeypatch):
    monkeypatch.setenv("EVE_TOKEN_KEY", "first key")
    store = TokenStore(str(tmp_path / "tokens.json"))
    store.save_token(TokenData(**_legacy(1, "A")))
    monkeypatch.setenv("EVE_TOKEN_KEY", "another key")
    assert TokenStore(str(tmp_path / "tokens.json")).get_all() == {}
    monkeypatch.setenv("EVE_TOKEN_KEY", "first key")
    assert list(TokenStore(str(tmp_path / "tokens.json")).get_all()) == [1]


def test_removing_the_main_hands_it_to_another_character(tmp_path):
    store = TokenStore(str(tmp_path / "tokens.json"))
    for cid in (10, 11):
        store.save_token(TokenData(**_legacy(cid, f"c{cid}")))
    assert store.db.accounts()[0]["main_character_id"] == 10
    store.remove(10)
    assert store.db.accounts()[0]["main_character_id"] == 11
    assert list(store.get_all()) == [11]
    store.remove(11)
    assert store.db.accounts()[0]["main_character_id"] is None
    store.save_token(TokenData(**_legacy(12, "c12")))  # joins the same account as main
    [account] = store.db.accounts()
    assert account["main_character_id"] == 12


def test_owner_hash_is_read_from_the_jwt_and_stored(tmp_path):
    auth = EVEAuth(AppConfig(eve_sso=SSOConfig(client_id="abc"),
                             token_storage=TokenStorageConfig(path=str(tmp_path / "tokens.json"))))
    claims = {"sub": "CHARACTER:EVE:42", "name": "Caitlin Kev", "owner": "hash==", "scp": "a"}
    jwt = "x." + base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=") + ".y"
    info = auth._verify_token(jwt)
    assert info["owner_hash"] == "hash==" and info["character_id"] == 42

    auth.token_store.save_token(TokenData(**_legacy(42, "Caitlin Kev"), owner_hash="hash=="))
    auth.token_store.save_token(TokenData(**_legacy(42, "Caitlin Kev")))  # unknown: kept
    assert auth.token_store.get(42).owner_hash == "hash=="


def test_facilities_json_is_imported_and_scoped_per_account(tmp_path):
    path = tmp_path / "facilities.json"
    profile = FacilityProfile(name="5LJ Sotiyo", structure_type="sotiyo", solar_system_id=30000001,
                              tax_rate=1.0)
    path.write_text(json.dumps({"5lj sotiyo": profile.model_dump()}))

    store = FacilityStore(path)
    assert [f.name for f in store.list()] == ["5LJ Sotiyo"]
    assert store.get("5lj SOTIYO").tax_rate == 1.0
    assert not path.exists() and (tmp_path / "facilities.json.migrated").exists()

    other = FacilityStore(path, account_id=2)
    assert other.list() == [] and other.get("5LJ Sotiyo") is None
    other.save(FacilityProfile(name="Mine", solar_system_id=30000002))
    assert [f.name for f in store.list()] == ["5LJ Sotiyo"]
    assert store.delete("Mine") is False and other.delete("Mine") is True


def test_schema_version_is_recorded(tmp_path):
    db = AccountsDB(tmp_path / "accounts.db")
    AccountsDB(db.path)  # reopening does not re-run the steps
    conn = sqlite3.connect(db.path)
    assert conn.execute("SELECT version FROM schema_version").fetchall() == [(1,)]
