"""Accounts database (``accounts.db``): accounts, characters, tokens, facilities.

Shared by the MCP server and the dashboard. It replaces ``tokens.json`` and
``facilities.json``: on first use their content is imported (the files are
copied to a ``backup-<timestamp>/`` folder and renamed ``*.migrated``).

- ``accounts``: one per person, pointing at its main character.
- ``characters``: every linked character belongs to exactly one account.
- ``tokens``: OAuth tokens, encrypted at rest (Fernet). The key comes from
  ``EVE_TOKEN_KEY``; without it one is generated in ``token_key`` next to the
  database (set the variable in production so the key is not in the backups).
- ``facilities``: industry facility profiles, per account.

Until accounts are separated in the dashboard and the MCP, everything belongs
to the first account (``DEFAULT_ACCOUNT_ID``).

The location is ``EVE_ACCOUNTS_DB``, otherwise ``accounts.db`` next to the
legacy file the caller names (tokens.json or facilities.json), so existing
setups keep their data folder.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import logging
import os
import secrets
import shutil
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from cryptography.fernet import Fernet, InvalidToken

log = logging.getLogger(__name__)

ACCOUNTS_DB_ENV = "EVE_ACCOUNTS_DB"
TOKEN_KEY_ENV = "EVE_TOKEN_KEY"
MIGRATION_MAIN_ENV = "EVE_MIGRATION_MAIN"
DEFAULT_MIGRATION_MAIN = "Caitlin Kev"
DEFAULT_ACCOUNT_ID = 1

# Numbered schema steps: step N brings the database to version N. Never edit a
# shipped step; append a new one. Plain SQL that Postgres also accepts.
SCHEMA_STEPS: list[str] = [
    """
    CREATE TABLE accounts (
        id                 INTEGER PRIMARY KEY,
        main_character_id  INTEGER,
        is_admin           INTEGER NOT NULL DEFAULT 0,
        disabled           INTEGER NOT NULL DEFAULT 0,
        session_version    INTEGER NOT NULL DEFAULT 1,
        created_at         TEXT NOT NULL
    );
    CREATE TABLE characters (
        character_id       INTEGER PRIMARY KEY,
        account_id         INTEGER NOT NULL REFERENCES accounts(id),
        name               TEXT NOT NULL,
        owner_hash         TEXT,
        linked_at          TEXT NOT NULL
    );
    CREATE INDEX characters_account ON characters(account_id);
    CREATE TABLE tokens (
        character_id       INTEGER PRIMARY KEY
                           REFERENCES characters(character_id) ON DELETE CASCADE,
        access_token_enc   TEXT NOT NULL,
        refresh_token_enc  TEXT NOT NULL,
        expires_at         REAL NOT NULL,
        scopes             TEXT NOT NULL DEFAULT '[]',
        updated_at         TEXT NOT NULL
    );
    CREATE TABLE facilities (
        account_id         INTEGER NOT NULL,
        key                TEXT NOT NULL,
        profile            TEXT NOT NULL,
        updated_at         TEXT NOT NULL,
        PRIMARY KEY (account_id, key)
    );
    """,
]


def accounts_db_path(near: Path | str) -> Path:
    """EVE_ACCOUNTS_DB, else accounts.db in the folder of ``near``."""
    env = os.environ.get(ACCOUNTS_DB_ENV)
    return Path(env) if env else Path(near).with_name("accounts.db")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _write_private(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value)


def _load_or_create_key(key_file: Path) -> str:
    """Read the generated key, creating it atomically so parallel processes agree."""
    if not key_file.exists():
        tmp = key_file.with_name(f"{key_file.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        _write_private(tmp, secrets.token_urlsafe(48))
        try:
            os.link(tmp, key_file)  # fails if another process created it first
            log.warning("%s not set: generated a token encryption key in %s",
                        TOKEN_KEY_ENV, key_file)
        except FileExistsError:
            pass
        finally:
            tmp.unlink(missing_ok=True)
    value = key_file.read_text().strip()
    if not value:
        raise RuntimeError(f"{key_file} is empty: delete it or set {TOKEN_KEY_ENV}")
    return value


_ciphers: dict[str, Fernet] = {}
_cipher_lock = threading.Lock()


def _cipher(db_path: Path) -> Fernet:
    """Fernet cipher from EVE_TOKEN_KEY (any string), else from a generated key file."""
    raw = os.environ.get(TOKEN_KEY_ENV)
    cache_key = f"env:{raw}" if raw else f"file:{db_path}"
    with _cipher_lock:
        if cache_key in _ciphers:
            return _ciphers[cache_key]
        if not raw:
            raw = _load_or_create_key(db_path.with_name("token_key"))
        key = base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest())
        _ciphers[cache_key] = Fernet(key)
        return _ciphers[cache_key]


def _backup_and_retire(path: Path) -> None:
    """Copy a legacy file to backup-<timestamp>/ and rename it to <name>.migrated."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    backup_dir = path.parent / f"backup-{stamp}"
    try:
        backup_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup_dir / path.name)
        os.replace(path, path.with_name(path.name + ".migrated"))
    except FileNotFoundError:
        pass  # another process migrated it meanwhile


