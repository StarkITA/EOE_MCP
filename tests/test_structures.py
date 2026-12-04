from __future__ import annotations

import json

import pytest

import mcp_server
from eve_esi.client import ESIError
from eve_esi.endpoints import structures
from eve_esi.facilities import FacilityStore
from tests.test_mcp_industry import FIXTURES

SYSTEM = 30004345
RAITARU, ATHANOR_FOREIGN, ELSEWHERE, LOCKED, CORP_SOTIYO = (
    1_040_000_000_001, 1_040_000_000_002, 1_040_000_000_003, 1_040_000_000_004, 1_040_000_000_005)

STRUCTS = {
    RAITARU: {"name": "5LJ-MD - Factory", "type_id": 35825, "owner_id": 98000001, "solar_system_id": SYSTEM},
    ATHANOR_FOREIGN: {"name": "5LJ-MD - Moon", "type_id": 35835, "owner_id": 98000002, "solar_system_id": SYSTEM},
    ELSEWHERE: {"name": "Other - Keepstar", "type_id": 35834, "owner_id": 98000002, "solar_system_id": 30000001},
}


class FakeClient:
    def __init__(self, character_id=94951536, search_403=False, corp_ok=False):
        self.character_id = character_id
        self.search_403 = search_403
        self.corp_ok = corp_ok
        self.structure_calls = 0
        self.auth = None

    def get(self, path, authenticated=True, params=None):
        if path.endswith("/search/"):
            if self.search_403:
                raise ESIError(403, "missing scope")
            assert params["search"] == "5LJ-MD"
            return {"structure": [RAITARU, ATHANOR_FOREIGN]}
        if path.endswith("/industry/jobs/"):
            return [{"facility_id": ELSEWHERE, "station_id": ELSEWHERE}, {"facility_id": LOCKED}]
        if path.startswith("/universe/structures/"):
            self.structure_calls += 1
            sid = int(path.split("/")[3])
            if sid == LOCKED:
                raise ESIError(403, "Forbidden")
            return STRUCTS[sid]
        if path == f"/characters/{self.character_id}/":
            return {"corporation_id": 98000001}
        raise AssertionError(path)

    def get_paginated(self, path, authenticated=True, params=None):
        if path.endswith("/assets/"):
            return [{"location_id": RAITARU}, {"location_id": 60003760}]
        if path.endswith("/structures/"):
            if not self.corp_ok:
                raise ESIError(403, "role required")
            return [{"structure_id": CORP_SOTIYO, "name": "5LJ-MD - Sotiyo", "type_id": 35827,
                     "system_id": SYSTEM, "corporation_id": 98000001, "state": "shield_vulnerable",
                     "services": [{"name": "Manufacturing (Standard)", "state": "online"}]}]
        raise AssertionError(path)


@pytest.fixture(autouse=True)
def fresh_cache():
    structures.clear_cache()
    yield
    structures.clear_cache()


def test_find_structures_filters_by_system_and_merges_sources():
    client = FakeClient()
    out = structures.find_structures_in_system(client, SYSTEM, "5LJ-MD", include_assets=True)
    assert set(out["structures"]) == {RAITARU, ATHANOR_FOREIGN}
    assert out["structures"][RAITARU]["found_via"] == ["assets", "search"]
    assert out["inaccessible"] == 1
    assert out["warnings"] == []


def test_structure_info_and_denials_are_cached():
    client = FakeClient()
    structures.find_structures_in_system(client, SYSTEM, "5LJ-MD")
    calls = client.structure_calls
    structures.find_structures_in_system(client, SYSTEM, "5LJ-MD")
    assert client.structure_calls == calls


def test_missing_search_scope_warns():
    out = structures.find_structures_in_system(
        FakeClient(search_403=True), SYSTEM, "5LJ-MD", include_assets=True)
    assert set(out["structures"]) == {RAITARU}  # still found via assets
    assert "esi-search.search_structures.v1" in out["warnings"][0]


def test_corporation_structures_include_services():
    out = structures.find_structures_in_system(FakeClient(corp_ok=True), SYSTEM, "5LJ-MD")
    sotiyo = out["structures"][CORP_SOTIYO]
    assert sotiyo["services"][0]["name"] == "Manufacturing (Standard)"
    assert sotiyo["found_via"] == ["corporation"]


class PublicClient:
    def get(self, path, authenticated=True, params=None):
        if path == f"/universe/systems/{SYSTEM}/":
            return {"name": "5LJ-MD", "security_status": -0.2, "stations": []}
        raise AssertionError(path)

    def post(self, path, json_data=None, authenticated=True):
        if path == "/universe/ids/":
            return {"systems": [{"id": SYSTEM, "name": "5LJ-MD"}]}
        return [{"id": 98000001, "name": "My Corp"}, {"id": 98000002, "name": "Neighbours"}]


@pytest.fixture
def server(tmp_path, monkeypatch):
    from eve_esi.sde import SDE
    sde = SDE.from_directory(FIXTURES, release="test")
    client = FakeClient()
    monkeypatch.setattr(mcp_server, "_get_sde", lambda: sde)
    monkeypatch.setattr(mcp_server, "_facility_store", FacilityStore(tmp_path / "f.json"))
    monkeypatch.setattr(mcp_server, "_get_public_client", lambda: PublicClient())
    monkeypatch.setattr(mcp_server, "_get_client", lambda character_id=None: client)
    return client


def test_list_structures_tool_and_save_from_structure(server):
    out = json.loads(mcp_server.list_structures("5LJ-MD"))
    names = [s["name"] for s in out["structures"]]
    assert names == ["5LJ-MD - Factory", "5LJ-MD - Moon"]
    raitaru = out["structures"][0]
    assert raitaru["structure_type"] == "raitaru" and raitaru["owner_name"] == "My Corp"
    assert raitaru["type_name"] == "Raitaru"
    assert out["inaccessible_structures"]

    saved = json.loads(mcp_server.save_industry_facility(name="Factory", structure_id=RAITARU, tax_rate=2.0))
    assert saved["structure_type"] == "raitaru"
    assert saved["solar_system_name"] == "5LJ-MD" and saved["security_class"] == "nullsec"

    again = json.loads(mcp_server.list_structures("5LJ-MD"))
    assert again["structures"][0]["facility_profile"] == "Factory"


def test_save_requires_system_without_structure(server):
    assert "error" in json.loads(mcp_server.save_industry_facility(name="x"))


def test_slow_lookups_return_partial_results(monkeypatch):
    import time as _time

    class Slow(FakeClient):
        def get(self, path, authenticated=True, params=None):
            if path.startswith("/universe/structures/") and str(ATHANOR_FOREIGN) in path:
                _time.sleep(2)
            return super().get(path, authenticated, params)

    start = _time.monotonic()
    out = structures.find_structures_in_system(Slow(), SYSTEM, "5LJ-MD", timeout=0.5)
    assert _time.monotonic() - start < 1.5
    assert RAITARU in out["structures"] and ATHANOR_FOREIGN not in out["structures"]
    assert any("Timed out" in w for w in out["warnings"])
