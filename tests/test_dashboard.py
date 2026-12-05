"""Dashboard: sync into SQLite, aggregations, SSO login rules and pages."""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse

import pytest
from starlette.testclient import TestClient

from eve_esi.auth import EVEAuth, TokenData, TokenStore
from eve_esi.client import ESIClient, ESIError
from eve_esi.config import AppConfig, SSOConfig, TokenStorageConfig

from dashboard import queries
from dashboard.app import create_app
from dashboard.db import Database
from dashboard.settings import DashboardSettings
from dashboard.sync import Syncer

MAIN, ALT, STRANGER = 9001, 9002, 9999
NOW = datetime.now(timezone.utc)
MONTH = NOW.strftime("%Y-%m")
SCOPES = [
    "esi-contracts.read_character_contracts.v1",
    "esi-wallet.read_character_wallet.v1", "esi-assets.read_assets.v1",
    "esi-markets.read_character_orders.v1", "esi-industry.read_character_mining.v1",
    "esi-universe.read_structures.v1", "esi-characters.read_blueprints.v1",
    "esi-skills.read_skills.v1", "esi-industry.read_character_jobs.v1",
]


def ts(hours_ago: float) -> str:
    # Stay inside the current month so monthly totals are predictable.
    start = NOW.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    dt = max(NOW - timedelta(hours=hours_ago), start + timedelta(minutes=1))
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


JOURNAL = {
    MAIN: [
        {"id": 1, "date": ts(1), "ref_type": "bounty_prizes", "amount": 30_000_000.0,
         "balance": 1e9, "first_party_id": 1000125, "second_party_id": MAIN},
        {"id": 2, "date": ts(1.5), "ref_type": "market_transaction", "amount": 100_000_000.0,
         "first_party_id": 123, "second_party_id": MAIN},
        {"id": 3, "date": ts(1.6), "ref_type": "transaction_tax", "amount": -4_000_000.0},
        {"id": 4, "date": ts(2), "ref_type": "market_escrow", "amount": 50_000_000.0},
        {"id": 5, "date": ts(3), "ref_type": "player_donation", "amount": -20_000_000.0,
         "first_party_id": MAIN, "second_party_id": ALT},
        {"id": 6, "date": ts(4), "ref_type": "contract_price", "amount": 75_000_000.0,
         "first_party_id": 2112000001, "second_party_id": MAIN,
         "context_id": 555, "context_id_type": "contract_id"},
        {"id": 7, "date": ts(4), "ref_type": "contract_brokers_fee", "amount": -1_000_000.0,
         "first_party_id": MAIN, "second_party_id": 1000132,
         "context_id": 555, "context_id_type": "contract_id"},
        {"id": 8, "date": ts(4), "ref_type": "contract_deposit", "amount": -5_000_000.0,
         "context_id": 556, "context_id_type": "contract_id"},
    ],
    ALT: [
        {"id": 11, "date": ts(3), "ref_type": "player_donation", "amount": 20_000_000.0,
         "first_party_id": MAIN, "second_party_id": ALT},
        {"id": 12, "date": ts(5), "ref_type": "bounty_prizes", "amount": 10_000_000.0,
         "first_party_id": 1000125, "second_party_id": ALT},
    ],
}


