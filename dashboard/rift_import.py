"""Import past wallet history from RIFT (riftforeve.online).

RIFT keeps what it downloads from ESI in a local SQLite file, ``local.db``
(in its data folder, e.g. ``%LOCALAPPDATA%/RIFT``). ESI only returns the last
30 days of journal, so RIFT's copy fills the dashboard's history backwards.

Read from it, never written:

- ``WalletJournalEntries``: ESI journal ids, ``characterId``, ``date`` in
  epoch milliseconds -> ``journal`` (corporation wallets skipped).
- ``WalletTransactions``: no character column; the owner comes from the
  journal entry whose context is the transaction (``market_transaction`` for
  sales and direct buys, ``market_escrow`` for buy orders), else from the
  entry named by ``journalRefId``. Transactions with neither can't be
  assigned and are skipped.
- RIFT stores context types as enum names (``Contract``, ``MarketTransaction``);
  they are saved as ESI's (``contract_id``, ``market_transaction_id``).
- ``CharacterAffiliations`` -> ``affiliations`` (only where we have none).
- ``Characters2`` (name cache) -> ``names`` for counterparties.

Every character's wallet is imported, linked or not: the others are listed in
``own_characters`` and their rows stay hidden until they are linked (views
only show linked characters), while ISK between any of them never counts as
income or expense. Rows already present
are kept (INSERT OR IGNORE on the ESI ids), so importing twice is harmless.
The upload may be ``local.db`` itself or a zip of RIFT's folder: only
``local.db`` is read from a zip (RIFT's settings.json holds login tokens).
"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dashboard.categories import categorize
from dashboard.db import Database
from dashboard.i18n import t

REQUIRED = {"WalletJournalEntries", "WalletTransactions"}
# RIFT's context type enum -> ESI context_id_type
CONTEXT_TYPES = {
    "Alliance": "alliance_id", "Character": "character_id", "Contract": "contract_id",
    "Corporation": "corporation_id", "EveSystem": "eve_system",
    "IndustryJob": "industry_job_id", "MarketTransaction": "market_transaction_id",
    "Planet": "planet_id", "Station": "station_id", "Structure": "structure_id",
    "System": "system_id", "Type": "type_id",
}
MAX_DB_BYTES = 2 * 1024 ** 3


class RiftImportError(Exception):
    pass


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def extract_local_db(upload: Path, workdir: Path) -> Path:
    """The SQLite file to read: the upload itself, or local.db from a zip."""
    with open(upload, "rb") as f:
        head = f.read(16)
    if head.startswith(b"SQLite format 3"):
        return upload
    if not zipfile.is_zipfile(upload):
        raise RiftImportError(t("Il file non è un database di RIFT (local.db) né uno zip."))
    with zipfile.ZipFile(upload) as z:
        entries = [i for i in z.infolist()
                   if Path(i.filename).name == "local.db" and not i.is_dir()]
        if not entries:
            raise RiftImportError(t("Nello zip non c'è local.db di RIFT."))
        entry = min(entries, key=lambda i: len(i.filename))  # the top-level one
        if entry.file_size > MAX_DB_BYTES:
            raise RiftImportError(t("local.db è troppo grande."))
        out = workdir / "local.db"
        with z.open(entry) as src, open(out, "wb") as dst:
            shutil.copyfileobj(src, dst)
    return out


def import_rift(db: Database, upload: Path) -> dict[str, Any]:
    """Import a RIFT local.db (or a zip holding it) into the dashboard DB."""
    with tempfile.TemporaryDirectory() as tmp:
        path = extract_local_db(Path(upload), Path(tmp))
        try:
            src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            src.row_factory = sqlite3.Row
            tables = {r[0] for r in src.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'")}
        except sqlite3.DatabaseError as e:
            raise RiftImportError(t("Database di RIFT illeggibile: {error}", error=e)) from e
        if not REQUIRED <= tables:
            src.close()
            raise RiftImportError(t("Il database non contiene il wallet di RIFT."))
        try:
            return _copy(db, src, tables)
        finally:
            src.close()


def _copy(db: Database, src: sqlite3.Connection, tables: set[str]) -> dict[str, Any]:
    linked = {r["character_id"] for r in db.query("SELECT character_id FROM characters")}
    stats: dict[str, Any] = {"journal": 0, "transactions": 0, "unassigned": 0,
                             "affiliations": 0, "names": 0, "characters": 0,
                             "not_linked": [], "first": None, "last": None}
    owner: dict[int, int] = {}  # journal id -> character
    by_tx: dict[int, int] = {}  # transaction id -> character (journal context)
    rows = []
    for e in src.execute(
            "SELECT * FROM WalletJournalEntries WHERE NOT isCorporationWallet "
            "AND characterId IS NOT NULL"):
        cid = e["characterId"]
        owner[e["id"]] = cid
        if e["contextIdType"] == "MarketTransaction" and e["contextId"] and \
                e["refType"] in ("market_transaction", "market_escrow"):
            by_tx[e["contextId"]] = cid
        rows.append((e["id"], cid, _iso(e["date"]), e["refType"], categorize(e["refType"]),
                     e["amount"] or 0.0, e["balance"], e["firstPartyId"], e["secondPartyId"],
                     e["description"], e["reason"], e["contextId"],
                     CONTEXT_TYPES.get(e["contextIdType"], e["contextIdType"]),
                     e["tax"]))
    mine = set(owner.values())
    if rows:
        dates = [r[2] for r in rows]
        stats["first"], stats["last"] = min(dates)[:10], max(dates)[:10]

    tx = []
    for r in src.execute("SELECT * FROM WalletTransactions"):
        cid = by_tx.get(r["transactionId"]) or owner.get(r["journalRefId"])
        if cid is None:
            stats["unassigned"] += 1
            continue
        tx.append((r["transactionId"], cid, _iso(r["date"]), r["typeId"], r["quantity"],
                   r["unitPrice"], r["clientId"], r["locationId"], int(bool(r["isBuy"])),
                   int(bool(r["isPersonal"])), r["journalRefId"]))

    aff = []
    if "CharacterAffiliations" in tables:
        aff = [(a["characterId"], a["corporationId"], a["allianceId"], _iso(a["checkTimestamp"]))
               for a in src.execute("SELECT * FROM CharacterAffiliations")
               if a["characterId"] not in mine]
    parties = {p for r in rows for p in (r[7], r[8]) if p} | {r[6] for r in tx if r[6]}
    names = []
    if "Characters2" in tables:
        names = [(c["characterId"], c["name"], "character", None)
                 for c in src.execute("SELECT name, characterId FROM Characters2 "
                                      "WHERE characterId IS NOT NULL")
                 if c["characterId"] in parties | mine]
    char_names = {n[0]: n[1] for n in names}
    stats["characters"] = len(mine)
    stats["not_linked"] = sorted(char_names.get(c, f"#{c}") for c in mine - linked)

    with db.connect() as conn:
        def run(sql: str, data: list) -> int:
            before = conn.total_changes
            conn.executemany(sql, data)
            return conn.total_changes - before
        stats["journal"] = run(
            """INSERT OR IGNORE INTO journal(id, character_id, date, ref_type, category,
               amount, balance, first_party_id, second_party_id, description, reason,
               context_id, context_id_type, tax)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", rows)
        stats["transactions"] = run(
            """INSERT OR IGNORE INTO transactions(transaction_id, character_id, date, type_id,
               quantity, unit_price, client_id, location_id, is_buy, is_personal,
               journal_ref_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""", tx)
        stats["affiliations"] = run(
            "INSERT OR IGNORE INTO affiliations VALUES (?, ?, ?, ?)", aff)
        conn.executemany(
            """INSERT INTO own_characters(character_id, name, source) VALUES (?, ?, 'rift')
               ON CONFLICT(character_id) DO UPDATE
               SET name = COALESCE(excluded.name, own_characters.name)""",
            [(c, char_names.get(c)) for c in sorted(mine)])
        stats["names"] = run(
            "INSERT OR IGNORE INTO names(id, name, category, system_id) VALUES (?, ?, ?, ?)",
            names)
    return stats
