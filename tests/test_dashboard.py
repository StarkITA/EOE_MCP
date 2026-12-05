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
    "esi-skills.read_skills.v1",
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
    empty = tmp_path / "empty.json"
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