class FakeClient(ESIClient):
    """Answers ESI calls from fixtures; records paths."""

    calls: list[str] = []

    def get_with_headers(self, path, authenticated=True, params=None):
        FakeClient.calls.append(path)
        exp = {"Expires": (NOW + timedelta(minutes=5)).strftime("%a, %d %b %Y %H:%M:%S GMT")}
        cid = self._character_id
        if path == "/markets/prices/":
            return [{"type_id": 34, "average_price": 5.0, "adjusted_price": 4.0},
                    {"type_id": 1230, "average_price": 20.0}], exp
        if path.endswith("/wallet/"):
            return {MAIN: 1_000_000_000.0, ALT: 50_000_000.0}[cid], exp
        if path.endswith("/wallet/transactions/"):
            if cid == MAIN:
                return [{"transaction_id": 77, "date": ts(1.5), "type_id": 34, "quantity": 1000,
                         "unit_price": 100_000.0, "location_id": 60003760, "is_buy": False,
                         "is_personal": True, "journal_ref_id": 2, "client_id": 123}], exp
            return [], exp
        if path.endswith("/orders/"):
            return [], exp
        if path.endswith("/skills/"):
            cid = int(path.split("/")[2])
            return {"skills": [{"skill_id": 3380, "active_skill_level": 5 if cid == MAIN else 2,
                                "trained_skill_level": 5}], "total_sp": 1000}, exp
        if path.endswith("/industry/jobs/"):
            assert params == {"include_completed": "true"}
            if cid == MAIN:
                return [{"job_id": 7001, "installer_id": MAIN, "activity_id": 1,
                         "blueprint_id": 900, "blueprint_type_id": 691, "product_type_id": 587,
                         "runs": 5, "cost": 1_200_000.0, "status": "active",
                         "facility_id": 60003760, "start_date": ts(3), "end_date": ts(1)},
                        {"job_id": 7002, "installer_id": MAIN, "activity_id": 4,
                         "blueprint_id": 900, "blueprint_type_id": 691, "runs": 1,
                         "cost": 50_000.0, "status": "delivered", "facility_id": 60003760,
                         "start_date": ts(6), "end_date": ts(5), "completed_date": ts(4)}], exp
            return [], exp
        if path.endswith("/contracts/555/items/"):
            return [{"record_id": 1, "type_id": 34, "quantity": 2_000_000, "is_included": True},
                    {"record_id": 2, "type_id": 1230, "quantity": 10, "is_included": False}], exp
        if path == "/universe/systems/":
            return [30000142, 30004345], exp
        if path == "/industry/systems/":
            return [{"solar_system_id": 30004345, "cost_indices": [
                {"activity": "manufacturing", "cost_index": 0.05},
                {"activity": "reaction", "cost_index": 0.02}]}], exp
        if path.startswith("/universe/structures/"):
            raise ESIError(403, "Forbidden")
        if path.startswith("/characters/") and path.count("/") == 3:
            return {"corporation_id": 98000001}, exp
        raise AssertionError(f"unexpected GET {path}")

    def get_paginated_with_headers(self, path, authenticated=True, params=None):
        FakeClient.calls.append(path)
        cid = self._character_id
        if path.endswith("/wallet/journal/"):
            return JOURNAL[cid], {}
        if path.endswith("/assets/"):
            if cid == MAIN:
                return [{"item_id": 500, "type_id": 34, "location_id": 60003760,
                         "location_type": "station", "location_flag": "Hangar",
                         "quantity": 1_000_000, "is_singleton": False}], {}
            return [], {}
        if path.endswith("/contracts/"):
            if cid == MAIN:
                return [{"contract_id": 555, "type": "item_exchange", "status": "finished",
                         "title": "Trit sale", "issuer_id": MAIN, "acceptor_id": 2112000001,
                         "assignee_id": 0, "date_issued": ts(6), "date_completed": ts(4),
                         "price": 75_000_000.0, "for_corporation": False}], {}
            return [], {}
        if path.endswith("/blueprints/"):
            if cid == MAIN:
                return [{"item_id": 900, "type_id": 691, "location_id": 500,
                         "location_flag": "Hangar", "quantity": -1,
                         "material_efficiency": 10, "time_efficiency": 20, "runs": -1}], {}
            return [], {}
        if path.endswith("/mining/"):
            if cid == ALT:
                return [{"date": NOW.strftime("%Y-%m-%d"), "solar_system_id": 30000142,
                         "type_id": 1230, "quantity": 100_000}], {}
            return [], {}
        raise AssertionError(f"unexpected paginated GET {path}")

    def post(self, path, json_data=None, authenticated=True):
        if path == "/characters/affiliation/":
            assert all(i >= 90_000_000 for i in json_data)  # only real characters
            return [{"character_id": i, "corporation_id": 98000001} for i in json_data]
        assert path == "/universe/names/"
        known = {34: ("Tritanium", "inventory_type"), 1230: ("Veldspar", "inventory_type"),
                 60003760: ("Jita IV - Moon 4 - Caldari Navy Assembly Plant", "station"),
                 30000142: ("Jita", "solar_system"), 30004345: ("5LJ-MD", "solar_system"),
                 98000001: ("Test Corp", "corporation"),
                 2112000001: ("Buyer Person", "character")}
        return [{"id": i, "name": known[i][0], "category": known[i][1]}
                for i in json_data if i in known]


