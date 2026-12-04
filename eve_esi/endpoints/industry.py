"""Public industry endpoints: system cost indices and NPC facilities."""

from __future__ import annotations

from typing import Any

from eve_esi.client import ESIClient

COST_INDEX_ACTIVITIES = (
    "manufacturing",
    "researching_time_efficiency",
    "researching_material_efficiency",
    "copying",
    "invention",
    "reaction",
)


def get_industry_systems(client: ESIClient) -> list[dict[str, Any]]:
    """Get cost indices for all solar systems.

    Returns list of {solar_system_id, cost_indices: [{activity, cost_index}]}.
    """
    return client.get("/industry/systems/", authenticated=False)


def get_system_cost_indices(client: ESIClient, system_id: int) -> dict[str, float]:
    """Get the cost indices of one solar system as {activity: cost_index}.

    Systems with no recent industry activity are missing from ESI; for those
    every activity returns 0.0.
    """
    for entry in get_industry_systems(client):
        if entry.get("solar_system_id") == system_id:
            return {ci["activity"]: float(ci["cost_index"]) for ci in entry.get("cost_indices", [])}
    return {activity: 0.0 for activity in COST_INDEX_ACTIVITIES}


def get_industry_facilities(client: ESIClient) -> list[dict[str, Any]]:
    """Get public industry facilities (NPC stations and public structures)."""
    return client.get("/industry/facilities/", authenticated=False)


def get_adjusted_prices(client: ESIClient) -> dict[int, float]:
    """Get CCP adjusted prices (used for EIV) as {type_id: adjusted_price}."""
    prices = client.get("/markets/prices/", authenticated=False)
    return {p["type_id"]: float(p["adjusted_price"]) for p in prices if "adjusted_price" in p}
