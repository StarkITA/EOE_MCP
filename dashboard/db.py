"""SQLite storage for the dashboard (history of journal, transactions, snapshots).

ESI only returns the last ~30 days of wallet journal and mining ledger, so
everything synced is kept here and grows into a long-term history.
"""

from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS characters (
    character_id     INTEGER PRIMARY KEY,
    name             TEXT NOT NULL,
    corporation_id   INTEGER,
    alliance_id      INTEGER,
    updated_at       TEXT
);

CREATE TABLE IF NOT EXISTS journal (
    id               INTEGER NOT NULL,
    character_id     INTEGER NOT NULL,
    date             TEXT NOT NULL,           -- ISO 8601 UTC
    ref_type         TEXT NOT NULL,
    category         TEXT NOT NULL,
    amount           REAL NOT NULL DEFAULT 0,
    balance          REAL,
    first_party_id   INTEGER,
    second_party_id  INTEGER,
    description      TEXT,
    reason           TEXT,
    context_id       INTEGER,
    context_id_type  TEXT,
    tax              REAL,
    PRIMARY KEY (character_id, id)
);
CREATE INDEX IF NOT EXISTS journal_date ON journal(date);

CREATE TABLE IF NOT EXISTS transactions (
    transaction_id   INTEGER NOT NULL,
    character_id     INTEGER NOT NULL,
    date             TEXT NOT NULL,
    type_id          INTEGER NOT NULL,
    quantity         INTEGER NOT NULL,
    unit_price       REAL NOT NULL,
    client_id        INTEGER,
    location_id      INTEGER,
    is_buy           INTEGER NOT NULL,
    is_personal      INTEGER,
    journal_ref_id   INTEGER,
    PRIMARY KEY (character_id, transaction_id)
);
CREATE INDEX IF NOT EXISTS transactions_date ON transactions(date);

CREATE TABLE IF NOT EXISTS assets (
    item_id          INTEGER PRIMARY KEY,
    character_id     INTEGER NOT NULL,
    type_id          INTEGER NOT NULL,
    location_id      INTEGER NOT NULL,
    location_type    TEXT,
    location_flag    TEXT,
    quantity         INTEGER NOT NULL,
    is_singleton     INTEGER,
    is_blueprint_copy INTEGER
);
CREATE INDEX IF NOT EXISTS assets_char ON assets(character_id);

CREATE TABLE IF NOT EXISTS orders (
    order_id         INTEGER PRIMARY KEY,
    character_id     INTEGER NOT NULL,
    type_id          INTEGER NOT NULL,
    location_id      INTEGER,
    region_id        INTEGER,
    price            REAL,
    volume_remain    INTEGER,
    volume_total     INTEGER,
    is_buy_order     INTEGER,
    issued           TEXT,
    duration         INTEGER,
    escrow           REAL
);

CREATE TABLE IF NOT EXISTS mining (
    character_id     INTEGER NOT NULL,
    date             TEXT NOT NULL,           -- YYYY-MM-DD
    solar_system_id  INTEGER NOT NULL,
    type_id          INTEGER NOT NULL,
    quantity         INTEGER NOT NULL,
    PRIMARY KEY (character_id, date, solar_system_id, type_id)
);