def make_token(cid: int, name: str, scopes=SCOPES) -> TokenData:
    return TokenData(character_id=cid, character_name=name, access_token="a",
                     refresh_token="r", expires_at=time.time() + 3600, scopes=list(scopes))


@pytest.fixture
def env(tmp_path):
    tokens_path = tmp_path / "tokens.json"
    store = TokenStore(str(tokens_path))
    store.save_token(make_token(MAIN, "Main Pilot"))
    store.save_token(make_token(ALT, "Alt Pilot"))
    config = AppConfig(eve_sso=SSOConfig(client_id="cid", scopes=SCOPES,
                                         callback_url="https://mcp.example/callback"),
                       token_storage=TokenStorageConfig(path=str(tokens_path)))
    db = Database(tmp_path / "dashboard.db")
    syncer = Syncer(db, lambda: config, client_factory=FakeClient)
    return {"config": config, "db": db, "syncer": syncer, "tmp": tmp_path,
            "store_path": str(tokens_path)}


def test_sync_and_income_rules(env):
    db, syncer = env["db"], env["syncer"]
    syncer.run_once()

    assert {r["name"] for r in db.query("SELECT name FROM characters")} == {"Main Pilot", "Alt Pilot"}
    assert db.scalar("SELECT COUNT(*) FROM journal") == 10
    assert db.scalar("SELECT name FROM names WHERE id = 34") == "Tritanium"

    ov = queries.overview(db, MONTH)
    # bounty 30M + 10M, market sale 100M, mining 100k * 20 = 2M.
    # Escrow refund and the MAIN -> ALT donation are not income.
    assert ov["total"].total == pytest.approx(217_000_000)
    assert {s.key: s.value for s in ov["by_source"]} == pytest.approx(
        {"Ratting": 40e6, "Mercato": 100e6, "Mining": 2e6, "Contratti": 75e6})
    # tax + contract broker fee; donation is internal, contract deposit is neutral
    assert ov["expenses"] == pytest.approx(5_000_000)

    cv = queries.contract_view(db, MONTH)
    assert cv["count"] == 1 and cv["income"] == pytest.approx(75e6)
    g = cv["contracts"][0]
    assert g["contract_id"] == 555 and g["net"] == pytest.approx(74e6)
    assert g["contract"]["counterparty"] == "Buyer Person"
    assert [i["type_name"] for i in g["items_given"]] == ["Tritanium"]
    assert [i["type_name"] for i in g["items_asked"]] == ["Veldspar"]
    assert ov["best_hour"].category == "Mercato"

    wealth = queries.wealth_now(db)
    assert wealth[MAIN]["wallet"] == 1e9
    assert wealth[MAIN]["assets"] == pytest.approx(5_000_000)  # 1M Tritanium * 5

    m = queries.market_summary(db, MONTH)
    assert m["sold"] == pytest.approx(100_000_000)
    assert m["top_sold"][0]["name"] == "Tritanium"

    a = queries.asset_view(db, search="trit")
    assert a["by_location"][0]["name"].startswith("Jita IV")
    assert len(a["search"]) == 1


def test_sync_respects_expiry_and_trigger(env):
    syncer = env["syncer"]
    syncer.run_once()
    FakeClient.calls.clear()
    syncer.run_once()
    assert FakeClient.calls == []  # everything cached
    syncer.trigger(MAIN)
    syncer.run_once()
    assert any(f"/characters/{MAIN}/wallet/" in c for c in FakeClient.calls)
    assert not any(f"/characters/{ALT}/" in c for c in FakeClient.calls)


def test_missing_scope_is_reported(env, tmp_path):
    TokenStore(env["store_path"]).save_token(
        make_token(ALT, "Alt Pilot", scopes=[s for s in SCOPES if "mining" not in s]))
    env["syncer"].run_once()
    row = env["db"].one("SELECT last_error FROM sync_state WHERE character_id=? AND "
                        "dataset='mining'", (ALT,))
    assert "esi-industry.read_character_mining.v1" in row["last_error"]


