"""Background sync: pulls ESI data for every linked character into SQLite.

Every dataset has a minimum interval, and ESI's ``Expires`` header pushes the
next run later when the cached response cannot have changed yet, so the
dashboard never asks ESI for data it cannot get anyway.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

import requests

from eve_esi.auth import EVEAuth
from eve_esi.client import ESIClient, ESIError
from eve_esi.config import AppConfig
from eve_esi.endpoints import characters as esi_characters
from eve_esi.endpoints import history, universe

from dashboard import i18n, pricing
from dashboard.categories import categorize
from dashboard.db import Database
from dashboard.i18n import N_, t

log = logging.getLogger("dashboard.sync")

GLOBAL = 0  # character_id used for datasets that don't belong to a character

SCOPE_WALLET = "esi-wallet.read_character_wallet.v1"
SCOPE_ASSETS = "esi-assets.read_assets.v1"
SCOPE_ORDERS = "esi-markets.read_character_orders.v1"
SCOPE_MINING = "esi-industry.read_character_mining.v1"
SCOPE_STRUCTURES = "esi-universe.read_structures.v1"
SCOPE_CONTRACTS = "esi-contracts.read_character_contracts.v1"
SCOPE_BLUEPRINTS = "esi-characters.read_blueprints.v1"
SCOPE_SKILLS = "esi-skills.read_skills.v1"
SCOPE_JOBS = "esi-industry.read_character_jobs.v1"
ITEMS_PER_PASS = 50  # contract item lookups per character per pass


@dataclass(frozen=True)
class Dataset:
    name: str
    label: str
    scope: Optional[str]
    min_interval: int  # seconds


DATASETS: list[Dataset] = [
    Dataset("balance", N_("Saldo wallet"), SCOPE_WALLET, 15 * 60),
    Dataset("journal", N_("Journal wallet"), SCOPE_WALLET, 30 * 60),
    Dataset("transactions", N_("Transazioni mercato"), SCOPE_WALLET, 30 * 60),
    Dataset("orders", N_("Ordini di mercato"), SCOPE_ORDERS, 20 * 60),
    Dataset("assets", N_("Asset"), SCOPE_ASSETS, 60 * 60),
    Dataset("mining", N_("Mining ledger"), SCOPE_MINING, 60 * 60),
    Dataset("contracts", N_("Contratti"), SCOPE_CONTRACTS, 30 * 60),
    Dataset("blueprints", N_("Blueprint"), SCOPE_BLUEPRINTS, 60 * 60),
    Dataset("skills", N_("Skill"), SCOPE_SKILLS, 6 * 60 * 60),
    Dataset("industry_jobs", N_("Job industriali"), SCOPE_JOBS, 15 * 60),
]
DATASET_BY_NAME = {d.name: d for d in DATASETS}
PRICES_INTERVAL = 6 * 3600
COST_INDEX_INTERVAL = 3600
JANICE_INTERVAL = 3600
SYSTEMS_INTERVAL = 7 * 24 * 3600
AFFILIATION_MAX_AGE = 7 * 24 * 3600   # corporation of counterparties
# NPC ids (factions, NPC corporations, agents): never a client or supplier.
NPC_IDS = "BETWEEN 500000 AND 3999999"
ERROR_RETRY = 10 * 60
SCOPE_RETRY = 6 * 3600


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def is_station(location_id: int) -> bool:
    return 60_000_000 <= location_id < 64_000_000


def is_structure(location_id: int) -> bool:
    return location_id > 1_000_000_000_000


def is_system(location_id: int) -> bool:
    return 30_000_000 <= location_id < 33_000_000


class Syncer:
    """Runs sync passes on a background thread; safe to trigger from web handlers."""

    def __init__(
        self,
        db: Database,
        load_config: Callable[[], AppConfig],
        interval: int = 60,
        client_factory: Callable[[AppConfig, Optional[int]], ESIClient] = ESIClient,
    ):
        self.db = db
        self.load_config = load_config
        self.interval = interval
        self.client_factory = client_factory
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._pass_lock = threading.Lock()
        self.running_since: Optional[datetime] = None

    # ── thread control ──────────────────────────────────────────

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="dashboard-sync", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def trigger(self, character_id: Optional[int] = None) -> None:
        """Make datasets due now (one character or all) and wake the thread."""
        with self.db.connect() as conn:
            if character_id is None:
                conn.execute("UPDATE sync_state SET next_due = NULL")
            else:
                conn.execute("UPDATE sync_state SET next_due = NULL WHERE character_id = ?",
                             (character_id,))
        self._wake.set()

    def trigger_dataset(self, dataset: str, character_id: int = GLOBAL) -> None:
        """Make one dataset due now and wake the thread."""
        with self.db.connect() as conn:
            conn.execute("UPDATE sync_state SET next_due = NULL "
                         "WHERE character_id = ? AND dataset = ?", (character_id, dataset))
        self._wake.set()

    def refresh_asset_values(self) -> None:
        """Re-value today's asset snapshot of every character (prices changed)."""
        for (char_id,) in self.db.query("SELECT character_id FROM characters"):
            self._update_assets_value(char_id)

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.run_once()
            except Exception:  # noqa: BLE001 - keep the thread alive
                log.exception("sync pass failed")
            self._wake.wait(self.interval)
            self._wake.clear()

    # ── one pass ────────────────────────────────────────────────

    def run_once(self) -> None:
        if not self._pass_lock.acquire(blocking=False):
            return
        try:
            self.running_since = utcnow()
            i18n.set_language(i18n.load(self.db))  # messages saved in the chosen language
            config = self.load_config()
            auth = EVEAuth(config)
            tokens = auth.list_characters()
            self._sync_characters(tokens)
            public = self.client_factory(config, None)
            if self._due(GLOBAL, "prices"):
                self._run(GLOBAL, "prices", lambda: self._sync_prices(public))
            if pricing.load(self.db).use_janice and self._due(GLOBAL, "janice"):
                if self._run(GLOBAL, "janice", lambda: self._sync_janice(),
                             min_interval=JANICE_INTERVAL):
                    for char_id in tokens:
                        self._update_assets_value(char_id)
            if self._due(GLOBAL, "systems"):
                self._run(GLOBAL, "systems", lambda: self._sync_systems(public),
                          min_interval=SYSTEMS_INTERVAL)
            if self._due(GLOBAL, "cost_indices"):
                self._run(GLOBAL, "cost_indices", lambda: self._sync_cost_indices(public),
                          min_interval=COST_INDEX_INTERVAL)
            for char_id, token in tokens.items():
                client = self.client_factory(config, char_id)
                touched_assets = False
                for ds in DATASETS:
                    if not self._due(char_id, ds.name):
                        continue
                    if ds.scope and ds.scope not in token.scopes:
                        self._set_state(char_id, ds.name, error=t("Scope mancante: {scope}", scope=ds.scope),
                                        retry=SCOPE_RETRY)
                        continue
                    fn = getattr(self, f"_sync_{ds.name}")
                    ok = self._run(char_id, ds.name, lambda fn=fn: fn(client, char_id),
                                   min_interval=ds.min_interval)
                    touched_assets |= ok and ds.name == "assets"
                if touched_assets:
                    self._update_assets_value(char_id)
            self._resolve_names(config, public, tokens)
        finally:
            self.running_since = None
            self._pass_lock.release()

    def _run(self, char_id: int, dataset: str, fn: Callable[[], Optional[datetime]],
             min_interval: int = PRICES_INTERVAL) -> bool:
        try:
            expires = fn()
        except ESIError as e:
            if e.status_code in (401, 403):
                msg, retry = t("Accesso negato da ESI ({status}): {error}", status=e.status_code, error=e), SCOPE_RETRY
            else:
                msg, retry = str(e), ERROR_RETRY
            log.warning("sync %s/%s: %s", char_id, dataset, msg)
            self._set_state(char_id, dataset, error=msg, retry=retry)
            return False
        except requests.HTTPError as e:  # token refresh refused (revoked/expired grant)
            msg = t("Login SSO non più valido, ricollega il personaggio ({error})", error=e)
            self._set_state(char_id, dataset, error=msg, retry=SCOPE_RETRY)
            return False
        except Exception as e:  # noqa: BLE001
            log.exception("sync %s/%s", char_id, dataset)
            self._set_state(char_id, dataset, error=f"{type(e).__name__}: {e}", retry=ERROR_RETRY)
            return False
        now = utcnow()
        next_due = now + timedelta(seconds=min_interval)
        if expires and expires > next_due:
            next_due = expires
        self._set_state(char_id, dataset, ok_at=now, next_due=next_due)
        return True

    def _due(self, char_id: int, dataset: str) -> bool:
        row = self.db.one("SELECT next_due FROM sync_state WHERE character_id=? AND dataset=?",
                          (char_id, dataset))
        if row is None or row["next_due"] is None:
            return True
        return parse_iso(row["next_due"]) <= utcnow()

    def _set_state(self, char_id: int, dataset: str, ok_at: Optional[datetime] = None,
                   next_due: Optional[datetime] = None, error: Optional[str] = None,
                   retry: int = ERROR_RETRY) -> None:
        if error is not None:
            next_due = utcnow() + timedelta(seconds=retry)
        with self.db.connect() as conn:
            conn.execute(
                """INSERT INTO sync_state(character_id, dataset, last_ok, next_due, last_error)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(character_id, dataset) DO UPDATE SET
                     last_ok = COALESCE(excluded.last_ok, sync_state.last_ok),
                     next_due = excluded.next_due,
                     last_error = excluded.last_error""",
                (char_id, dataset, iso(ok_at) if ok_at else None,
                 iso(next_due) if next_due else None, error),
            )

    # ── datasets ────────────────────────────────────────────────

    def _sync_characters(self, tokens: dict) -> None:
        now = iso(utcnow())
        with self.db.connect() as conn:
            for char_id, token in tokens.items():
                conn.execute(
                    """INSERT INTO characters(character_id, name, updated_at) VALUES (?, ?, ?)
                       ON CONFLICT(character_id) DO UPDATE SET name = excluded.name""",
                    (char_id, token.character_name, now),
                )
            if tokens:
                marks = ",".join("?" * len(tokens))
                conn.execute(f"DELETE FROM characters WHERE character_id NOT IN ({marks})",
                             tuple(tokens))
            else:
                conn.execute("DELETE FROM characters")

    def _sync_prices(self, client: ESIClient) -> Optional[datetime]:
        res = history.market_prices(client)
        with self.db.connect() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO prices(type_id, average_price, adjusted_price) "
                "VALUES (?, ?, ?)",
                [(p["type_id"], p.get("average_price"), p.get("adjusted_price"))
                 for p in res.data or []],
            )
        return res.expires

    def _sync_janice(self) -> Optional[datetime]:
        """Janice prices for everything the dashboard values (see pricing.refresh)."""
        pricing.refresh(self.db)
        return None

    def _sync_systems(self, client: ESIClient) -> Optional[datetime]:
        """Solar system names, for the system search autocomplete."""
        res = history.solar_systems(client)
        known = {r[0] for r in self.db.query("SELECT id FROM solar_systems")}
        new = [i for i in res.data or [] if i not in known]
        if new:
            rows = [(n["id"], n["name"]) for n in universe.resolve_names(client, new)]
            with self.db.connect() as conn:
                conn.executemany("INSERT OR REPLACE INTO solar_systems VALUES (?, ?)", rows)
        return None  # weekly is plenty: the list changes almost never

    def _sync_cost_indices(self, client: ESIClient) -> Optional[datetime]:
        res = history.industry_systems(client)
        rows = [(s["solar_system_id"], ci["activity"], float(ci["cost_index"]))
                for s in res.data or [] for ci in s.get("cost_indices", [])]
        with self.db.connect() as conn:
            conn.execute("DELETE FROM cost_indices")
            conn.executemany("INSERT OR REPLACE INTO cost_indices VALUES (?, ?, ?)", rows)
        return res.expires

    def _sync_blueprints(self, client: ESIClient, char_id: int) -> Optional[datetime]:
        res = history.blueprints(client)
        with self.db.connect() as conn:
            conn.execute("DELETE FROM blueprints WHERE character_id = ?", (char_id,))
            conn.executemany(
                """INSERT OR REPLACE INTO blueprints(item_id, character_id, type_id, location_id,
                   location_flag, quantity, me, te, runs) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(b["item_id"], char_id, b["type_id"], b.get("location_id"),
                  b.get("location_flag"), b.get("quantity", -1), b.get("material_efficiency"),
                  b.get("time_efficiency"), b.get("runs")) for b in res.data or []],
            )
        return res.expires

    JOB_COLUMNS = ("installer_id", "activity_id", "blueprint_id", "blueprint_type_id",
                   "product_type_id", "runs", "licensed_runs", "successful_runs", "cost",
                   "status", "facility_id", "station_id", "output_location_id", "start_date",
                   "end_date", "completed_date", "probability")

    def _sync_industry_jobs(self, client: ESIClient, char_id: int) -> Optional[datetime]:
        res = history.industry_jobs(client)
        cols = self.JOB_COLUMNS
        with self.db.connect() as conn:
            conn.executemany(
                f"""INSERT INTO industry_jobs(job_id, character_id, {", ".join(cols)})
                    VALUES (?, ?, {", ".join("?" * len(cols))})
                    ON CONFLICT(job_id) DO UPDATE SET character_id = excluded.character_id,
                    {", ".join(f"{k} = excluded.{k}" for k in cols)}""",
                [(j["job_id"], char_id, *(j.get(k) for k in cols)) for j in res.data or []])
        return res.expires

    def _sync_skills(self, client: ESIClient, char_id: int) -> Optional[datetime]:
        res = history.skills(client)
        rows = (res.data or {}).get("skills", [])
        with self.db.connect() as conn:
            conn.execute("DELETE FROM char_skills WHERE character_id = ?", (char_id,))
            conn.executemany(
                "INSERT OR REPLACE INTO char_skills(character_id, skill_id, level) VALUES (?, ?, ?)",
                [(char_id, s["skill_id"], s.get("active_skill_level", s.get("trained_skill_level", 0)))
                 for s in rows])
        return res.expires

    def _sync_balance(self, client: ESIClient, char_id: int) -> Optional[datetime]:
        res = history.wallet_balance(client)
        today = utcnow().strftime("%Y-%m-%d")
        with self.db.connect() as conn:
            conn.execute(
                """INSERT INTO snapshots(character_id, date, wallet) VALUES (?, ?, ?)
                   ON CONFLICT(character_id, date) DO UPDATE SET wallet = excluded.wallet""",
                (char_id, today, float(res.data or 0)),
            )
        return res.expires

    def _sync_journal(self, client: ESIClient, char_id: int) -> Optional[datetime]:
        res = history.wallet_journal(client)
        rows = [
            (e["id"], char_id, e["date"], e.get("ref_type", "unknown"),
             categorize(e.get("ref_type", "")), e.get("amount", 0.0), e.get("balance"),
             e.get("first_party_id"), e.get("second_party_id"), e.get("description"),
             e.get("reason"), e.get("context_id"), e.get("context_id_type"), e.get("tax"))
            for e in res.data or []
        ]
        with self.db.connect() as conn:
            conn.executemany(
                """INSERT OR IGNORE INTO journal(id, character_id, date, ref_type, category,
                   amount, balance, first_party_id, second_party_id, description, reason,
                   context_id, context_id_type, tax)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                rows,
            )
        return res.expires

    def _sync_transactions(self, client: ESIClient, char_id: int) -> Optional[datetime]:
        res = history.wallet_transactions(client)
        expires = res.expires
        batch = res.data or []
        for _ in range(20):  # walk back at most 20 × 2500 rows
            new = self._insert_transactions(char_id, batch)
            if not batch or new < len(batch) or len(batch) < 2500:
                break
            oldest = min(t["transaction_id"] for t in batch)
            batch = history.wallet_transactions(client, from_id=oldest - 1).data or []
        return expires

    def _insert_transactions(self, char_id: int, batch: list[dict]) -> int:
        with self.db.connect() as conn:
            before = conn.total_changes
            conn.executemany(
                """INSERT OR IGNORE INTO transactions(transaction_id, character_id, date,
                   type_id, quantity, unit_price, client_id, location_id, is_buy,
                   is_personal, journal_ref_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(t["transaction_id"], char_id, t["date"], t["type_id"], t["quantity"],
                  t["unit_price"], t.get("client_id"), t.get("location_id"),
                  int(bool(t.get("is_buy"))), int(bool(t.get("is_personal"))),
                  t.get("journal_ref_id")) for t in batch],
            )
            return conn.total_changes - before

    def _sync_orders(self, client: ESIClient, char_id: int) -> Optional[datetime]:
        res = history.market_orders(client)
        with self.db.connect() as conn:
            conn.execute("DELETE FROM orders WHERE character_id = ?", (char_id,))
            conn.executemany(
                """INSERT OR REPLACE INTO orders(order_id, character_id, type_id, location_id,
                   region_id, price, volume_remain, volume_total, is_buy_order, issued,
                   duration, escrow) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(o["order_id"], char_id, o["type_id"], o.get("location_id"),
                  o.get("region_id"), o.get("price"), o.get("volume_remain"),
                  o.get("volume_total"), int(bool(o.get("is_buy_order"))), o.get("issued"),
                  o.get("duration"), o.get("escrow")) for o in res.data or []],
            )
        return res.expires

    def _sync_assets(self, client: ESIClient, char_id: int) -> Optional[datetime]:
        res = history.assets(client)
        with self.db.connect() as conn:
            conn.execute("DELETE FROM assets WHERE character_id = ?", (char_id,))
            conn.executemany(
                """INSERT OR REPLACE INTO assets(item_id, character_id, type_id, location_id,
                   location_type, location_flag, quantity, is_singleton, is_blueprint_copy)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [(a["item_id"], char_id, a["type_id"], a["location_id"],
                  a.get("location_type"), a.get("location_flag"), a.get("quantity", 1),
                  int(bool(a.get("is_singleton"))), int(bool(a.get("is_blueprint_copy"))))
                 for a in res.data or []],
            )
        return res.expires

    def _sync_mining(self, client: ESIClient, char_id: int) -> Optional[datetime]:
        res = history.mining_ledger(client)
        with self.db.connect() as conn:
            conn.executemany(
                """INSERT OR REPLACE INTO mining(character_id, date, solar_system_id,
                   type_id, quantity) VALUES (?, ?, ?, ?, ?)""",
                [(char_id, m["date"], m["solar_system_id"], m["type_id"], m["quantity"])
                 for m in res.data or []],
            )
        return res.expires

    def _sync_contracts(self, client: ESIClient, char_id: int) -> Optional[datetime]:
        res = history.contracts(client)
        cols = ("type", "status", "title", "issuer_id", "issuer_corporation_id", "assignee_id",
                "acceptor_id", "for_corporation", "availability", "date_issued",
                "date_accepted", "date_completed", "date_expired", "price", "reward",
                "collateral", "buyout", "volume", "start_location_id", "end_location_id")
        with self.db.connect() as conn:
            for c in res.data or []:
                values = [c.get(k) for k in cols]
                values[cols.index("for_corporation")] = int(bool(c.get("for_corporation")))
                conn.execute(
                    f"""INSERT INTO contracts(contract_id, character_id, {", ".join(cols)})
                        VALUES (?, ?, {", ".join("?" * len(cols))})
                        ON CONFLICT(contract_id) DO UPDATE SET
                        {", ".join(f"{k} = excluded.{k}" for k in cols)}""",
                    [c["contract_id"], char_id, *values])
        # Items never change: fetch once per contract (item exchanges and auctions).
        todo = self.db.query(
            """SELECT contract_id FROM contracts WHERE character_id = ? AND items_fetched = 0
               AND type IN ('item_exchange', 'auction') ORDER BY date_issued DESC LIMIT ?""",
            (char_id, ITEMS_PER_PASS))
        for row in todo:
            try:
                items = history.contract_items(client, row["contract_id"]).data or []
            except ESIError as e:
                if e.status_code not in (403, 404):
                    raise
                items = []  # deleted or not visible any more
            with self.db.connect() as conn:
                conn.executemany(
                    """INSERT OR REPLACE INTO contract_items(contract_id, record_id, type_id,
                       quantity, is_included, is_singleton) VALUES (?, ?, ?, ?, ?, ?)""",
                    [(row["contract_id"], i["record_id"], i["type_id"], i["quantity"],
                      int(bool(i.get("is_included"))), int(bool(i.get("is_singleton"))))
                     for i in items])
                conn.execute("UPDATE contracts SET items_fetched = 1 WHERE contract_id = ?",
                             (row["contract_id"],))
        return res.expires

    def _update_assets_value(self, char_id: int) -> None:
        value = self.db.scalar(
            """SELECT SUM(a.quantity * COALESCE(p.price, 0))
               FROM assets a LEFT JOIN est_prices p ON p.type_id = a.type_id
               WHERE a.character_id = ? AND a.is_blueprint_copy = 0""",
            (char_id,), default=0.0)
        today = utcnow().strftime("%Y-%m-%d")
        with self.db.connect() as conn:
            conn.execute(
                """INSERT INTO snapshots(character_id, date, assets_value) VALUES (?, ?, ?)
                   ON CONFLICT(character_id, date) DO UPDATE SET
                     assets_value = excluded.assets_value""",
                (char_id, today, value),
            )

    # ── names ───────────────────────────────────────────────────

    def _resolve_names(self, config: AppConfig, public: ESIClient, tokens: dict) -> None:
        """Look up names for new type/location/corporation ids (cached forever)."""
        missing = [r[0] for r in self.db.query(
            f"""SELECT DISTINCT id FROM (
                 SELECT type_id AS id FROM assets UNION SELECT type_id FROM transactions
                 UNION SELECT type_id FROM orders UNION SELECT type_id FROM mining
                 UNION SELECT solar_system_id FROM mining
                 UNION SELECT location_id FROM orders UNION SELECT location_id FROM transactions
                 UNION SELECT location_id FROM assets
                   WHERE location_id NOT IN (SELECT item_id FROM assets)
                 UNION SELECT corporation_id FROM characters
                 UNION SELECT alliance_id FROM characters
                 UNION SELECT type_id FROM contract_items
                 UNION SELECT type_id FROM blueprints
                 UNION SELECT location_id FROM blueprints
                   WHERE location_id NOT IN (SELECT item_id FROM assets)
                 UNION SELECT issuer_id FROM contracts UNION SELECT acceptor_id FROM contracts
                 UNION SELECT assignee_id FROM contracts
                 UNION SELECT start_location_id FROM contracts
                 UNION SELECT end_location_id FROM contracts
                 UNION SELECT first_party_id FROM journal WHERE NOT (first_party_id {NPC_IDS})
                 UNION SELECT second_party_id FROM journal WHERE NOT (second_party_id {NPC_IDS})
                 UNION SELECT client_id FROM transactions WHERE NOT (client_id {NPC_IDS})
                 UNION SELECT character_id FROM own_characters
                 UNION SELECT product_type_id FROM industry_jobs
                 UNION SELECT blueprint_type_id FROM industry_jobs
                 UNION SELECT facility_id FROM industry_jobs
               ) WHERE id IS NOT NULL AND id NOT IN (SELECT id FROM names)""")]
        self._store_names(config, public, tokens, missing)
        self._refresh_affiliations(public, tokens)
        self._refresh_counterparty_affiliations(public)
        extra = [r[0] for r in self.db.query(
            """SELECT DISTINCT id FROM (SELECT corporation_id AS id FROM affiliations
                 UNION SELECT alliance_id FROM affiliations)
               WHERE id IS NOT NULL AND id NOT IN (SELECT id FROM names)""")]
        self._store_names(config, public, tokens, extra)

    def _store_names(self, config: AppConfig, public: ESIClient, tokens: dict,
                     missing: list[int]) -> None:
        structures = [i for i in missing if is_structure(i)]
        plain = [i for i in missing if not is_structure(i) and i < 2_147_483_647]
        rows: list[tuple] = []
        if plain:
            try:
                for n in universe.resolve_names(public, plain):
                    rows.append((n["id"], n["name"], n.get("category"), None))
            except ESIError as e:  # one bad id fails the whole batch: fall back one by one
                log.info("bulk name lookup failed (%s), retrying individually", e)
                for i in plain:
                    try:
                        for n in universe.resolve_names(public, [i]):
                            rows.append((n["id"], n["name"], n.get("category"), None))
                    except ESIError:
                        rows.append((i, f"#{i}", "unknown", None))
        for sid in structures:
            rows.append(self._structure_name(config, sid, tokens))
        if rows:
            with self.db.connect() as conn:
                conn.executemany(
                    "INSERT OR REPLACE INTO names(id, name, category, system_id) "
                    "VALUES (?, ?, ?, ?)", rows)

    def _refresh_counterparty_affiliations(self, public: ESIClient, limit: int = 5000) -> None:
        """Corporation and alliance of the players you trade with (weekly)."""
        cutoff = iso(utcnow() - timedelta(seconds=AFFILIATION_MAX_AGE))
        ids = [r[0] for r in self.db.query(
            f"""SELECT n.id FROM names n LEFT JOIN affiliations a ON a.character_id = n.id
               WHERE n.category = 'character' AND NOT (n.id {NPC_IDS})
                 AND n.id NOT IN (SELECT character_id FROM characters)
                 AND (a.updated_at IS NULL OR a.updated_at < ?)
                 AND n.id IN (SELECT first_party_id FROM journal
                              UNION SELECT second_party_id FROM journal
                              UNION SELECT client_id FROM transactions)
               LIMIT ?""", (cutoff, limit))]
        rows: list[tuple] = []
        now = iso(utcnow())
        for i in range(0, len(ids), 1000):
            chunk = ids[i:i + 1000]
            try:
                found = esi_characters.get_affiliations(public, chunk)
            except ESIError as e:  # e.g. a deleted character in the chunk
                log.info("affiliation lookup failed for %d ids: %s", len(chunk), e)
                continue
            rows += [(a["character_id"], a.get("corporation_id"), a.get("alliance_id"), now)
                     for a in found]
        if rows:
            with self.db.connect() as conn:
                conn.executemany("INSERT OR REPLACE INTO affiliations VALUES (?, ?, ?, ?)", rows)

    def _structure_name(self, config: AppConfig, structure_id: int, tokens: dict) -> tuple:
        owners = [r[0] for r in self.db.query(
            """SELECT DISTINCT character_id FROM assets WHERE location_id = ?
               UNION SELECT DISTINCT character_id FROM orders WHERE location_id = ?""",
            (structure_id, structure_id))]
        candidates = owners + [c for c in tokens if c not in owners]
        for char_id in candidates[:3]:
            token = tokens.get(char_id)
            if token is None or SCOPE_STRUCTURES not in token.scopes:
                continue
            try:
                res = history.structure(self.client_factory(config, char_id), structure_id)
                return (structure_id, res.data["name"], "structure",
                        res.data.get("solar_system_id"))
            except Exception:  # noqa: BLE001 - no docking access: try another character
                continue
        return (structure_id, f"Struttura #{structure_id}", "structure", None)

    def _refresh_affiliations(self, public: ESIClient, tokens: dict) -> None:
        stale = self.db.query(
            "SELECT character_id FROM characters WHERE corporation_id IS NULL")
        for row in stale:
            try:
                info = history.character_public(public, row["character_id"]).data or {}
            except Exception:  # noqa: BLE001
                continue
            with self.db.connect() as conn:
                conn.execute(
                    "UPDATE characters SET corporation_id = ?, alliance_id = ? "
                    "WHERE character_id = ?",
                    (info.get("corporation_id"), info.get("alliance_id"), row["character_id"]))

