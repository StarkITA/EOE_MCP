"""Dashboard industry section: projects, blueprint status, facility profiles."""

from __future__ import annotations

import math

import pytest
from starlette.testclient import TestClient

from eve_esi import industry_calc
from eve_esi.facilities import FacilityProfile, FacilityStore, RigProfile

from dashboard import i18n
from dashboard import industry as ind
from dashboard.app import create_app
from dashboard.settings import DashboardSettings

from tests.test_dashboard import ALT, MAIN, env, make_token, sso  # noqa: F401 - fixtures

SOTIYO = FacilityProfile(
    name="Test Sotiyo", structure_type="sotiyo", solar_system_id=30004345,
    solar_system_name="5LJ-MD", security_status=-0.3, tax_rate=1.0,
    tax_rates={"manufacturing": 1.0, "capital_manufacturing": 2.0},
    rigs=[RigProfile(name="Standup XL-Set Ship Manufacturing Efficiency I", type_id=37180,
                     activity="manufacturing")])


def _add_blueprint(db, item_id, cid, type_id, quantity, me=0, te=0, runs=-1, loc=60003760):
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO blueprints(item_id, character_id, type_id, location_id, location_flag,"
            " quantity, me, te, runs) VALUES (?, ?, ?, ?, 'Hangar', ?, ?, ?, ?)",
            (item_id, cid, type_id, loc, quantity, me, te, runs))


@pytest.fixture
def ienv(env, sde):  # noqa: F811
    env["syncer"].run_once()  # characters, prices, names
    db = env["db"]
    with db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO cost_indices VALUES (30004345, 'manufacturing', 0.05)")
        for tid, price in ((34, 4.0), (35, 10.0), (36, 60.0)):
            conn.execute("INSERT OR REPLACE INTO prices(type_id, average_price, adjusted_price)"
                         " VALUES (?, ?, ?)", (tid, price, price))
    return env


def test_plan_flags_missing_bpo_and_uses_owned_me(ienv, sde):
    db = ienv["db"]
    _add_blueprint(db, 1, MAIN, 691, -1, me=10, te=20)       # Rifter BPO
    _add_blueprint(db, 2, ALT, 2186, -2, me=5, runs=3)       # Hammerhead BPC only
    pid = ind.create_project(db, "Test", "Test Sotiyo", None, True, False)
    ind.add_item(db, pid, 587, 10)    # Rifter
    ind.add_item(db, pid, 2185, 5)    # Hammerhead I
    ind.add_item(db, pid, 11371, 1)   # Wolf (T2)
    ind.add_item(db, pid, 587, 2)     # same type again: aggregated
    project = ind.get_project(db, pid)
    plan = ind.build_plan(db, sde, project, {"test sotiyo": SOTIYO}, ind.owned_blueprints(db))

    bps = {b["blueprint_type_id"]: b for b in plan["blueprints"]}
    assert bps[691]["status"] == "ok" and bps[691]["runs"] == 12
    assert bps[2186]["status"] == "warn" and bps[2186]["bpc_runs"] == 3
    assert bps[11372]["tech2"] and bps[11372]["status"] == "warn"
    assert plan["missing_bpo"] == 0

    rifter = next(j for j in plan["jobs"] if j.product_type_id == 587)
    assert (rifter.me, rifter.te) == (10, 20)
    assert rifter.result["job_cost"]["facility_tax_kind"] == "manufacturing"
    assert rifter.result["facility_name"] == "Test Sotiyo"
    assert rifter.facility_reason == "struttura per manufacture del progetto"
    assert plan["job_cost"] > 0
    assert {r["type_id"] for r in plan["raw"]} == {34, 35, 36}
    assert plan["raw_value"] == pytest.approx(sum(r["value"] for r in plan["raw"]))


def test_plan_missing_bpo_and_components(ienv, sde):
    db = ienv["db"]
    pid = ind.create_project(db, "Plates", None, None, True, False)
    ind.add_item(db, pid, 11399, 3)
    plan = ind.build_plan(db, sde, ind.get_project(db, pid), {}, {})
    assert plan["missing_bpo"] == 1
    assert plan["blueprints"][0]["label"] == "Manca il BPO"
    assert plan["needs_manufacturing_facility"]


def test_plan_expands_reactions_only_when_enabled(ienv, sde, monkeypatch):
    db = ienv["db"]
    # A fake product that consumes Fullerides, built from a fake blueprint.
    real = sde.get_blueprint

    def get_blueprint(type_id):
        if type_id in (11399, 17322):
            bp = real(type_id)
            bp = dict(bp, activities={"manufacturing": dict(
                bp["activities"]["manufacturing"],
                materials=[{"typeID": 16679, "quantity": 4000}])})
            return bp
        return real(type_id)
    monkeypatch.setattr(sde, "get_blueprint", get_blueprint)

    pid = ind.create_project(db, "R", None, None, True, False)
    ind.add_item(db, pid, 11399, 1)
    plan = ind.build_plan(db, sde, ind.get_project(db, pid), {}, {})
    assert [j.activity for j in plan["jobs"]] == ["manufacturing"]

    ind.update_project(db, pid, build_reactions=1)
    plan = ind.build_plan(db, sde, ind.get_project(db, pid), {}, {})
    acts = [(j.activity, j.runs) for j in plan["jobs"]]
    assert acts == [("manufacturing", 1), ("reaction", 2)]  # 4000 / 3000 per run
    assert plan["needs_reaction_facility"]


def test_owned_blueprint_location_follows_containers(ienv):
    db = ienv["db"]
    with db.connect() as conn:
        conn.execute("INSERT INTO assets(character_id, item_id, type_id, location_id,"
                     " location_type, location_flag, quantity, is_singleton)"
                     " VALUES (?, 777, 3467, 60003760, 'station', 'Hangar', 1, 1)", (MAIN,))
    _add_blueprint(db, 3, MAIN, 691, -1, loc=777)
    owned = ind.owned_blueprints(db)
    assert owned[691][0].location.startswith("Jita IV")


def test_sync_blueprints_and_cost_indices(ienv):
    db = ienv["db"]
    assert db.scalar("SELECT cost_index FROM cost_indices WHERE solar_system_id = 30004345"
                     " AND activity = 'reaction'") == pytest.approx(0.02)
    row = db.one("SELECT * FROM blueprints WHERE item_id = 900")
    assert (row["character_id"], row["type_id"], row["me"], row["te"]) == (MAIN, 691, 10, 20)


def test_tax_kinds_by_structure():
    assert "supercapital_manufacturing" in ind.TAX_KINDS_BY_STRUCTURE["sotiyo"]
    assert "capital_manufacturing" not in ind.TAX_KINDS_BY_STRUCTURE["raitaru"]
    assert ind.TAX_KINDS_BY_STRUCTURE["tatara"] == ["reaction"] or \
        "reaction" in ind.TAX_KINDS_BY_STRUCTURE["tatara"]