# ── web app ─────────────────────────────────────────────────────

@pytest.fixture(params=[False, True], ids=["mcp-callback", "own-callback"])
def web(env, monkeypatch, request):
    settings = DashboardSettings(public_url="https://dash.example", db_path=str(env["tmp"] / "x.db"),
                                 secret="s" * 32, sync_enabled=False, setup_key="setup",
                                 own_callback=request.param)
    app = create_app(settings, load_config=lambda: env["config"], db=env["db"],
                     syncer=env["syncer"])
    env["syncer"].run_once()

    exchanged: dict = {}

    def fake_exchange(self, code, verifier, save=True):
        token = exchanged[code]
        if save:
            self.token_store.save_token(token)
        return token

    monkeypatch.setattr(EVEAuth, "_exchange_code", fake_exchange)
    client = TestClient(app, base_url="https://dash.example")
    client.expected_redirect = ("https://dash.example/auth/callback" if request.param
                                else "https://mcp.example/callback")
    return client, exchanged


def sso(client, exchanged, token, start="/login"):
    r = client.post(start, follow_redirects=False)
    assert r.status_code == 303, r.text
    q = parse_qs(urlparse(r.headers["location"]).query)
    assert q["redirect_uri"] == [client.expected_redirect]
    assert q["state"][0].startswith("dash-")
    code = f"code-{token.character_id}"
    exchanged[code] = token
    return client.get(f"/auth/callback?code={code}&state={q['state'][0]}", follow_redirects=False)


