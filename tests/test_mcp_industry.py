"""Smoke tests for the industry MCP tools with ESI mocked out."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import mcp_server
from eve_esi.facilities import FacilityStore
from eve_esi.sde import SDE

FIXTURES = Path(__file__).parent / "fixtures" / "sde"


class FakeClient:
    def get(self, path, authenticated=True, params=None):
        if path == "/industry/systems/":
            return [{"solar_system_id": 30002053, "cost_indices": [
                {"activity": "manufacturing", "cost_index": 0.05},
                {"activity": "reaction", "cost_index": 0.02}]}]
        if path == "/markets/prices/":
            return [{"type_id": 34, "adjusted_price": 4.0}, {"type_id": 35, "adjusted_price": 10.0},
                    {"type_id": 36, "adjusted_price": 50.0}]
        if path.startswith("/universe/systems/"):
            return {"name": "Hek", "security_status": 0.3}
        raise AssertionError(path)

    def post(self, path, json_data=None, authenticated=True):
        return {"systems": [{"id": 30002053, "name": "Hek"}]}

    def get_paginated(self, path, authenticated=True, params=None):
        prices = {34: 5.0, 35: 10.0, 36: 60.0, 587: 400_000.0}
        return [{"price": prices[params["type_id"]], "is_buy_order": False}]


@pytest.fixture(autouse=True)
def patched(tmp_path, monkeypatch):
    sde = SDE.from_directory(FIXTURES, release="test")
    monkeypatch.setattr(mcp_server, "_get_sde", lambda: sde)
    monkeypatch.setattr(mcp_server, "_facility_store", FacilityStore(tmp_path / "f.json"))
    monkeypatch.setattr(mcp_server, "_get_public_client", lambda: FakeClient())
    monkeypatch.setattr(mcp_server, "_public_cache", {})

    def no_char(character_id=None):
        raise RuntimeError("no characters")
    monkeypatch.setattr(mcp_server, "_get_client", no_char)


def test_find_blueprint():
    out = json.loads(mcp_server.find_blueprint("Rifter"))
    assert out["blueprint_type_id"] == 691
    assert out["activities"]["manufacturing"]["materials"][0]["name"] == "Tritanium"


def test_facility_and_full_calculation():
    saved = json.loads(mcp_server.save_industry_facility(
        name="Home", solar_system="Hek", structure_type="Raitaru", tax_rate=1.0,
        rigs=["Standup M-Set Basic Small Ship Manufacturing Material Efficiency I",
              "Standup M-Set Basic Small Ship Manufacturing Time Efficiency I"]))
    assert saved["security_class"] == "lowsec"
    assert [r["type_id"] for r in saved["rigs"]] == [43920, 43921]

    out = json.loads(mcp_server.calculate_industry_job(
        "Rifter", runs=10, me=10, te=20, facility="home", price_source="sell"))
    assert out["job_cost"]["total"] == pytest.approx(185229.25)
    assert out["time_seconds"] == 17201
    assert out["modifiers"]["skills_note"]
    assert out["economics"]["revenue"] == 4_000_000.0


def test_cost_index_tool():
    out = json.loads(mcp_server.get_system_cost_index("Hek"))
    assert out["cost_indices"]["manufacturing"] == 0.05


def test_unknown_facility():
    assert "error" in json.loads(mcp_server.calculate_industry_job("Rifter", facility="nope"))