class AccountsDB:
    """Thin SQLite wrapper: a short-lived connection per operation."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._migrate_schema()

    # ── connections and schema ──────────────────────────────────

    @contextlib.contextmanager
    def connect(self, write: bool = False) -> Iterator[sqlite3.Connection]:
        """Connection inside a transaction; ``write`` takes the write lock up front."""
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 30000")
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield conn
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    def _migrate_schema(self) -> None:
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            conn.execute("PRAGMA busy_timeout = 30000")
            if conn.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
                conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
            if self._version(conn) >= len(SCHEMA_STEPS):
                return
            conn.execute("BEGIN IMMEDIATE")  # recheck under the lock: another process may migrate
            try:
                version = self._version(conn)
                for step in SCHEMA_STEPS[version:]:
                    for statement in (s.strip() for s in step.split(";")):
                        if statement:
                            conn.execute(statement)
                conn.execute("DELETE FROM schema_version")
                conn.execute("INSERT INTO schema_version (version) VALUES (?)",
                             (len(SCHEMA_STEPS),))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    @staticmethod
    def _version(conn: sqlite3.Connection) -> int:
        row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
        return row[0] or 0

    # ── accounts ────────────────────────────────────────────────

    def accounts(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM accounts ORDER BY id")]

    def characters(self, account_id: Optional[int] = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM characters"
        params: tuple = ()
        if account_id is not None:
            sql += " WHERE account_id = ?"
            params = (account_id,)
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql + " ORDER BY linked_at, rowid", params)]

    def _default_account(self, conn: sqlite3.Connection, character_id: int) -> int:
        """The single account used until accounts are separated; created on demand."""
        row = conn.execute("SELECT id, main_character_id FROM accounts ORDER BY id LIMIT 1").fetchone()
        if row is None:
            cur = conn.execute(
                "INSERT INTO accounts (main_character_id, is_admin, created_at) VALUES (?, 1, ?)",
                (character_id, _now()))
            return int(cur.lastrowid)
        if row["main_character_id"] is None:
            conn.execute("UPDATE accounts SET main_character_id = ? WHERE id = ?",
                         (character_id, row["id"]))
        return int(row["id"])

    # ── tokens ──────────────────────────────────────────────────

    def _encrypt(self, value: str) -> str:
        return _cipher(self.path).encrypt(value.encode()).decode()

    def _decrypt(self, value: str) -> str:
        return _cipher(self.path).decrypt(value.encode()).decode()

    def _token_row(self, row: sqlite3.Row) -> Optional[dict[str, Any]]:
        try:
            access, refresh = self._decrypt(row["access_token_enc"]), self._decrypt(row["refresh_token_enc"])
        except InvalidToken:
            log.error("Cannot decrypt the token of character %s: was %s changed? "
                      "Log the character in again.", row["character_id"], TOKEN_KEY_ENV)
            return None
        return {
            "character_id": row["character_id"],
            "character_name": row["name"],
            "access_token": access,
            "refresh_token": refresh,
            "expires_at": row["expires_at"],
            "scopes": json.loads(row["scopes"] or "[]"),
            "owner_hash": row["owner_hash"],
        }

    _TOKEN_SELECT = """SELECT t.*, c.name, c.owner_hash FROM tokens t
                       JOIN characters c ON c.character_id = t.character_id"""

    def get_token(self, character_id: int) -> Optional[dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute(self._TOKEN_SELECT + " WHERE t.character_id = ?",
                               (character_id,)).fetchone()
        return self._token_row(row) if row else None

    def all_tokens(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(self._TOKEN_SELECT + " ORDER BY c.linked_at, c.rowid").fetchall()
        return [t for t in (self._token_row(r) for r in rows) if t is not None]

    def _save_token(self, conn: sqlite3.Connection, token: dict[str, Any],
                    account_id: Optional[int] = None) -> None:
        cid = int(token["character_id"])
        row = conn.execute("SELECT account_id FROM characters WHERE character_id = ?",
                           (cid,)).fetchone()
        if row is None:
            if account_id is None:
                account_id = self._default_account(conn, cid)
            conn.execute(
                """INSERT INTO characters (character_id, account_id, name, owner_hash, linked_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (cid, account_id, token["character_name"], token.get("owner_hash"), _now()))
        else:
            conn.execute(
                """UPDATE characters SET name = ?, owner_hash = COALESCE(?, owner_hash)
                   WHERE character_id = ?""",
                (token["character_name"], token.get("owner_hash"), cid))
        conn.execute(
            """INSERT INTO tokens (character_id, access_token_enc, refresh_token_enc,
                                   expires_at, scopes, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT (character_id) DO UPDATE SET
                   access_token_enc = excluded.access_token_enc,
                   refresh_token_enc = excluded.refresh_token_enc,
                   expires_at = excluded.expires_at,
                   scopes = excluded.scopes,
                   updated_at = excluded.updated_at""",
            (cid, self._encrypt(token["access_token"]), self._encrypt(token["refresh_token"]),
             float(token["expires_at"]), json.dumps(list(token.get("scopes") or [])), _now()))

    def save_token(self, token: dict[str, Any]) -> None:
        """Store a token; a new character joins the default account."""
        with self.connect(write=True) as conn:
            self._save_token(conn, token)

    def remove_character(self, character_id: int) -> None:
        """Unlink a character: its token goes, a main is handed to another character."""
        with self.connect(write=True) as conn:
            row = conn.execute("SELECT account_id FROM characters WHERE character_id = ?",
                               (character_id,)).fetchone()
            conn.execute("DELETE FROM tokens WHERE character_id = ?", (character_id,))
            conn.execute("DELETE FROM characters WHERE character_id = ?", (character_id,))
            if row is None:
                return
            account = conn.execute("SELECT main_character_id FROM accounts WHERE id = ?",
                                   (row["account_id"],)).fetchone()
            if account and account["main_character_id"] == character_id:
                nxt = conn.execute(
                    """SELECT character_id FROM characters WHERE account_id = ?
                       ORDER BY linked_at, rowid LIMIT 1""", (row["account_id"],)).fetchone()
                conn.execute("UPDATE accounts SET main_character_id = ? WHERE id = ?",
                             (nxt["character_id"] if nxt else None, row["account_id"]))

    def import_legacy_tokens(self, path: Path | str) -> int:
        """Import tokens.json once into the default account; returns characters imported.

        The main is EVE_MIGRATION_MAIN (name or character id), else Caitlin Kev,
        else the first character of the file. Characters already in the
        database keep their (newer) token.
        """
        path = Path(path)
        if not path.exists():
            return 0
        try:
            data = json.loads(path.read_text())
            tokens = [dict(v, character_id=int(k)) for k, v in data.items()]
        except (OSError, ValueError, AttributeError) as e:
            log.error("Cannot import %s: %s", path, e)
            return 0
        imported = 0
        with self.connect(write=True) as conn:
            known = {r[0] for r in conn.execute("SELECT character_id FROM characters")}
            new = [t for t in tokens if t["character_id"] not in known]
            if new:
                main = _pick_main(new)
                account_id = self._default_account(conn, main)
                for t in new:
                    self._save_token(conn, t, account_id)
                    imported += 1
        _backup_and_retire(path)
        if imported:
            log.info("Imported %d characters from %s into %s", imported, path, self.path)
        return imported

    # ── facilities ──────────────────────────────────────────────

    def facilities(self, account_id: int) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT profile FROM facilities WHERE account_id = ? ORDER BY rowid",
                                (account_id,)).fetchall()
        return [json.loads(r["profile"]) for r in rows]

    def facility(self, account_id: int, key: str) -> Optional[dict[str, Any]]:
        with self.connect() as conn:
            row = conn.execute("SELECT profile FROM facilities WHERE account_id = ? AND key = ?",
                               (account_id, key)).fetchone()
        return json.loads(row["profile"]) if row else None

    def save_facility(self, account_id: int, key: str, profile: dict[str, Any]) -> None:
        with self.connect(write=True) as conn:
            conn.execute(
                """INSERT INTO facilities (account_id, key, profile, updated_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT (account_id, key) DO UPDATE SET
                       profile = excluded.profile, updated_at = excluded.updated_at""",
                (account_id, key, json.dumps(profile), _now()))

    def delete_facility(self, account_id: int, key: str) -> bool:
        with self.connect(write=True) as conn:
            cur = conn.execute("DELETE FROM facilities WHERE account_id = ? AND key = ?",
                               (account_id, key))
            return cur.rowcount > 0

    def import_legacy_facilities(self, path: Path | str, account_id: int = DEFAULT_ACCOUNT_ID) -> int:
        """Import facilities.json once; profiles already in the database win."""
        path = Path(path)
        if not path.exists():
            return 0
        try:
            data = json.loads(path.read_text())
            items = list(data.items())
        except (OSError, ValueError, AttributeError) as e:
            log.error("Cannot import %s: %s", path, e)
            return 0
        imported = 0
        with self.connect(write=True) as conn:
            for key, profile in items:
                cur = conn.execute(
                    """INSERT INTO facilities (account_id, key, profile, updated_at)
                       VALUES (?, ?, ?, ?) ON CONFLICT (account_id, key) DO NOTHING""",
                    (account_id, str(key), json.dumps(profile), _now()))
                imported += cur.rowcount
        _backup_and_retire(path)
        if imported:
            log.info("Imported %d facility profiles from %s into %s", imported, path, self.path)
        return imported


def _pick_main(tokens: list[dict[str, Any]]) -> int:
    wanted = (os.environ.get(MIGRATION_MAIN_ENV) or DEFAULT_MIGRATION_MAIN).strip()
    for t in tokens:
        if str(t["character_id"]) == wanted or str(t.get("character_name", "")).lower() == wanted.lower():
            return int(t["character_id"])
    return int(tokens[0]["character_id"])
