"""Dashboard industry section: projects, blueprint status, facility profiles."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from eve_esi.facilities import FacilityProfile, FacilityStore, RigProfile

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