CREATE TABLE IF NOT EXISTS contracts (
    contract_id      INTEGER PRIMARY KEY,
    character_id     INTEGER NOT NULL,        -- character whose list returned it
    type             TEXT,                    -- item_exchange, auction, courier, loan
    status           TEXT,
    title            TEXT,
    issuer_id        INTEGER,
    issuer_corporation_id INTEGER,
    assignee_id      INTEGER,
    acceptor_id      INTEGER,
    for_corporation  INTEGER,
    availability     TEXT,
    date_issued      TEXT,
    date_accepted    TEXT,
    date_completed   TEXT,
    date_expired     TEXT,
    price            REAL,
    reward           REAL,
    collateral       REAL,
    buyout           REAL,
    volume           REAL,
    start_location_id INTEGER,
    end_location_id  INTEGER,
    items_fetched    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS contract_items (
    contract_id      INTEGER NOT NULL,
    record_id        INTEGER NOT NULL,
    type_id          INTEGER NOT NULL,
    quantity         INTEGER NOT NULL,
    is_included      INTEGER NOT NULL,        -- 1: given by issuer, 0: asked from acceptor
    is_singleton     INTEGER,
    PRIMARY KEY (contract_id, record_id)
);

CREATE INDEX IF NOT EXISTS journal_context ON journal(context_id_type, context_id);

-- Skills of each character (active level: alpha clones may train above it).
CREATE TABLE IF NOT EXISTS char_skills (
    character_id     INTEGER NOT NULL,
    skill_id         INTEGER NOT NULL,
    level            INTEGER NOT NULL,
    PRIMARY KEY (character_id, skill_id)
);

CREATE TABLE IF NOT EXISTS blueprints (
    item_id          INTEGER PRIMARY KEY,
    character_id     INTEGER NOT NULL,
    type_id          INTEGER NOT NULL,
    location_id      INTEGER,
    location_flag    TEXT,
    quantity         INTEGER NOT NULL,        -- -1 BPO, -2 BPC, >0 stack of BPOs
    me               INTEGER,
    te               INTEGER,
    runs             INTEGER                  -- -1 for BPOs
);
CREATE INDEX IF NOT EXISTS blueprints_type ON blueprints(type_id);

CREATE TABLE IF NOT EXISTS solar_systems (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS solar_systems_name ON solar_systems(name COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS cost_indices (
    solar_system_id  INTEGER NOT NULL,
    activity         TEXT NOT NULL,
    cost_index       REAL NOT NULL,
    PRIMARY KEY (solar_system_id, activity)
);

CREATE TABLE IF NOT EXISTS projects (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    name             TEXT NOT NULL,
    manufacturing_facility TEXT,              -- facility profile name (facilities.json)
    reaction_facility TEXT,
    build_components INTEGER NOT NULL DEFAULT 1,
    build_reactions  INTEGER NOT NULL DEFAULT 0,
    notes            TEXT,
    created_at       TEXT
);

CREATE TABLE IF NOT EXISTS project_items (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id       INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    type_id          INTEGER NOT NULL,
    quantity         INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS project_nodes (     -- per-component choices in a project
    project_id       INTEGER NOT NULL,
    type_id          INTEGER NOT NULL,
    build            INTEGER,                 -- 1 build, 0 buy, NULL project default
    me               INTEGER,
    te               INTEGER,
    facility         TEXT,                    -- facility profile name, NULL = automatic
    bpc_isk_run      REAL,
    price            REAL,                    -- unit price override
    batch_runs       INTEGER,                 -- runs per job/BPC, NULL = one job (capped at max)
    PRIMARY KEY (project_id, type_id)
);

-- Personal industry jobs from ESI (include_completed=true). ESI forgets
-- completed jobs after about 90 days: rows stay here as the cost history.
CREATE TABLE IF NOT EXISTS industry_jobs (
    job_id           INTEGER PRIMARY KEY,
    character_id     INTEGER NOT NULL,        -- character whose list returned it
    installer_id     INTEGER,
    activity_id      INTEGER NOT NULL,        -- 1 manufacturing, 9/11 reaction, 3/4 research, 5 copy, 8 invention
    blueprint_id     INTEGER,
    blueprint_type_id INTEGER,
    product_type_id  INTEGER,
    runs             INTEGER,
    licensed_runs    INTEGER,
    successful_runs  INTEGER,
    cost             REAL,                    -- install cost charged by ESI
    status           TEXT,                    -- active, paused, ready, delivered, cancelled, reverted
    facility_id      INTEGER,
    station_id       INTEGER,
    output_location_id INTEGER,
    start_date       TEXT,
    end_date         TEXT,
    completed_date   TEXT,
    probability      REAL
);
CREATE INDEX IF NOT EXISTS industry_jobs_product ON industry_jobs(product_type_id);
CREATE INDEX IF NOT EXISTS industry_jobs_start ON industry_jobs(start_date);

-- Real costs of a project (Costi reali): what was actually spent, linked to
-- jobs, market buys, contracts or typed by hand. kind: acquisition | build.
CREATE TABLE IF NOT EXISTS project_costs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id       INTEGER NOT NULL,
    kind             TEXT NOT NULL,
    source           TEXT NOT NULL,           -- job | market | contract | manual
    ref_id           INTEGER,                 -- job_id, transaction_id or contract_id
    ref_char         INTEGER,                 -- character of a market transaction
    type_id          INTEGER,
    quantity         INTEGER,                 -- units, or runs for a job
    amount           REAL NOT NULL,           -- ISK spent
    date             TEXT,
    note             TEXT,
    auto             INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS project_costs_project ON project_costs(project_id);
CREATE INDEX IF NOT EXISTS project_costs_ref ON project_costs(source, ref_id);

-- Jobs or purchases taken out of a project: never linked to it again by itself.
CREATE TABLE IF NOT EXISTS project_cost_dismissed (
    project_id       INTEGER NOT NULL,
    source           TEXT NOT NULL,
    ref_id           INTEGER NOT NULL,
    PRIMARY KEY (project_id, source, ref_id)
);

CREATE TABLE IF NOT EXISTS snapshots (
    character_id     INTEGER NOT NULL,
    date             TEXT NOT NULL,           -- YYYY-MM-DD, last value of the day
    wallet           REAL,
    assets_value     REAL,
    PRIMARY KEY (character_id, date)
);

CREATE TABLE IF NOT EXISTS prices (
    type_id          INTEGER PRIMARY KEY,
    average_price    REAL,
    adjusted_price   REAL
);

-- Janice appraisal prices (janice.e-351.com), used for estimates when the
-- price source setting is "janice". Cleared when the Janice market changes.
CREATE TABLE IF NOT EXISTS janice_prices (
    type_id          INTEGER PRIMARY KEY,
    buy_immediate    REAL,
    sell_immediate   REAL,
    split_immediate  REAL,
    buy_top5         REAL,
    sell_top5        REAL,
    split_top5       REAL,
    updated          TEXT NOT NULL
);

-- Dashboard settings edited on the Impostazioni page (key -> value).
CREATE TABLE IF NOT EXISTS app_settings (
    key              TEXT PRIMARY KEY,
    value            TEXT
);

CREATE TABLE IF NOT EXISTS names (
    id               INTEGER PRIMARY KEY,
    name             TEXT NOT NULL,
    category         TEXT,
    system_id        INTEGER
);

CREATE TABLE IF NOT EXISTS own_characters (  -- your characters with imported history
    character_id     INTEGER PRIMARY KEY,     -- (RIFT), linked or not yet: their rows
    name             TEXT,                    -- stay hidden until linked, but ISK moved
    source           TEXT                     -- to/from them is never income or expense
);

CREATE TABLE IF NOT EXISTS affiliations (   -- corporation of other players (counterparties)
    character_id     INTEGER PRIMARY KEY,
    corporation_id   INTEGER,
    alliance_id      INTEGER,
    updated_at       TEXT
);

CREATE TABLE IF NOT EXISTS sync_state (
    character_id     INTEGER NOT NULL,        -- 0 for global datasets
    dataset          TEXT NOT NULL,
    last_ok          TEXT,
    next_due         TEXT,
    last_error       TEXT,
    PRIMARY KEY (character_id, dataset)
);
"""


JANICE_COLUMNS = ("buy_immediate", "sell_immediate", "split_immediate",
                  "buy_top5", "sell_top5", "split_top5")

# Columns added after a table first shipped: (table, column, declaration).
MIGRATIONS = [
    ("project_nodes", "batch_runs", "INTEGER"),
    ("project_nodes", "source", "TEXT"),
    ("projects", "price_side", "TEXT"),
    ("projects", "started_at", "TEXT"),          # Costi reali: tracking starts here
    ("projects", "closed_at", "TEXT"),           # main products delivered
    ("projects", "reopened", "INTEGER"),         # 1: reopened by hand, no auto close
    ("projects", "estimate_at_start", "REAL"),   # build cost estimated when started
    ("projects", "transport_isk_m3", "REAL"),    # optional hauling cost
    ("projects", "built_types", "TEXT"),         # JSON product ids built (last plan)
]


class Database:
    """Thin wrapper: one connection per thread, schema created on open."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        self._local = threading.local()
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            for table, column, decl in MIGRATIONS:
                cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
                if column not in cols:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            # history imported from RIFT before its context types were mapped to ESI's
            for rift, esi in (("Contract", "contract_id"),
                              ("MarketTransaction", "market_transaction_id")):
                conn.execute("UPDATE journal SET context_id_type = ? WHERE context_id_type = ?",
                             (esi, rift))
            row = conn.execute("SELECT value FROM app_settings WHERE key = 'price_view'").fetchone()
            self._create_price_view(conn, row[0] if row else "")

    @staticmethod
    def _create_price_view(conn: sqlite3.Connection, column: str) -> None:
        """est_prices(type_id, price): the price every estimate uses.

        column = "" for ESI (CCP average price, else adjusted price), or a
        janice_prices column; Janice falls back to ESI where it has no price.
        """
        conn.execute("DROP VIEW IF EXISTS est_prices")
        if column in JANICE_COLUMNS:
            conn.execute(f"""CREATE VIEW est_prices AS
                SELECT p.type_id AS type_id,
                       COALESCE(NULLIF(j.{column}, 0), p.average_price, p.adjusted_price, 0) AS price
                FROM prices p LEFT JOIN janice_prices j ON j.type_id = p.type_id
                UNION ALL
                SELECT j.type_id, j.{column} FROM janice_prices j
                WHERE j.type_id NOT IN (SELECT type_id FROM prices) AND j.{column} > 0""")
        else:
            conn.execute("""CREATE VIEW est_prices AS
                SELECT type_id, COALESCE(average_price, adjusted_price, 0) AS price FROM prices""")

    def set_price_view(self, column: str) -> None:
        with self.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES ('price_view', ?)",
                         (column,))
            self._create_price_view(conn, column)

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=30, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 30000")
            self._local.conn = conn
        return conn

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Connection inside a transaction (commit on success, rollback on error)."""
        conn = self._conn()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    def query(self, sql: str, params: tuple | dict = ()) -> list[sqlite3.Row]:
        return self._conn().execute(sql, params).fetchall()

    def one(self, sql: str, params: tuple | dict = ()) -> sqlite3.Row | None:
        return self._conn().execute(sql, params).fetchone()

    def scalar(self, sql: str, params: tuple | dict = (), default=None):
        row = self.one(sql, params)
        if row is None or row[0] is None:
            return default
        return row[0]