# ── pages ───────────────────────────────────────────────────────

@pytest.fixture
def iweb(ienv, sde, monkeypatch, tmp_path):
    store_path = tmp_path / "facilities.json"
    FacilityStore(store_path).save(SOTIYO)
    monkeypatch.setattr(ind, "get_sde", lambda: sde)
    monkeypatch.setattr(ind, "facility_store", lambda: FacilityStore(store_path))
    settings = DashboardSettings(public_url="https://dash.example", db_path=str(tmp_path / "x.db"),
                                 secret="s" * 32, sync_enabled=False, setup_key="setup",
                                 own_callback=True)
    app = create_app(settings, load_config=lambda: ienv["config"], db=ienv["db"],
                     syncer=ienv["syncer"])
    from eve_esi.auth import EVEAuth

    exchanged: dict = {}

    def fake_exchange(self, code, verifier, save=True):
        return exchanged[code]
    monkeypatch.setattr(EVEAuth, "_exchange_code", fake_exchange)
    client = TestClient(app, base_url="https://dash.example")
    client.expected_redirect = "https://dash.example/auth/callback"
    r = sso(client, exchanged, make_token(MAIN, "Main Pilot"))
    assert r.status_code == 303
    return client, store_path


def test_industry_pages_require_login(ienv):
    settings = DashboardSettings(public_url="https://dash.example", db_path="x.db",
                                 secret="s" * 32, sync_enabled=False)
    client = TestClient(create_app(settings, load_config=lambda: ienv["config"],
                                   db=ienv["db"], syncer=ienv["syncer"]))
    for path in ("/industria/progetti", "/industria/strutture", "/industria/blueprint"):
        r = client.get(path, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"


def test_project_flow(iweb, ienv):
    client, _ = iweb
    with ienv["db"].connect() as conn:
        conn.execute("DELETE FROM blueprints")
    r = client.post("/industria/progetti", data={
        "name": "Flotta Rifter", "manufacturing_facility": "Test Sotiyo",
        "build_components": "1"}, follow_redirects=False)
    assert r.status_code == 303
    url = r.headers["location"]
    r = client.post(f"{url}/oggetti", data={"item": "Rifter", "quantity": "5"})
    assert r.status_code == 200
    assert "Manca il BPO" in r.text and "Rifter Blueprint" in r.text
    assert "Tritanium" in r.text

    r = client.post(f"{url}/oggetti", data={"item": "Nonexistent thing", "quantity": "1"})
    assert "non trovato" in r.text

    _add_blueprint(ienv["db"], 1, MAIN, 691, -1, me=10, te=20)
    r = client.get(url)
    assert "BPO posseduto" in r.text
    pid = int(url.rstrip("/").rsplit("/", 1)[1])

    # hand-set unit price of a bought material, from the list or the tree
    node = f"{url}/nodi/34"
    assert 'name="price"' in r.text and 'data-autosubmit="empty"' in r.text
    client.post(node, data={"price": "1.234,5"})
    assert ienv["db"].scalar(
        "SELECT price FROM project_nodes WHERE project_id = ? AND type_id = 34", (pid,)) == 1234.5
    r = client.post(node, data={"price": "oops"})  # unreadable: unchanged
    assert ienv["db"].scalar(
        "SELECT price FROM project_nodes WHERE project_id = ? AND type_id = 34", (pid,)) == 1234.5
    assert "personalizzato" in r.text and 'value="clear_price"' in r.text
    client.post(node, data={"action": "clear_price"})
    assert ienv["db"].scalar(
        "SELECT price FROM project_nodes WHERE project_id = ? AND type_id = 34", (pid,)) is None
    client.post(node, data={"price": "2.5m"})
    client.post(node, data={"price": ""})  # emptied field: market price again
    assert ienv["db"].scalar(
        "SELECT price FROM project_nodes WHERE project_id = ? AND type_id = 34", (pid,)) is None

    r = client.get("/industria/progetti")
    assert "Flotta Rifter" in r.text
    r = client.get("/industria/blueprint")
    assert "Rifter Blueprint" in r.text and "Main Pilot" in r.text


def test_facility_pages_and_save(iweb):
    client, store_path = iweb
    r = client.get("/industria/strutture")
    assert r.status_code == 200 and "Test Sotiyo" in r.text

    r = client.get("/industria/strutture/modifica?name=Test+Sotiyo")
    assert r.status_code == 200
    assert "Standup XL-Set Ship Manufacturing Efficiency I" in r.text

    r = client.post("/industria/strutture/salva", data={
        "original_name": "Test Sotiyo", "name": "Test Sotiyo", "structure_type": "sotiyo",
        "solar_system_id": "30004345", "tax_manufacturing": "1,5",
        "tax_capital_manufacturing": "3", "tax_supercapital_manufacturing": "5",
        "rig_0": "Standup XL-Set Ship Manufacturing Efficiency I",
        "rig_1": "Standup XL-Set Structure and Component Manufacturing Efficiency I",
    }, follow_redirects=False)
    assert r.status_code == 303 and "saved=" in r.headers["location"], r.headers["location"]
    f = FacilityStore(store_path).get("Test Sotiyo")
    assert f.tax_rates == {"manufacturing": 1.5, "capital_manufacturing": 3.0,
                           "supercapital_manufacturing": 5.0}
    assert [r.type_id for r in f.rigs] == [37180, 43704]

    r = client.post("/industria/strutture/salva", data={
        "original_name": "Test Sotiyo", "name": "Test Sotiyo", "structure_type": "sotiyo",
        "solar_system_id": "30004345", "rig_0": "Standup Nonsense Rig"},
        follow_redirects=False)
    assert "err=" in r.headers["location"]

    r = client.post("/industria/strutture/elimina", data={"name": "Test Sotiyo"},
                    follow_redirects=False)
    assert r.status_code == 303 and FacilityStore(store_path).get("Test Sotiyo") is None


def test_find_structures_merges_characters(ienv, monkeypatch):
    from eve_esi.endpoints import structures, universe

    monkeypatch.setattr(universe, "resolve_ids", lambda c, names: {
        "systems": [{"id": 30004345, "name": "5LJ-MD"}]})
    monkeypatch.setattr(universe, "get_system_info", lambda c, sid: {
        "name": "5LJ-MD", "security_status": -0.3})
    monkeypatch.setattr(universe, "resolve_names", lambda c, ids: [
        {"id": 98000001, "name": "Test Corp"}, {"id": 1000125, "name": "CONCORD"}])

    def per_char(client, sid, sname, timeout=30):
        row = {"structure_id": 1035000000001, "name": "5LJ-MD - New Raitaru",
               "type_id": 35825, "owner_id": 98000001}
        if client._character_id == ALT:
            row["services"] = [{"name": "Manufacturing (Standard)", "state": "online"}]
        return {"structures": {row["structure_id"]: row}, "inaccessible": [],
                "warnings": [f"w{client._character_id}"]}
    monkeypatch.setattr(structures, "find_structures_in_system", per_char)
    monkeypatch.setattr(structures, "get_npc_stations", lambda c, sid: [
        {"station_id": 60000001, "name": "NPC Station", "type_id": 1, "owner_id": 1000125}])

    res = ind.find_structures(ienv["config"], [MAIN, ALT], "5LJ-MD")
    assert res["system"]["id"] == 30004345
    assert [s["name"] for s in res["structures"]] == ["5LJ-MD - New Raitaru", "NPC Station"]
    raitaru = res["structures"][0]
    assert raitaru["structure_type"] == "raitaru" and raitaru["owner"] == "Test Corp"
    assert raitaru["services"] == ["Manufacturing (Standard)"]
    assert res["structures"][1]["structure_type"] == "npc_station"
    assert res["warnings"] == sorted([f"w{ALT}", f"w{MAIN}"])


def test_structure_search_page(iweb, monkeypatch):
    client, _ = iweb
    monkeypatch.setattr(ind, "find_structures", lambda config, chars, system: {
        "system": {"id": 30004345, "name": "5LJ-MD", "security_status": -0.3},
        "structures": [{"id": 1035000000001, "name": "5LJ-MD - New Raitaru",
                        "type_id": 35825, "structure_type": "raitaru", "owner": "Test Corp",
                        "services": []}],
        "warnings": []})
    r = client.get("/industria/strutture/cerca?system=5LJ-MD")
    assert r.status_code == 200, r.text
    assert "New Raitaru" in r.text and "Raitaru" in r.text
    assert "sname=5LJ-MD+-+New+Raitaru" in r.text and "type_id=35825" in r.text
    r = client.get("/industria/strutture/modifica?sname=New+Raitaru&type_id=35825"
                   "&system_id=30004345&system_name=5LJ-MD&structure_id=1035000000001")
    assert r.status_code == 200
    assert 'value="raitaru" selected' in r.text or "raitaru" in r.text


def test_product_autocomplete(iweb, ienv, sde):
    names = [p["name"] for p in ind.search_products(sde, "ri")]
    assert names[0] == "Rifter"  # prefix match first
    assert "Tungsten Carbide Armor Plate" not in names
    assert all("blueprint" not in n.lower() for n in names)
    assert ind.search_products(sde, "fuller") == [
        {"name": "Fullerides", "type_id": 16679, "activity": "reaction"}]
    assert ind.search_products(sde, "TRIT") == []  # raw material, not buildable
    assert ind.search_products(sde, "r") == []     # too short

    client, _ = iweb
    r = client.get("/industria/prodotti?q=wol")
    assert r.json() == [{"name": "Wolf", "type_id": 11371, "activity": "manufacturing"}]
    pid = ind.create_project(ienv["db"], "x", None, None, True, False)
    page = client.get(f"/industria/progetti/{pid}").text
    assert 'data-suggest="/industria/prodotti"' in page and 'list="product-options"' in page


# ── ME research ─────────────────────────────────────────────────

def test_me_research_levels(sde):
    from dashboard.research import ResearchSettings, analyse_me
    prices = {34: 4.0, 35: 10.0, 36: 60.0}
    a = analyse_me(sde, 691, 0, prices=prices, adjusted=prices,
                   settings=ResearchSettings(expected_runs=100))
    assert a.rank == 2 and a.eiv == pytest.approx(188_060)
    lv1 = a.levels[0]
    assert lv1.seconds == pytest.approx(105 * 2 * 0.75 * 0.85)
    assert lv1.savings_total == pytest.approx(32_000 * 4 + 6_000 * 10)  # mexallon floor: no saving
    assert lv1.cost == pytest.approx(105 * 0.02 / 105 * 188_060 * 0.04)
    assert lv1.payback_runs == pytest.approx(lv1.cost / (lv1.savings_total / 100))
    # 1M ISK/h minimum: level 4 needs ~17 min of research for ~188k ISK.
    assert a.recommended == 3 and "ME 3" in a.reason
    # No minimum: stop where the job costs more than it saves (level 10).
    a0 = analyse_me(sde, 691, 0, prices=prices, adjusted=prices,
                    settings=ResearchSettings(expected_runs=100, min_isk_per_hour=0))
    assert a0.levels[-1].net < 0 and a0.recommended == 9
    # Already at the useful level.
    a5 = analyse_me(sde, 691, 5, prices=prices, adjusted=prices)
    assert a5.recommended == 5 and a5.levels[0].level == 6 and "Già" in a5.reason
    assert analyse_me(sde, 46166, 0, prices=prices, adjusted=prices).error


def test_research_multipliers_structure_and_rig(sde):
    from dashboard.research import ResearchSettings, research_multipliers
    lab = FacilityProfile(
        name="Lab", structure_type="sotiyo", solar_system_id=30004345, security_status=-0.3,
        rigs=[RigProfile(name="Standup XL-Set Laboratory Optimization I", type_id=37183,
                         activity="research"),
              RigProfile(name="Standup XL-Set Ship Manufacturing Efficiency I", type_id=37180,
                         activity="manufacturing")])
    t, c = research_multipliers(sde, lab, ResearchSettings())
    assert t == pytest.approx(0.75 * 0.85 * 0.70 * (1 - 0.42), rel=1e-3)
    assert c == pytest.approx(0.95 * (1 - 0.21), rel=1e-3)
    t0, c0 = research_multipliers(sde, None, ResearchSettings(metallurgy=0, advanced_industry=0))
    assert (t0, c0) == (1.0, 1.0)


def test_blueprint_catalogue_and_detail(iweb, ienv):
    client, _ = iweb
    db = ienv["db"]
    _add_blueprint(db, 2, ALT, 691, -2, me=8, te=10, runs=5)
    r = client.get("/industria/blueprint?runs=100&min=1")
    assert r.status_code == 200
    assert "Rifter Blueprint" in r.text and "ME 10 ✓" in r.text
    assert "1 · 5 run" in r.text  # one BPC, 5 runs
    assert "/industria/blueprint/691?" in r.text
    r = client.get("/industria/blueprint?todo=1&runs=100&min=1")
    assert "Rifter Blueprint" not in r.text  # MAIN's BPO is ME 10 already
    r = client.get("/industria/blueprint/691?runs=100&min=1&me=0&rf=&mf=")
    assert r.status_code == 200
    assert "Ricerca ME da 0 a 10" in r.text and "Conviene arrivare a ME 3" in r.text
    for text in ("non si ripaga", "poco ISK/ora", "Alt Pilot", "conviene"):
        assert text in r.text, text
    r = client.get("/industria/blueprint/691?rf=Test+Sotiyo")
    assert "Test Sotiyo" in r.text


def test_system_autocomplete(iweb, ienv):
    client, _ = iweb
    assert ienv["db"].scalar("SELECT name FROM solar_systems WHERE id = 30004345") == "5LJ-MD"
    assert ind.search_systems(ienv["db"], "5lj") == [{"id": 30004345, "name": "5LJ-MD"}]
    assert ind.search_systems(ienv["db"], "ta") == [{"id": 30000142, "name": "Jita"}]
    assert ind.search_systems(ienv["db"], "%") == []
    assert client.get("/industria/sistemi?q=JI").json() == [{"name": "Jita", "id": 30000142}]
    assert 'data-suggest="/industria/sistemi"' in client.get("/industria/strutture").text


def test_recommended_me_tooltip(sde, iweb, ienv):
    from dashboard.research import ResearchSettings, analyse_me
    prices = {34: 4.0, 35: 10.0, 36: 60.0}
    a = analyse_me(sde, 691, 0, prices=prices, adjusted=prices,
                   settings=ResearchSettings(expected_runs=100))
    tip = ind.next_level_tip(a, 100)
    assert "Oltre ME 3: ME 4" in tip and "188.00 k ISK su 100 run" in tip and "sotto il minimo" in tip
    a10 = analyse_me(sde, 691, 10, prices=prices, adjusted=prices)
    assert "già al massimo" in ind.next_level_tip(a10, 100)

    client, _ = iweb
    with ienv["db"].connect() as conn:
        conn.execute("UPDATE blueprints SET me = 0 WHERE type_id = 691")
    page = client.get("/industria/blueprint?runs=100&min=1").text
    assert 'data-tip="Oltre ME 3: ME 4' in page
    assert 'data-tip="Oltre ME 3' in client.get("/industria/blueprint/691?runs=100&min=1").text


# ── build tree: buy/build per component, rollups, supercapital yard ──

def _yard(name="Yard", flag=True, stype="sotiyo"):
    return FacilityProfile(name=name, structure_type=stype, solar_system_id=30004345,
                           security_status=-0.3, tax_rate=1.0, supercapital_yard=flag)


def test_tree_buy_or_build_and_rollups(ienv, sde):
    db = ienv["db"]
    with db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO prices(type_id, average_price, adjusted_price)"
                     " VALUES (21027, 100000.0, 90000.0), (671, 1e8, 9e7)")
    pid = ind.create_project(db, "Titan", None, None, False, False)
    ind.add_item(db, pid, 671, 1)
    facs = {"yard": _yard()}
    plan = ind.build_plan(db, sde, ind.get_project(db, pid), facs, {})
    root = plan["tree"][0]
    plates = next(c for c in root["children"] if c["type_id"] == 21027)
    assert not plates["building"] and plates["buildable"] and plates["cost"] == pytest.approx(1e6)
    trit = next(c for c in root["children"] if c["type_id"] == 34)
    assert not trit["buildable"]  # base material
    assert {r["type_id"] for r in plan["raw"]} == {21027, 34}

    # Build the plates instead: their tritanium joins the bill of materials.
    ind.set_node(db, pid, 21027, build=1, me=10, bpc_isk_run=1000, source="bpc")
    plan = ind.build_plan(db, sde, ind.get_project(db, pid), facs, {})
    root = plan["tree"][0]
    plates = next(c for c in root["children"] if c["type_id"] == 21027)
    assert plates["building"] and plates["job"].me == 10
    assert {r["type_id"] for r in plan["raw"]} == {34}
    trit_qty = plan["raw"][0]["quantity"]
    # plates: 10 runs x 5000 x 0.9 (ME 10) x 0.99 (Sotiyo hull); titan: 1000 x 0.99 (ME 0)
    assert trit_qty == 44550 + 990
    assert plan["bpc_cost"] == pytest.approx(10 * 1000)
    assert plan["build_cost"] == pytest.approx(trit_qty * 4.0 + plan["job_cost"] + 10_000)
    assert plan["sell_value"] == pytest.approx(1e8)
    assert plan["profit"] == pytest.approx(1e8 - plan["build_cost"])

    # Price override on the final product changes the sell value.
    ind.set_node(db, pid, 671, price=2e8)
    plan = ind.build_plan(db, sde, ind.get_project(db, pid), facs, {})
    assert plan["sell_value"] == pytest.approx(2e8)

    # Back to buying the plates.
    ind.set_node(db, pid, 21027, build=0)
    plan = ind.build_plan(db, sde, ind.get_project(db, pid), facs, {})
    assert 21027 in {r["type_id"] for r in plan["raw"]}


