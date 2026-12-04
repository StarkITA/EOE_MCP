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
from concurrent.futures import ThreadPoolExecutor, wait
from typing import Any, Optional

from eve_esi.client import ESIClient, ESIError

PLAYER_STRUCTURE_MIN_ID = 1_000_000_000_000
INFO_TTL = 24 * 3600
DENIED_TTL = 3600
MAX_WORKERS = 8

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
    client: ESIClient, system_name: str, include_assets: bool, warnings: list[str],
    pool: ThreadPoolExecutor, deadline: float,
) -> dict[int, set[str]]:
    def from_search() -> list[int]:
        try:
            return search_structures(client, system_name)
        except ESIError as e:
            if e.status_code in (401, 403):
                warnings.append(
                    "Structure search unavailable: log the character in again with scope "
                    "esi-search.search_structures.v1 to find every structure you can dock at."
                )
            else:
                warnings.append(f"Structure search failed: {e}")
            return []

    def from_jobs() -> list[int]:
        try:
            params = {"include_completed": "true"}
            jobs = client.get(f"/characters/{client.character_id}/industry/jobs/", params=params) or []
        except ESIError:
            return []
        return [j.get(k) for j in jobs for k in ("facility_id", "station_id")]

    def from_assets() -> list[int]:
        try:
            items = client.get_paginated(f"/characters/{client.character_id}/assets/")
        except ESIError:
            return []
        return list({i.get("location_id") for i in items})

    sources = {"search": pool.submit(from_search), "industry_jobs": pool.submit(from_jobs)}
    if include_assets:
        sources["assets"] = pool.submit(from_assets)

    candidates: dict[int, set[str]] = {}
    for source, future in sources.items():
        try:
            found = future.result(timeout=max(0.0, deadline - time.monotonic()))
        except Exception:  # noqa: BLE001 - timeout: skip this source
            warnings.append(f"Timed out reading {source.replace('_', ' ')}.")
            continue
        for sid in found:
            if isinstance(sid, int) and sid >= PLAYER_STRUCTURE_MIN_ID:
                candidates.setdefault(sid, set()).add(source)
    return candidates


def find_structures_in_system(
    client: ESIClient,
    system_id: int,
    system_name: str,
    include_assets: bool = False,
    include_corporation: bool = True,
    timeout: float = 40.0,
) -> dict[str, Any]:
    """Player structures in ``system_id`` visible to the client's character.

    Returns {"structures": {structure_id: row}, "inaccessible": int, "warnings": [...]}.
    Rows: structure_id, name, type_id, owner_id, solar_system_id, found_via,
    and services/state when they come from the corporation's own structures.
    Lookups run in parallel; after ``timeout`` seconds the structures resolved so
    far are returned with a warning.
    """
    warnings: list[str] = []
    rows: dict[int, dict[str, Any]] = {}
    pool = ThreadPoolExecutor(max_workers=MAX_WORKERS)
    try:
        return _find(client, system_id, system_name, include_assets, include_corporation,
                     time.monotonic() + timeout, pool, warnings, rows)
    finally:
        # Don't wait for lookups still running after the deadline.
        pool.shutdown(wait=False, cancel_futures=True)


def _corporation_rows(client: ESIClient, system_id: int) -> dict[int, dict[str, Any]]:
    try:
        corp_id = client.get(f"/characters/{client.character_id}/", authenticated=False)["corporation_id"]
        corp_structures = get_corporation_structures(client, corp_id)
    except (ESIError, KeyError, TypeError):
        return {}  # no role/scope: normal for most characters
    rows = {}
    for s in corp_structures:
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
    return rows


def _find(
    client: ESIClient, system_id: int, system_name: str, include_assets: bool,
    include_corporation: bool, deadline: float, pool: ThreadPoolExecutor,
    warnings: list[str], rows: dict[int, dict[str, Any]],
) -> dict[str, Any]:
    corp_future = pool.submit(_corporation_rows, client, system_id) if include_corporation else None
    candidates = _candidate_ids(client, system_name, include_assets, warnings, pool, deadline)
    if corp_future is not None:
        try:
            rows.update(corp_future.result(timeout=max(0.0, deadline - time.monotonic())))
        except Exception:  # noqa: BLE001 - timeout or unexpected error: skip corp data
            pass

    inaccessible = 0
    pending = {}
    for sid, sources in candidates.items():
        if sid in rows:
            rows[sid]["found_via"] = sorted(set(rows[sid]["found_via"]) | sources)
        else:
            pending[pool.submit(get_structure, client, sid)] = (sid, sources)
    done, not_done = wait(pending, timeout=max(0.0, deadline - time.monotonic()))
    for future in not_done:
        future.cancel()
    if not_done:
        warnings.append(f"Timed out: {len(not_done)} structure(s) not checked; ask again "
                        "(results are cached, so the next call is faster).")
    for future in done:
        sid, sources = pending[future]
        try:
            info = future.result()
        except ESIError as e:
            warnings.append(f"Structure {sid}: {e}")
            continue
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
    station_ids = system.get("stations", [])
    if not station_ids:
        return []
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        infos = list(pool.map(
            lambda sid: client.get(f"/universe/stations/{sid}/", authenticated=False), station_ids))
    return [{
        "station_id": sid,
        "name": info.get("name"),
        "type_id": info.get("type_id"),
        "owner_id": info.get("owner"),
        "services": info.get("services", []),
    } for sid, info in zip(station_ids, infos)]