def test_pages_require_login(web):
    client, _ = web
    for path in ("/", "/finanze", "/mercato", "/contratti", "/asset", "/personaggi"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"


def test_stranger_cannot_log_in_and_is_not_stored(web, env):
    client, exchanged = web
    r = sso(client, exchanged, make_token(STRANGER, "Stranger"))
    assert r.status_code == 403
    assert STRANGER not in TokenStore(env["store_path"]).get_all()


def test_login_pages_and_add_character(web, env):
    client, exchanged = web
    r = sso(client, exchanged, make_token(MAIN, "Main Pilot"))
    assert r.status_code == 303 and r.headers["location"] == "/"
    for path in ("/", "/?tab=Ratting", "/finanze", f"/finanze?cat=Mercato&char={MAIN}",
                 "/mercato", "/contratti", "/asset?q=trit", "/personaggi"):
        page = client.get(path)
        assert page.status_code == 200, path
    assert "217.00 M ISK" in client.get("/").text
    page = client.get("/contratti").text
    assert "Trit sale" in page and "Buyer Person" in page and "Tritanium" in page
    assert "Per personaggio" in page and "Netto giornaliero" in page
    assert "Tritanium" in client.get("/asset?q=trit").text

    r = sso(client, exchanged, make_token(STRANGER, "New Alt"), start="/personaggi/aggiungi")
    assert r.status_code == 303 and r.headers["location"].startswith("/personaggi?added=")
    assert STRANGER in TokenStore(env["store_path"]).get_all()


def test_cross_origin_post_refused(web):
    client, exchanged = web
    sso(client, exchanged, make_token(MAIN, "Main Pilot"))
    r = client.post("/sync", headers={"origin": "https://evil.example"}, follow_redirects=False)
    assert r.status_code == 403


def test_setup_mode_needs_key(env, monkeypatch, tmp_path):
    empty = tmp_path / "empty" / "tokens.json"  # own folder: accounts.db sits next to it
    config = AppConfig(eve_sso=SSOConfig(client_id="cid", scopes=SCOPES),
                       token_storage=TokenStorageConfig(path=str(empty)))
    settings = DashboardSettings(public_url="https://dash.example", secret="s" * 32,
                                 sync_enabled=False, setup_key="setup")
    app = create_app(settings, load_config=lambda: config, db=env["db"],
                     syncer=Syncer(env["db"], lambda: config, client_factory=FakeClient))
    client = TestClient(app, base_url="https://dash.example")
    assert "Chiave di setup" in client.get("/login").text
    assert client.post("/login", data={"key": "nope"}, follow_redirects=False).status_code == 401
    r = client.post("/login", data={"key": "setup"}, follow_redirects=False)
    assert r.status_code == 303 and "login.eveonline.com" in r.headers["location"]


def test_settings_add_scheme(monkeypatch, tmp_path):
    monkeypatch.setenv("EVE_DASHBOARD_PUBLIC_URL", "eve-dash.example.com")
    monkeypatch.setenv("EVE_DASHBOARD_DB", str(tmp_path / "d.db"))
    s = DashboardSettings.from_env()
    assert s.callback_url == "https://eve-dash.example.com/auth/callback"
    assert s.secure_cookies


def test_contracts_net_goes_negative(env):
    from dashboard import charts

    db, syncer = env["db"], env["syncer"]
    syncer.run_once()
    with db.connect() as conn:  # ALT buys a contract for 200M
        conn.execute("INSERT INTO journal(character_id, id, date, ref_type, category, amount)"
                     " VALUES (?, 99, ?, 'contract_price', 'Contratti', -200000000.0)",
                     (ALT, ts(2)))
    ov = queries.overview(db, MONTH, "Contratti")
    assert ov["net"]
    net = {s.key: s.value for s in ov["by_character_all"]}
    assert net[str(MAIN)] == pytest.approx(74e6) and net[str(ALT)] == pytest.approx(-200e6)
    assert [s.key for s in ov["by_character"]] == [str(MAIN)]  # donut: positives only
    assert sum(d["total"] for d in ov["days"]) == pytest.approx(75e6 - 1e6 - 200e6)
    svg = charts.bars(ov["days"], value_key="total")
    assert charts.NEGATIVE in svg and ">-" in svg  # negative bar and axis label
    # Other activities still count income only.
    assert not queries.overview(db, MONTH, "Ratting")["net"]
    assert charts.NEGATIVE not in charts.bars([{"label": "1", "value": 5.0}])


def test_insight_clients_and_suppliers(env):
    db, syncer = env["db"], env["syncer"]
    syncer.run_once()
    assert db.scalar("SELECT corporation_id FROM affiliations WHERE character_id = 2112000001") \
        == 98000001
    with db.connect() as conn:  # a market purchase from the same person
        conn.execute("INSERT INTO transactions(transaction_id, character_id, date, type_id, "
                     "quantity, unit_price, client_id, is_buy) VALUES (90, ?, ?, 34, 10, 1e6, "
                     "2112000001, 1)", (ALT, ts(2)))
    ins = queries.insight(db, MONTH, "1", "person")
    # market sale to 123 (from transactions, not counted twice with the journal),
    # contract from Buyer Person; NPC bounties/taxes/fees and MAIN -> ALT left out
    assert [(r["name"], r["income"]) for r in ins["clients"]] == [
        ("#123", pytest.approx(100e6)), ("Buyer Person", pytest.approx(75e6))]
    assert [(r["name"], r["expenses"]) for r in ins["suppliers"]] == [
        ("Buyer Person", pytest.approx(10e6))]
    bp = next(r for r in ins["clients"] if r["name"] == "Buyer Person")
    assert bp["corporation_name"] == "Test Corp" and bp["cats"] == ["Contratti", "Mercato"]
    assert ins["income"] == pytest.approx(175e6) and ins["count"] == 2

    corp = queries.insight(db, MONTH, "12", "corp")
    tc = next(r for r in corp["clients"] if r["name"] == "Test Corp")
    assert tc["members"] == ["Buyer Person"] and tc["total"] == pytest.approx(85e6)
    assert queries.insight(db, MONTH, "1", "person", character_id=ALT)["clients"] == []


def _rift_db(path, alt_unlinked=777):
    """A tiny RIFT local.db with the same tables RIFT 6 creates."""
    import sqlite3
    c = sqlite3.connect(path)
    c.executescript("""
        CREATE TABLE WalletJournalEntries (amount DOUBLE PRECISION NULL, balance DOUBLE PRECISION NULL,
          contextId BIGINT NULL, contextIdType VARCHAR(25) NULL, "date" BIGINT NOT NULL,
          description TEXT NOT NULL, id BIGINT NOT NULL PRIMARY KEY, reason TEXT NULL,
          refType TEXT NOT NULL, firstPartyId BIGINT NULL, secondPartyId BIGINT NULL,
          tax DOUBLE PRECISION NULL, taxReceiverId BIGINT NULL, isCorporationWallet BOOLEAN NOT NULL,
          characterId INT NULL, corporationId INT NULL, divisionId INT NULL);
        CREATE TABLE WalletTransactions (clientId BIGINT NOT NULL, "date" BIGINT NOT NULL,
          isBuy BOOLEAN NOT NULL, isPersonal BOOLEAN NULL, journalRefId BIGINT NOT NULL,
          locationId BIGINT NOT NULL, quantity BIGINT NOT NULL, transactionId BIGINT NOT NULL PRIMARY KEY,
          typeId BIGINT NOT NULL, unitPrice DOUBLE PRECISION NOT NULL);
        CREATE TABLE CharacterAffiliations (characterId INT NOT NULL PRIMARY KEY, corporationId INT NOT NULL,
          allianceId INT NULL, factionId INT NULL, checkTimestamp BIGINT NOT NULL);
        CREATE TABLE Characters2 ("name" VARCHAR(37) NOT NULL PRIMARY KEY, characterId INT NULL,
          status INT NOT NULL, checkTimestamp BIGINT NOT NULL);
    """)
    ms = int(datetime(2026, 6, 10, 12, tzinfo=timezone.utc).timestamp() * 1000)
    J = ("INSERT INTO WalletJournalEntries VALUES (?, NULL, ?, ?, ?, ?, ?, NULL, ?, ?, ?, "
         "NULL, NULL, ?, ?, NULL, NULL)")
    MT = "MarketTransaction"
    c.executemany(J, [
        # sales: tx 501 also names this entry in journalRefId, tx 502 only through context
        (40e6, 501, MT, ms, "sale", 9001, "market_transaction", 2112000005, MAIN, 0, MAIN),
        (25e6, 502, MT, ms, "sale", 9002, "market_transaction", 2112000006, MAIN, 0, MAIN),
        # buy order filled: escrow entry (neutral) whose context is tx 503
        (-6e6, 503, MT, ms, "escrow", 9007, "market_escrow", MAIN, None, 0, MAIN),
        # sale whose transaction RIFT doesn't have: journal fallback
        (10e6, 600, MT, ms, "sale", 9008, "market_transaction", 2112000008, MAIN, 0, MAIN),
        (7e6, 999, "Contract", ms, "contract", 9009, "contract_price", 2112000009, MAIN, 0, MAIN),
        (-30e6, None, None, ms, "to alt", 9003, "player_donation", MAIN, alt_unlinked, 0, MAIN),
        (30e6, None, None, ms, "from main", 9004, "player_donation", MAIN, alt_unlinked, 0,
         alt_unlinked),
        (5e6, None, None, ms, "corp", 9005, "corporation_account_withdrawal", 98000001, MAIN, 0,
         MAIN),
        (1e6, None, None, ms, "corp wallet", 9006, "player_donation", 1, 2, 1, None),
    ])
    T = "INSERT INTO WalletTransactions VALUES (?, ?, ?, 1, ?, 60003760, ?, ?, 34, ?)"
    c.executemany(T, [(2112000005, ms, 0, 9001, 4, 501, 1e7),
                      (2112000006, ms, 0, 1234567, 1, 502, 2.5e7),
                      (2112000007, ms, 1, 7777777, 2, 503, 3e6),
                      (2112000010, ms, 1, 5555555, 1, 504, 1e6)])  # no journal: unassigned
    c.execute("INSERT INTO CharacterAffiliations VALUES (2112000005, 98000002, NULL, NULL, ?)", (ms,))
    c.executemany("INSERT INTO Characters2 VALUES (?, ?, 1, 0)",
                  [("Rift Buyer", 2112000005), ("Old Alt", alt_unlinked)])
    c.commit()
    c.close()


def test_rift_import_and_transfers(env, tmp_path):
    import zipfile
    from dashboard import rift_import
    db, syncer = env["db"], env["syncer"]
    syncer.run_once()
    with db.connect() as conn:  # MAIN's corporation, as the sync would store it
        conn.execute("UPDATE characters SET corporation_id = 98000001 WHERE character_id = ?", (MAIN,))
    _rift_db(tmp_path / "local.db")
    with zipfile.ZipFile(tmp_path / "RIFT.zip", "w") as z:
        z.write(tmp_path / "local.db", "RIFT/local.db")
        z.writestr("RIFT/settings.json", '{"secret": "never read"}')
    stats = rift_import.import_rift(db, tmp_path / "RIFT.zip")
    assert stats["journal"] == 8 and stats["transactions"] == 3 and stats["unassigned"] == 1
    assert db.scalar("SELECT context_id_type FROM journal WHERE id = 9009") == "contract_id"
    assert stats["not_linked"] == ["Old Alt"] and stats["characters"] == 2
    assert rift_import.import_rift(db, tmp_path / "local.db")["journal"] == 0  # no duplicates

    # the unlinked alt's rows wait in the database but are not shown
    assert db.scalar("SELECT COUNT(*) FROM journal WHERE character_id = 777") == 1
    assert queries.overview(db, "2026-06")["total"].total == pytest.approx(75e6 + 7e6 + 5e6)
    ins = queries.insight(db, "2026-06", "1", "person")
    # transfer to the alt and the corp withdrawal are "giroconti"; sales come from
    # transactions, the one RIFT lost from the journal; the buy order fill is a supplier
    assert sorted((r["id"], r["income"]) for r in ins["clients"]) == [
        (2112000005, pytest.approx(40e6)), (2112000006, pytest.approx(25e6)),
        (2112000008, pytest.approx(10e6)), (2112000009, pytest.approx(7e6))]
    assert [(r["id"], r["expenses"]) for r in ins["suppliers"]] == [
        (2112000007, pytest.approx(6e6))]
    d = queries.counterparty_detail(db, "2026-06", "1", 2112000006, "person")
    assert d["count"] == 1 and d["rows"][0]["source"] == "market"  # not the journal twice
    d = queries.counterparty_detail(db, "2026-06", "1", 2112000008, "person")
    assert d["rows"][0]["source"] == "journal" and d["rows"][0]["ref_type"] == "market_transaction"
    d = queries.counterparty_detail(db, "2026-06", "1", 2112000005, "person")
    assert d["name"] == "Rift Buyer" and d["count"] == 1 and d["rows"][0]["source"] == "market"
    assert d["rows"][0]["quantity"] == 4
    # contract 555 (synced): MAIN issued it, giving Tritanium and asking Veldspar
    d = queries.counterparty_detail(db, MONTH, "1", 2112000001, "person")
    row = next(r for r in d["rows"] if r.get("contract_id") == 555)
    c = row["contract"]
    assert c["you_issued"]
    assert [i["type_name"] for i in c["given"]] == ["Tritanium"]
    assert [i["type_name"] for i in c["received"]] == ["Veldspar"]
    assert c["items_value"] == pytest.approx(10 * 20 - 2_000_000 * 5)
    # an imported entry whose contract was never synced says so
    d = queries.counterparty_detail(db, "2026-06", "1", 2112000009, "person")
    assert d["rows"][0]["contract_id"] == 999 and d["rows"][0]["contract"] is None
    corp = queries.counterparty_detail(db, "2026-06", "1", 98000002, "corp")
    assert corp["income"] == pytest.approx(40e6)

    with pytest.raises(rift_import.RiftImportError):
        bad = tmp_path / "x.zip"
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("notes.txt", "hi")
        rift_import.import_rift(db, bad)


def test_overview_date_range_and_all(env):
    from datetime import date, timedelta

    db, syncer = env["db"], env["syncer"]
    syncer.run_once()
    d0, d1 = queries.month_bounds(MONTH)
    by_month = queries.overview(db, MONTH)
    by_range = queries.overview(db, (d0, d1))
    assert by_range["total"].total == pytest.approx(by_month["total"].total)
    assert by_range["bucket"] == "day" and by_range["expenses"] == pytest.approx(5e6)

    first, tomorrow = queries.data_bounds(db)
    assert first <= NOW.date().isoformat()
    assert tomorrow == (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()
    everything = queries.overview(db, (first, tomorrow))
    assert everything["total"].total == pytest.approx(217e6)

    long = queries.overview(db, ((date.fromisoformat(tomorrow) - timedelta(days=400)).isoformat(),
                                 tomorrow))
    assert long["bucket"] == "month" and long["total"].total == pytest.approx(217e6)
    # an empty range is not an error
    assert queries.overview(db, ("2001-01-01", "2001-01-10"))["total"].total == 0

    # net worth follows the period, last known value carried forward
    old = (NOW.date() - timedelta(days=200)).isoformat()
    with db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO snapshots(character_id, date, wallet, assets_value) "
                     "VALUES (?, ?, 5e8, 0)", (MAIN, old))
    series = queries.wealth_series(db, period=(old, tomorrow))
    assert series[0]["date"] == old and series[-1]["date"] == NOW.date().isoformat()
    assert len(series) == 201
    mid = (NOW.date() - timedelta(days=150)).isoformat()
    window = queries.wealth_series(db, period=(mid, (NOW.date() - timedelta(days=140)).isoformat()))
    assert [p["date"] for p in window][0] == mid and len(window) == 10
    assert window[0]["wallet"] == pytest.approx(5e8)
    assert queries.wealth_series(db, period=("2001-01-01", "2001-02-01")) == []
    assert len(queries.wealth_series(db, 90)) == 91


def test_overview_period_selector(web):
    client, exchanged = web
    sso(client, exchanged, make_token(MAIN, "Main Pilot"))
    page = client.get("/?period=all").text
    assert "217.00 M ISK" in page and "Tutto" in page and "Patrimonio · Tutto" in page
    assert "Nessun dato del patrimonio" in client.get("/?period=range&from=2001-01-01&to=2001-01-31").text
    d0, d1 = queries.month_bounds(MONTH)
    page = client.get(f"/?period=range&from={d0}&to={d0}").text  # a single day
    assert 'name="from"' in page and f'value="{d0}"' in page
    # reversed dates are swapped, broken ones fall back to the month
    assert client.get(f"/?period=range&from={d1}&to={d0}").status_code == 200
    assert client.get("/?period=range&from=nope&to=").status_code == 200
    page = client.get(f"/?period=range&from={d0}&to={d1}&tab=Ratting").text
    assert "period=range" in page


def test_industry_jobs_sync_and_page(web, env):
    from dashboard import industry as ind

    client, exchanged = web
    db = env["db"]
    with db.connect() as conn:  # what the wallet charged for job 7001
        conn.execute("INSERT INTO journal(id, character_id, date, ref_type, category, amount, "
                     "context_id, context_id_type) VALUES (99, ?, ?, 'industry_job_tax', 'Industria', "
                     "-1300000, 7001, 'industry_job_id')", (MAIN, ts(3)))
    jobs = ind.industry_jobs(db)
    assert jobs["total"] == 2 and jobs["open"] == 1 and jobs["ready"] == 1
    j = {r["job_id"]: r for r in jobs["rows"]}
    assert j[7001]["state"] == "ready" and j[7001]["charged"] == pytest.approx(1.3e6)
    assert j[7002]["state"] == "delivered" and j[7002]["charged"] is None
    assert ind.industry_jobs(db, state="delivered")["total"] == 1
    assert ind.industry_jobs(db, activity=4)["rows"][0]["job_id"] == 7002
    assert ind.job_state("active", "2030-01-01T00:00:00Z") == "active"

    # a later sync where ESI forgot job 7002 keeps it in the history
    class Forgetful:
        character_id = MAIN

        def get_with_headers(self, path, authenticated=True, params=None):
            return [], {}
    env["syncer"]._sync_industry_jobs(Forgetful(), MAIN)
    assert db.scalar("SELECT COUNT(*) FROM industry_jobs") == 2

    sso(client, exchanged, make_token(MAIN, "Main Pilot"))
    page = client.get("/industria/job").text
    assert "Ricerca ME" in page and "pronto" in page and "1.30 M" in page
    assert "Diverso dal costo ESI" in page
    assert "consegnato" in client.get("/industria/job?state=delivered").text
    assert "pronto" not in client.get("/industria/job?state=delivered").text