def test_build_all_subs(ienv, sde):
    db = ienv["db"]
    pid = ind.create_project(db, "Titan", None, None, False, False)
    ind.add_item(db, pid, 671, 1)
    assert ind.build_all_subs(db, sde, pid, 671) == 1
    assert ind.node_options(db, pid)[21027]["build"] == 1


def test_supercapital_needs_flagged_yard(ienv, sde):
    db = ienv["db"]
    pid = ind.create_project(db, "Titan", "Normal", None, False, False)
    ind.add_item(db, pid, 671, 1)
    project = ind.get_project(db, pid)
    normal, yard = _yard("Normal", flag=False), _yard("Yard")

    plan = ind.build_plan(db, sde, project, {"normal": normal}, {})
    assert any("nessuna struttura salvata" in w for w in plan["warnings"])

    plan = ind.build_plan(db, sde, project, {"normal": normal, "yard": yard}, {})
    assert plan["jobs"][0].facility_name == "Yard"  # project default overridden
    assert any("non è nel sistema delle supercapital" in w for w in plan["warnings"])

    # Non-supercap products may use any structure.
    pid2 = ind.create_project(db, "Rifter", "Normal", None, False, False)
    ind.add_item(db, pid2, 587, 1)
    plan = ind.build_plan(db, sde, ind.get_project(db, pid2), {"normal": normal, "yard": yard}, {})
    assert plan["jobs"][0].facility_name == "Normal" and not plan["warnings"]


