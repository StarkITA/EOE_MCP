"""Structure discovery: find player structures and NPC stations in a solar system.

ESI has no "structures in system" endpoint, and structure details are only
visible to characters with docking access. So candidates are collected from
several sources a character can see, then resolved and filtered by system:

    - structure search by name (structure names start with the system name)
      -> needs scope esi-search.search_structures.v1
    - facilities of the character's industry jobs (incl. completed)
    - locations of the character's assets
    - the corporation's own structures (with services)
      -> needs esi-corporations.read_structures.v1 and the Station Manager role
"""

from __future__ import annotations

import time
from typing import Any, Optional

from eve_esi.client import ESIClient, ESIError

PLAYER_STRUCTURE_MIN_ID = 1_000_000_000_000
INFO_TTL = 24 * 3600
DENIED_TTL = 3600

# structure_id -> (timestamp, info); structure info is the same for every character
_info_cache: dict[int, tuple[float, dict[str, Any]]] = {}
# (character_id, structure_id) -> timestamp of a 403
_denied_cache: dict[tuple[int, int], float] = {}


def clear_cache() -> None:
    _info_cache.clear()
    _denied_cache.clear()


def search_structures(client: ESIClient, text: str) -> list[int]:
    """Structures whose name contains ``text`` that the character can access."""
    result = client.get(
        f"/characters/{client.character_id}/search/",
        params={"categories": "structure", "search": text, "strict": "false"},
    )
    return list((result or {}).get("structure", []))


def get_public_structures(client: ESIClient, service: Optional[str] = None) -> list[int]:
    """IDs of public structures; ``service`` may be 'market' or 'manufacturing_basic'."""
    params = {"filter": service} if service else None
    return client.get("/universe/structures/", authenticated=False, params=params)


def get_corporation_structures(client: ESIClient, corporation_id: int) -> list[dict[str, Any]]:
    """Structures owned by the corporation (needs director/Station Manager role)."""
    return client.get_paginated(f"/corporations/{corporation_id}/structures/")


def get_structure(client: ESIClient, structure_id: int) -> Optional[dict[str, Any]]:
    """Cached /universe/structures/{id}; None when this character has no access."""
    now = time.time()
    hit = _info_cache.get(structure_id)
    if hit and now - hit[0] < INFO_TTL:
        return hit[1]
    key = (client.character_id, structure_id)
    if key in _denied_cache and now - _denied_cache[key] < DENIED_TTL:
        return None
    try:
        info = client.get(f"/universe/structures/{structure_id}/")
    except ESIError as e:
        if e.status_code in (401, 403, 404):
            _denied_cache[key] = now
            return None
        raise
    _info_cache[structure_id] = (now, info)
    return info


def _candidate_ids(
    client: ESIClient, system_name: str, include_assets: bool, warnings: list[str]
) -> dict[int, set[str]]:
    candidates: dict[int, set[str]] = {}

    def add(sid: Any, source: str) -> None:
        if isinstance(sid, int) and sid >= PLAYER_STRUCTURE_MIN_ID:
            candidates.setdefault(sid, set()).add(source)

    try:
        for sid in search_structures(client, system_name):
            add(sid, "search")
    except ESIError as e:
        if e.status_code in (401, 403):
            warnings.append(
                "Structure search unavailable: log the character in again with scope "
                "esi-search.search_structures.v1 to find every structure you can dock at."
            )
        else:
            warnings.append(f"Structure search failed: {e}")

    try:
        params = {"include_completed": "true"}
        for job in client.get(f"/characters/{client.character_id}/industry/jobs/", params=params) or []:
            add(job.get("facility_id"), "industry_jobs")
            add(job.get("station_id"), "industry_jobs")
    except ESIError:
        pass

    if include_assets:
        try:
            for item in client.get_paginated(f"/characters/{client.character_id}/assets/"):
                add(item.get("location_id"), "assets")
        except ESIError:
            pass
    return candidates


def find_structures_in_system(
    client: ESIClient,
    system_id: int,
    system_name: str,
    include_assets: bool = True,
    include_corporation: bool = True,
) -> dict[str, Any]:
    """Player structures in ``system_id`` visible to the client's character.

    Returns {"structures": {structure_id: row}, "inaccessible": int, "warnings": [...]}.
    Rows: structure_id, name, type_id, owner_id, solar_system_id, found_via,
    and services/state when they come from the corporation's own structures.
    """
    warnings: list[str] = []
    rows: dict[int, dict[str, Any]] = {}

    if include_corporation:
        try:
            corp_id = client.get(f"/characters/{client.character_id}/", authenticated=False)["corporation_id"]
            for s in get_corporation_structures(client, corp_id):
                if s.get("system_id") != system_id:
                    continue
                rows[s["structure_id"]] = {
                    "structure_id": s["structure_id"],
                    "name": s.get("name"),
                    "type_id": s.get("type_id"),
                    "owner_id": s.get("corporation_id", corp_id),
                    "solar_system_id": system_id,
                    "state": s.get("state"),
                    "services": [{"name": sv["name"], "state": sv["state"]} for sv in s.get("services", [])],
                    "found_via": ["corporation"],
                }
        except (ESIError, KeyError, TypeError):
            pass  # no role/scope: normal for most characters

    inaccessible = 0
    for sid, sources in _candidate_ids(client, system_name, include_assets, warnings).items():
        if sid in rows:
            rows[sid]["found_via"] = sorted(set(rows[sid]["found_via"]) | sources)
            continue
        info = get_structure(client, sid)
        if info is None:
            inaccessible += 1
            continue
        if info.get("solar_system_id") != system_id:
            continue
        rows[sid] = {
            "structure_id": sid,
            "name": info.get("name"),
            "type_id": info.get("type_id"),
            "owner_id": info.get("owner_id"),
            "solar_system_id": system_id,
            "found_via": sorted(sources),
        }
    return {"structures": rows, "inaccessible": inaccessible, "warnings": warnings}


def get_npc_stations(client: ESIClient, system_id: int) -> list[dict[str, Any]]:
    """NPC stations in a system with type, owner and services (public)."""
    system = client.get(f"/universe/systems/{system_id}/", authenticated=False)
    stations = []
    for station_id in system.get("stations", []):
        info = client.get(f"/universe/stations/{station_id}/", authenticated=False)
        stations.append({
            "station_id": station_id,
            "name": info.get("name"),
            "type_id": info.get("type_id"),
            "owner_id": info.get("owner"),
            "services": info.get("services", []),
        })
    return stations