def test_auto_facility_picks_cheapest(ienv, sde):
    db = ienv["db"]
    pid = ind.create_project(db, "R", None, None, False, False)
    ind.add_item(db, pid, 587, 10)
    station = FacilityProfile(name="Station", structure_type="npc_station",
                              solar_system_id=30000142, security_status=0.9)
    with db.connect() as conn:  # busy trade hub: high cost index
        conn.execute("INSERT OR REPLACE INTO cost_indices VALUES (30000142, 'manufacturing', 0.2)")
    plan = ind.build_plan(db, sde, ind.get_project(db, pid), {"station": station, "test sotiyo": SOTIYO}, {})
    job = plan["jobs"][0]
    assert job.facility_name == "Test Sotiyo" and job.facility_auto  # cheaper overall
    assert "più economica" in job.facility_reason and "→ Test Sotiyo" in job.facility_reason
    assert "Station" in job.facility_reason
    ind.set_node(db, pid, 587, facility="Station")
    plan = ind.build_plan(db, sde, ind.get_project(db, pid), {"station": station, "test sotiyo": SOTIYO}, {})
    assert plan["jobs"][0].facility_name == "Station" and not plan["jobs"][0].facility_auto
    assert plan["jobs"][0].facility_reason == "scelta a mano per questo componente"


def test_calculate_job_warns_supercap_without_yard(sde):
    from eve_esi.industry_calc import calculate_job
    assert calculate_job(sde, 671, facility=_yard(flag=False))["warnings"]
    assert "warnings" not in calculate_job(sde, 671, facility=_yard())
    assert "warnings" not in calculate_job(sde, 587)


def test_tree_page_and_node_actions(iweb, ienv):
    client, store_path = iweb
    db = ienv["db"]
    FacilityStore(store_path).save(_yard("Yard"))
    pid = ind.create_project(db, "Titan", None, None, False, False)
    ind.add_item(db, pid, 671, 1)
    page = client.get(f"/industria/progetti/{pid}").text
    assert "Albero di produzione" in page and "Costruisci invece" in page
    assert "materiale di base" in page and "auto: Yard" in page
    assert "cantiere supercapital; la più economica" in page
    r = client.post(f"/industria/progetti/{pid}/nodi/21027", data={"action": "build"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("#n21027")
    page = client.get(f"/industria/progetti/{pid}").text
    assert "✓ Costruisco" in page
    client.post(f"/industria/progetti/{pid}/nodi/21027",
                data={"me": "8", "te": "16", "bpc": "1 000", "facility": "Yard"})
    o = ind.node_options(db, pid)[21027]
    assert (o["me"], o["te"], o["bpc_isk_run"], o["facility"]) == (8, 16, 1000.0, "Yard")
    client.post(f"/industria/progetti/{pid}/nodi/34", data={"price": "5,5"})
    assert ind.node_options(db, pid)[34]["price"] == 5.5
    client.post(f"/industria/progetti/{pid}/nodi/21027", data={"action": "reset"})
    assert 21027 not in ind.node_options(db, pid)


def test_split_component_into_jobs(ienv, sde):
    db = ienv["db"]
    pid = ind.create_project(db, "Titan", None, None, False, False)
    ind.add_item(db, pid, 671, 1)
    facs = {"yard": _yard()}
    ind.set_node(db, pid, 21027, build=1, me=3)

    def plates(plan):
        return next(j for j in plan["jobs"] if j.product_type_id == 21027)

    def trit(plan):
        return next(r["quantity"] for r in plan["raw"] if r["type_id"] == 34)

    one = ind.build_plan(db, sde, ind.get_project(db, pid), facs, {})
    assert plates(one).result["batches"] == [10] and plates(one).max_runs == 100
    ind.set_node(db, pid, 21027, batch_runs=3, source="bpc")
    split = ind.build_plan(db, sde, ind.get_project(db, pid), facs, {})
    job = plates(split)
    assert job.batch == 3 and job.result["batches"] == [3, 3, 3, 1]
    assert job.produced == 10
    # 5000 x 0.97 (ME 3) x 0.99 (Sotiyo) = 4801.5 per run, rounded up per job.
    plate_trit = sum(math.ceil(round(5000 * n * 0.97 * 0.99, 2)) for n in (3, 3, 3, 1))
    assert plate_trit == 48017
    assert trit(split) - trit(one) == 48017 - 48015
    assert job.install == pytest.approx(plates(one).install)


def test_bpo_runs_unlimited_but_jobs_capped_at_30_days(ienv, sde):
    db = ienv["db"]
    pid = ind.create_project(db, "Rifters", None, None, False, False)
    ind.add_item(db, pid, 587, 400)  # more than maxProductionLimit (300): fine on a BPO
    job = ind.build_plan(db, sde, ind.get_project(db, pid), {}, {})["jobs"][0]
    assert job.source == "bpo" and job.result["batches"] == [400]
    one = industry_calc.calculate_job(sde, 691, runs=1)["time_seconds"]
    cap = math.ceil(ind.MAX_JOB_SECONDS / one)
    pid2 = ind.create_project(db, "Many", None, None, False, False)
    ind.add_item(db, pid2, 587, cap * 2 + 5)
    job = ind.build_plan(db, sde, ind.get_project(db, pid2), {}, {})["jobs"][0]
    assert job.result["batches"] == [cap, cap, 5] and job.result["sequential"]
    # Jobs on one BPO run one after another.
    assert job.result["time_seconds"] > 2 * ind.MAX_JOB_SECONDS - 2 * one


def test_bpc_runs_per_copy_capped_at_blueprint_max_runs(ienv, sde):
    db = ienv["db"]
    pid = ind.create_project(db, "Rifters", None, None, False, False)
    ind.add_item(db, pid, 587, 400)
    ind.set_node(db, pid, 587, source="bpc", batch_runs=1000, bpc_isk_run=10)
    job = ind.build_plan(db, sde, ind.get_project(db, pid), {}, {})["jobs"][0]
    assert job.bpc_runs == 300 and job.result["batches"] == [300, 100]
    assert job.bpc_cost == 4000
    ind.set_node(db, pid, 587, batch_runs=50)
    job = ind.build_plan(db, sde, ind.get_project(db, pid), {}, {})["jobs"][0]
    assert job.result["batches"] == [50] * 8 and not job.result["sequential"]
    # Switching back to the BPO: no copies, no BPC cost.
    ind.set_node(db, pid, 587, source="bpo")
    job = ind.build_plan(db, sde, ind.get_project(db, pid), {}, {})["jobs"][0]
    assert job.result["batches"] == [400] and job.bpc_cost == 0


def test_batch_route_and_tree_controls(iweb, ienv):
    client, store_path = iweb
    db = ienv["db"]
    FacilityStore(store_path).save(_yard("Yard"))
    pid = ind.create_project(db, "Titan", None, None, False, False)
    ind.add_item(db, pid, 671, 1)
    ind.set_node(db, pid, 21027, build=1)
    client.post(f"/industria/progetti/{pid}/nodi/21027",
                data={"me": "", "te": "", "batch": "4", "source": "bpc"})
    o = ind.node_options(db, pid)[21027]
    assert (o["batch_runs"], o["source"]) == (4, "bpc")
    page = client.get(f"/industria/progetti/{pid}").text
    assert "3 BPC da 4 run (4 + 4 + 2)" in page
    assert 'class="bnode-toggle"' in page and 'data-tree="collapse"' in page
    client.post(f"/industria/progetti/{pid}/nodi/21027",
                data={"me": "", "te": "", "batch": "", "source": "bpo"})
    o = ind.node_options(db, pid)[21027]
    assert (o["batch_runs"], o["source"]) == (None, "bpo")
    assert "max" in client.get(f"/industria/progetti/{pid}").text and "(30 giorni)" in \
        client.get(f"/industria/progetti/{pid}").text


def test_db_migration_adds_columns(tmp_path):
    import sqlite3
    from dashboard.db import Database
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE project_nodes (project_id INTEGER, type_id INTEGER, build INTEGER,"
                 " me INTEGER, te INTEGER, facility TEXT, bpc_isk_run REAL, price REAL,"
                 " PRIMARY KEY (project_id, type_id))")
    conn.commit()
    conn.close()
    db = Database(path)
    cols = {r[1] for r in db.query("PRAGMA table_info(project_nodes)")}
    assert {"batch_runs", "source"} <= cols


def test_static_assets_are_versioned(iweb):
    from dashboard.app import static_version
    client, _ = iweb
    page = client.get("/industria/progetti").text
    v = static_version()
    assert f"/static/app.js?v={v}" in page and f"/static/style.css?v={v}" in page
    assert client.get(f"/static/app.js?v={v}").status_code == 200


def test_async_forms_opt_outs(iweb):
    client, _ = iweb
    page = client.get("/personaggi").text
    # Forms that leave the dashboard (logout, EVE SSO) keep a normal submit.
    assert 'action="/logout" data-sync' in page and 'action="/personaggi/aggiungi" data-sync' in page
    js = client.get("/static/app.js").text
    assert 'addEventListener("submit"' in js and 'getAttribute("action")' in js


def test_change_item_quantity(iweb, ienv):
    client, _ = iweb
    db = ienv["db"]
    pid = ind.create_project(db, "Rifters", None, None, False, False)
    ind.add_item(db, pid, 587, 2)
    iid = ind.get_project(db, pid)["items"][0]["id"]
    page = client.get(f"/industria/progetti/{pid}").text
    assert f'/oggetti/{iid}/quantita' in page and "data-autosubmit" in page
    r = client.post(f"/industria/progetti/{pid}/oggetti/{iid}/quantita", data={"quantity": "15"},
                    follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/industria/progetti/{pid}"
    assert ind.get_project(db, pid)["items"][0]["quantity"] == 15
    client.post(f"/industria/progetti/{pid}/oggetti/{iid}/quantita", data={"quantity": "0"})
    client.post(f"/industria/progetti/{pid}/oggetti/{iid}/quantita", data={"quantity": "abc"})
    assert ind.get_project(db, pid)["items"][0]["quantity"] == 15   # invalid: unchanged
    plan = ind.build_plan(db, ind.get_sde(), ind.get_project(db, pid), {}, {})
    assert plan["jobs"][0].runs == 15


def _skills(db, cid, levels):
    with db.connect() as conn:
        conn.execute("DELETE FROM char_skills WHERE character_id = ?", (cid,))
        conn.executemany("INSERT INTO char_skills VALUES (?, ?, ?)",
                         [(cid, sid, lvl) for sid, lvl in levels.items()])


def test_skills_are_synced(ienv):
    db = ienv["db"]
    levels = {r["character_id"]: r["level"] for r in db.query(
        "SELECT * FROM char_skills WHERE skill_id = 3380")}
    assert levels == {MAIN: 5, ALT: 2}     # active level (alpha clone limits)


def test_skills_check_flags_items_nobody_can_build(iweb, ienv, sde):
    client, store_path = iweb
    FacilityStore(store_path).save(_yard("Yard"))
    db = ienv["db"]
    pid = ind.create_project(db, "Titan", None, None, False, False)
    ind.add_item(db, pid, 671, 1)
    ind.add_item(db, pid, 587, 1)
    ind.set_node(db, pid, 21027, build=1)
    # No skills synced yet: unknown, nothing flagged.
    with db.connect() as conn:
        conn.execute("DELETE FROM char_skills")
    plan = ind.build_plan(db, sde, ind.get_project(db, pid), {}, {})
    assert not plan["skills_known"] and plan["skill_missing"] == 0
    _skills(db, MAIN, {3380: 5})                 # Industry V, no capital construction
    _skills(db, ALT, {3380: 3, 22242: 1})        # Industry III: too low for plates
    plan = ind.build_plan(db, sde, ind.get_project(db, pid), {}, {})
    jobs = {j.product_type_id: j for j in plan["jobs"]}
    assert jobs[587].skill_status == "ok" and set(jobs[587].capable) == {"Main Pilot", "Alt Pilot"}
    plates = jobs[21027]
    assert plates.skill_status == "missing" and plan["skill_missing"] == 1
    assert plates.skill_gaps["Main Pilot"] == ["Capital Ship Construction 1 (ha 0)"]
    assert plates.skill_gaps["Alt Pilot"] == ["Industry 4 (ha 3)"]
    assert jobs[671].skill_status == "ok"        # Erebus: no skills in the fixture
    page = client.get(f"/industria/progetti/{pid}").text
    assert "skill mancanti" in page and "nessun personaggio ha le skill" in page
    tab = client.get(f"/industria/progetti/{pid}?tab=skill").text
    assert "Skill necessarie" in tab and "Capital Ship Construction" in tab and "✗" in tab
    _skills(db, ALT, {3380: 4, 22242: 1})
    plan = ind.build_plan(db, sde, ind.get_project(db, pid), {}, {})
    assert plan["skill_missing"] == 0


def test_language_setting_switches_pages(iweb, ienv):
    client, _ = iweb
    r = client.get("/impostazioni")
    assert 'lang="it"' in r.text and "Impostazioni" in r.text and "Lingua" in r.text
    r = client.post("/impostazioni", data={"language": "en", "price_source": "esi"})
    assert r.status_code == 200
    assert i18n.load(ienv["db"]) == "en"
    r = client.get("/impostazioni")
    assert 'lang="en"' in r.text and "Settings" in r.text and "Interface language" in r.text
    r = client.post("/industria/progetti", data={"name": "Test"}, follow_redirects=False)
    r = client.post(r.headers["location"] + "/oggetti", data={"item": "Rifter", "quantity": "2"})
    assert "What to build" in r.text and "Missing BPO" in r.text
    assert "Cosa costruire" not in r.text
    r = client.post("/impostazioni", data={"language": "it", "price_source": "esi"})
    assert "Panoramica" in client.get("/").text


def test_rift_upload_and_insight_detail(iweb, ienv, tmp_path):
    from tests.test_dashboard import _rift_db
    client, _ = iweb
    _rift_db(tmp_path / "local.db")
    with open(tmp_path / "local.db", "rb") as f:
        r = client.post("/impostazioni/importa-rift", files={"file": ("local.db", f)})
    assert r.status_code == 200 and "Import completato" in r.text and "Old Alt" in r.text
    r = client.post("/impostazioni/importa-rift", files={"file": ("x.txt", b"hello")})
    assert "né uno zip" in r.text
    r = client.get("/finanze?month=2026-06&view=insight&span=1&by=person")
    assert "Rift Buyer" in r.text and "cp=2112000005" in r.text
    r = client.get("/finanze?month=2026-06&view=insight&span=1&by=person&cp=2112000005")
    assert "Dettaglio: Rift Buyer" in r.text and "4 × Tritanium" in r.text
    r = client.get("/finanze?month=2026-06&view=insight&span=1&by=person&cp=2112000006")
    assert "contenuto non disponibile" not in r.text and "1 × Tritanium" in r.text
    r = client.get("/finanze?month=2026-06&view=insight&span=1&by=person&cp=2112000008")
    assert "transazione di mercato non disponibile" in r.text


@pytest.mark.parametrize("raw,value", [
    ("1234.5", 1234.5), ("1.234,5", 1234.5), ("1,234.5", 1234.5), ("12 000", 12000),
    ("1.000.000", 1e6), ("2,5m", 2.5e6), ("800k", 8e5), ("3 ISK", 3), ("", None)])
def test_parse_isk(raw, value):
    assert ind.parse_isk(raw) == value


@pytest.mark.parametrize("raw", ["abc", "-5", "1e999", "m"])
def test_parse_isk_rejects(raw):
    with pytest.raises(ValueError):
        ind.parse_isk(raw)



def test_real_costs_flow(iweb, ienv):
    from datetime import datetime, timezone

    from dashboard import real_costs

    client, _ = iweb
    db = ienv["db"]
    r = client.post("/industria/progetti", data={
        "name": "Rifter reali", "manufacturing_facility": "Test Sotiyo", "build_components": "1"},
        follow_redirects=False)
    url = r.headers["location"]
    pid = int(url.rstrip("/").rsplit("/", 1)[1])
    client.post(f"{url}/oggetti", data={"item": "Rifter", "quantity": "5"})
    costs = f"{url}/costi"
    assert "Avvia il monitoraggio" in client.get(f"{url}?tab=costi").text
    assert db.scalar("SELECT COUNT(*) FROM industry_jobs") == 2  # synced by the fixture

    month_start = datetime.now(timezone.utc).strftime("%Y-%m-01")
    client.post(costs, data={"action": "start", "date": month_start})
    p = ind.get_project(db, pid)
    assert p["started_at"].startswith(month_start) and p["estimate_at_start"] > 0

    # job 7001 builds the Rifter: linked by itself; the ME research job is not
    page = client.get(f"{url}?tab=costi").text
    rows = real_costs.entries(db, pid)
    assert [(e["source"], e["ref_id"], e["auto"]) for e in rows] == [("job", 7001, 1)]
    assert rows[0]["amount"] == pytest.approx(1.2e6) and "Speso finora" in page
    # the wallet charge, once known, replaces ESI's cost
    with db.connect() as conn:
        conn.execute("INSERT INTO journal(id, character_id, date, ref_type, category, amount, "
                     "context_id, context_id_type) VALUES (98, ?, ?, 'industry_job_tax', 'Industria',"
                     " -1250000, 7001, 'industry_job_id')", (MAIN, p["started_at"]))
    client.get(f"{url}?tab=costi")
    assert real_costs.entries(db, pid)[0]["amount"] == pytest.approx(1.25e6)

    # a market buy of Tritanium is offered; linked in part, the rest stays free
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with db.connect() as conn:
        conn.execute("INSERT INTO transactions(transaction_id, character_id, date, type_id, "
                     "quantity, unit_price, is_buy) VALUES (501, ?, ?, 34, 100, 6.0, 1)", (MAIN, now))
        conn.execute("INSERT INTO contracts(contract_id, character_id, type, status, title, "
                     "issuer_id, acceptor_id, date_completed, price, items_fetched) VALUES "
                     "(556, ?, 'item_exchange', 'finished', 'Minerali', 2112000009, ?, ?, 1000, 1)",
                     (MAIN, MAIN, now))
        conn.execute("INSERT INTO contract_items VALUES (556, 1, 35, 50, 1, 0)")
    page = client.get(f"{url}?tab=costi").text
    assert "Da collegare" in page and 'value="link_market"' in page and "Minerali" in page
    client.post(costs, data={"action": "link_market", "ref": "501", "char": str(MAIN),
                             "quantity": "40"})
    client.post(costs, data={"action": "link_market", "ref": "501", "char": str(MAIN),
                             "quantity": "999"})  # only the free 60 are left
    assert db.scalar("SELECT SUM(quantity) FROM project_costs WHERE source = 'market'") == 100
    client.post(costs, data={"action": "link_contract", "ref": "556", "types": "35"})
    assert db.scalar("SELECT amount FROM project_costs WHERE source = 'contract'") == pytest.approx(1000)
    client.post(costs, data={"action": "manual", "kind": "build", "amount": "1,5m",
                             "note": "BPC dal corp"})
    client.post(costs, data={"action": "manual", "kind": "acquisition", "amount": "100",
                             "item": "Mexallon", "quantity": "5", "note": "dal magazzino"})
    client.post(costs, data={"action": "transport", "isk_m3": "800"})
    assert ind.get_project(db, pid)["transport_isk_m3"] == 800

    project = ind.get_project(db, pid)
    plan = ind.build_plan(db, ind.get_sde(), project, {"test sotiyo": SOTIYO},
                          ind.owned_blueprints(db))
    s = real_costs.summary(db, ind.get_sde(), project, plan)
    trit = next(i for i in s["items"] if i["type_id"] == 34)
    assert trit["covered"] == 100 and trit["real"] == pytest.approx(600)
    mex = next(i for i in s["items"] if i["type_id"] == 36)
    assert mex["covered"] == 5 and mex["real"] == pytest.approx(100)
    assert s["spent_build"] == pytest.approx(1.25e6 + 1.5e6)
    assert s["forecast"] == pytest.approx(s["spent"] + s["remaining"])
    page = client.get(f"{url}?tab=costi").text
    assert "Stimato e reale" in page and "BPC dal corp" in page and "Pyerite" in page

    # taking the job out: not linked again by itself; linking it by hand works
    job_entry = db.scalar("SELECT id FROM project_costs WHERE source = 'job'")
    client.post(costs, data={"action": "remove", "entry": str(job_entry)})
    client.get(f"{url}?tab=costi")
    assert not db.scalar("SELECT COUNT(*) FROM project_costs WHERE source = 'job'")
    client.post(costs, data={"action": "link_job", "ref": "7001"})
    assert db.scalar("SELECT COUNT(*) FROM project_costs WHERE source = 'job'") == 1

    # delivered: the project closes by itself; reopened by hand it stays open
    with db.connect() as conn:
        conn.execute("UPDATE industry_jobs SET status = 'delivered', completed_date = ? "
                     "WHERE job_id = 7001", (now,))
    assert "concluso il" in client.get(f"{url}?tab=costi").text
    assert ind.get_project(db, pid)["closed_at"] == now
    client.post(costs, data={"action": "reopen"})
    client.get(f"{url}?tab=costi")
    assert ind.get_project(db, pid)["closed_at"] is None

    # a second running project that builds Rifters makes new jobs ambiguous
    pid2 = ind.create_project(db, "Altri Rifter", "Test Sotiyo", None, True, False)
    ind.add_item(db, pid2, 587, 1)
    real_costs.start(db, pid2, month_start, 0.0)
    real_costs.remember_plan(db, pid2, plan)
    with db.connect() as conn:
        conn.execute("INSERT INTO industry_jobs(job_id, character_id, activity_id, product_type_id, "
                     "runs, cost, status, start_date) VALUES (7003, ?, 1, 587, 1, 1000, 'active', ?)",
                     (MAIN, now))
    page = client.get(f"{url}?tab=costi").text
    assert "anche un altro progetto" in page
    assert not db.scalar("SELECT COUNT(*) FROM project_costs WHERE ref_id = 7003")

    # move the Rifter job to the other project: it stays there, not linked back
    assert "Sposta in…" in page and "Altri Rifter" in page
    job_entry = db.scalar("SELECT id FROM project_costs WHERE source = 'job' AND ref_id = 7001")
    client.post(costs, data={"action": "move", "entry": str(job_entry), "to": str(pid2)})
    assert db.scalar("SELECT project_id FROM project_costs WHERE id = ?", (job_entry,)) == pid2
    client.get(f"{url}?tab=costi")
    assert db.scalar("SELECT COUNT(*) FROM project_costs WHERE ref_id = 7001") == 1
    assert not real_costs.move_entry(db, pid, job_entry, pid2)  # no longer in this project
    # moving it back clears the "not again" mark of the project it returns to
    assert real_costs.move_entry(db, pid2, job_entry, pid)
    assert ("job", 7001) not in real_costs._dismissed(db, pid)
    # to a project not tracked yet: tracking starts on the entry's date
    pid3 = ind.create_project(db, "Non monitorato", "Test Sotiyo", None, True, False)
    assert "non monitorato: parte da questa voce" in client.get(f"{url}?tab=costi").text
    assert real_costs.move_entry(db, pid, job_entry, pid3)
    started = ind.get_project(db, pid3)["started_at"]
    assert started and started[:10] == db.scalar(
        "SELECT date FROM project_costs WHERE id = ?", (job_entry,))[:10]
    # the start date can be moved later
    client.post(costs, data={"action": "start_date", "date": "2026-01-15"})
    assert ind.get_project(db, pid)["started_at"] == "2026-01-15T00:00:00Z"
    ind.delete_project(db, pid)
    assert not db.scalar("SELECT COUNT(*) FROM project_costs WHERE project_id = ?", (pid,))


def _add_asset(db, item_id, type_id, location_id, quantity, flag="Hangar", cid=MAIN):
    with db.connect() as conn:
        conn.execute("INSERT INTO assets(item_id, character_id, type_id, location_id,"
                     " location_flag, quantity) VALUES (?, ?, ?, ?, ?, ?)",
                     (item_id, cid, type_id, location_id, flag, quantity))


def test_bill_of_materials_stock_in_saved_structures(ienv, sde):
    db = ienv["db"]
    with db.connect() as conn:
        conn.execute("DELETE FROM assets")
    yard = SOTIYO.model_copy(update={"structure_id": 1035000000001})
    manual = SOTIYO.model_copy(update={"name": "No id"})
    facilities = {"test sotiyo": yard, "no id": manual}
    _add_asset(db, 9001, 34, 1035000000001, 100)                    # in the hangar
    _add_asset(db, 9002, 17366, 1035000000001, 1)                   # a container there
    _add_asset(db, 9003, 34, 9002, 50, flag="Unlocked", cid=ALT)    # inside it
    _add_asset(db, 9004, 34, 60003760, 100000)                      # elsewhere: ignored
    _add_asset(db, 9005, 35, 9006, 7, flag="HiSlot0")               # fitted: ignored
    _add_asset(db, 9006, 587, 1035000000001, 1)
    stock = ind.facility_stock(db, facilities)
    assert stock["totals"] == {34: 150, 17366: 1, 587: 1}
    assert stock["where"][34] == {"Test Sotiyo": 150}
    assert stock["unmatched"] == ["No id"] and stock["places"] == ["Test Sotiyo"]

    pid = ind.create_project(db, "BOM", "Test Sotiyo", None, True, False)
    ind.add_item(db, pid, 587, 1)
    plan = ind.build_plan(db, sde, ind.get_project(db, pid), facilities, {})
    rows = {r["type_id"]: r for r in plan["raw"]}
    trit = rows[34]
    assert trit["have"] == 150 and trit["missing"] == max(trit["quantity"] - 150, 0)
    assert rows[35]["have"] == 0 and rows[35]["missing"] == rows[35]["quantity"]
    assert plan["raw_missing_value"] == pytest.approx(sum(r["missing_value"] for r in plan["raw"]))
    assert plan["stock"]["known"]


def test_bill_of_materials_page_and_multibuy(iweb, ienv):
    client, store_path = iweb
    db = ienv["db"]
    FacilityStore(store_path).save(SOTIYO.model_copy(update={"structure_id": 1035000000001}))
    with db.connect() as conn:
        conn.execute("DELETE FROM assets")
    _add_asset(db, 9001, 34, 1035000000001, 10**9)   # all the Tritanium needed
    pid = ind.create_project(db, "BOM", "Test Sotiyo", None, True, False)
    ind.add_item(db, pid, 587, 1)
    r = client.get(f"/industria/progetti/{pid}")
    assert "Necessari" in r.text and "Mancano" in r.text and "Copia per Multibuy" in r.text
    assert 'class="covered"' in r.text
    box = r.text.split(f'id="multibuy-{pid}"', 1)[1].split("</textarea>", 1)[0]
    lines = box.split(">", 1)[1].splitlines()
    assert lines and all(not ln.startswith("Tritanium") for ln in lines)
    assert any(ln.startswith("Pyerite ") for ln in lines)

    with db.connect() as conn:
        conn.execute("DELETE FROM assets")
    r = client.get(f"/industria/progetti/{pid}")
    assert "esi-assets.read_assets.v1" in r.text
