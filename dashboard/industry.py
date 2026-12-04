"""Industry section: facility profiles (shared with the MCP), projects and build plans.

Reuses the MCP's industry code: facility profiles live in facilities.json
(eve_esi.facilities), the SDE cache in sde_cache/ (eve_esi.sde) and every job
is computed with eve_esi.industry_calc.calculate_job, so the dashboard and the
MCP give the same numbers.
"""

from __future__ import annotations

import math
import threading
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from eve_esi import industry_calc
from eve_esi.facilities import (
    STRUCTURE_TYPES,
    TAX_KINDS,
    FacilityProfile,
    FacilityStore,
    rig_activity,
)
from eve_esi.sde import SDE, SDEError, SDEManager

from dashboard.db import Database

TAX_LABELS = {
    "manufacturing": "Manufacture",
    "capital_manufacturing": "Capital manufacture",
    "supercapital_manufacturing": "Supercapital manufacture",
    "reaction": "Reazioni",
}
# Which tax fields make sense per structure (guess from which service modules
# each hull can fit: capital shipyard on Azbel/Sotiyo/Fortizar/Keepstar,
# supercapital on Sotiyo/Keepstar, reactors on refineries).
TAX_KINDS_BY_STRUCTURE = {
    "npc_station": ["manufacturing"],
    "raitaru": ["manufacturing"],
    "astrahus": ["manufacturing"],
    "azbel": ["manufacturing", "capital_manufacturing"],
    "fortizar": ["manufacturing", "capital_manufacturing"],
    "sotiyo": ["manufacturing", "capital_manufacturing", "supercapital_manufacturing"],
    "keepstar": ["manufacturing", "capital_manufacturing", "supercapital_manufacturing"],
    "athanor": ["manufacturing", "reaction"],
    "tatara": ["manufacturing", "reaction"],
}
RIG_SIZE_BY_STRUCTURE = {
    "raitaru": "M-Set", "astrahus": "M-Set", "athanor": "M-Set",
    "azbel": "L-Set", "fortizar": "L-Set", "tatara": "L-Set",
    "sotiyo": "XL-Set", "keepstar": "XL-Set",
}
RIG_SLOTS = 3
ADVANCED_META_GROUPS = {2, 14}

_sde_lock = threading.Lock()
_sde_manager: Optional[SDEManager] = None


def get_sde() -> SDE:
    """The shared SDE cache (downloaded on first use, checked once a day)."""
    global _sde_manager
    with _sde_lock:
        if _sde_manager is None:
            _sde_manager = SDEManager()
        return _sde_manager.get()


def sde_status() -> dict[str, Any]:
    global _sde_manager
    with _sde_lock:
        if _sde_manager is None:
            _sde_manager = SDEManager()
        return _sde_manager.status()


_products_cache: dict[int, list[tuple[str, str, int, str]]] = {}


def buildable_products(sde: SDE) -> list[tuple[str, str, int, str]]:
    """(lower name, name, type_id, activity) of every published product that a
    blueprint manufactures or a formula reacts, sorted by name. Cached per SDE."""
    key = id(sde)
    if key not in _products_cache:
        out = []
        for bp in sde.blueprints.values():
            for activity in ("manufacturing", "reaction"):
                for p in bp.get(activity, {}).get("products", [])[:1]:
                    t = sde.types.get(int(p["typeID"]))
                    if t is not None and t.published:
                        out.append((t.name.lower(), t.name, t.type_id, activity))
        _products_cache.clear()
        _products_cache[key] = sorted(set(out))
    return _products_cache[key]


def search_products(sde: SDE, text: str, limit: int = 20) -> list[dict[str, Any]]:
    """Buildable products matching text (case-insensitive): names starting
    with it first, then names containing it."""
    needle = text.strip().lower()
    if len(needle) < 2:
        return []
    starts, contains = [], []
    for low, name, tid, activity in buildable_products(sde):
        if low.startswith(needle):
            starts.append((name, tid, activity))
        elif needle in low:
            contains.append((name, tid, activity))
        if len(starts) >= limit:
            break
    return [{"name": n, "type_id": t, "activity": a} for n, t, a in (starts + contains)[:limit]]


def search_systems(db: Database, text: str, limit: int = 15) -> list[dict[str, Any]]:
    """Solar systems whose name starts with text, then contains it (case-insensitive)."""
    needle = text.strip()
    if len(needle) < 2:
        return []
    esc = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    rows = db.query(
        """SELECT id, name, CASE WHEN name LIKE ? ESCAPE '\\' THEN 0 ELSE 1 END AS rank
           FROM solar_systems WHERE name LIKE ? ESCAPE '\\'
           ORDER BY rank, name LIMIT ?""", (f"{esc}%", f"%{esc}%", limit))
    return [{"id": r["id"], "name": r["name"]} for r in rows]


def facility_store() -> FacilityStore:
    return FacilityStore()


def structure_type_for(type_id: Optional[int]) -> Optional[str]:
    for key, spec in STRUCTURE_TYPES.items():
        if spec["type_id"] and spec["type_id"] == type_id:
            return key
    return None


def rig_options(sde: SDE) -> dict[str, list[str]]:
    """Engineering/reprocessing Standup rig names per rig size (M-Set, L-Set, XL-Set)."""
    out: dict[str, list[str]] = {"M-Set": [], "L-Set": [], "XL-Set": []}
    for t in sde.types.values():
        if not t.published or not t.name.startswith("Standup "):
            continue
        if sde.categories.get(sde.category_id(t.type_id) or -1) != "Structure Module":
            continue
        if rig_activity(t.name) == "other":
            continue
        for size in out:
            if f" {size} " in f" {t.name} ":
                out[size].append(t.name)
    return {k: sorted(v) for k, v in out.items()}


def facility_view(sde: Optional[SDE], f: FacilityProfile) -> dict[str, Any]:
    kinds = TAX_KINDS_BY_STRUCTURE.get(f.structure_type, list(TAX_KINDS))
    return {
        "profile": f,
        "security_class": f.security_class,
        "taxes": [(k, TAX_LABELS[k], f.tax_for(k), k in f.tax_rates) for k in kinds],
        "rigs": [industry_calc.describe_rig(sde, r, f.security_class) for r in f.rigs],
        "hull": industry_calc._hull_bonuses(sde, f.structure_type),
    }


# ── owned blueprints ────────────────────────────────────────────

@dataclass
class OwnedBlueprint:
    item_id: int
    character_id: int
    character_name: str
    type_id: int
    is_original: bool
    me: int
    te: int
    runs: int
    location: str


def owned_blueprints(db: Database) -> dict[int, list[OwnedBlueprint]]:
    rows = db.query(
        """SELECT b.*, c.name AS character_name FROM blueprints b
           JOIN characters c ON c.character_id = b.character_id""")
    parent = {r["item_id"]: r["location_id"] for r in db.query(
        "SELECT item_id, location_id FROM assets")}
    names = {r["id"]: r["name"] for r in db.query("SELECT id, name FROM names")}

    def root(loc: Optional[int]) -> Optional[int]:
        for _ in range(20):
            if loc in parent:
                loc = parent[loc]
            else:
                break
        return loc

    out: dict[int, list[OwnedBlueprint]] = defaultdict(list)
    for r in rows:
        loc = root(r["location_id"])
        out[r["type_id"]].append(OwnedBlueprint(
            item_id=r["item_id"], character_id=r["character_id"],
            character_name=r["character_name"], type_id=r["type_id"],
            is_original=r["quantity"] != -2, me=r["me"] or 0, te=r["te"] or 0,
            runs=r["runs"] if r["runs"] is not None else -1,
            location=names.get(loc, f"#{loc}") if loc else ""))
    return out


# ── projects ────────────────────────────────────────────────────

def list_projects(db: Database) -> list[dict]:
    return [dict(r) for r in db.query(
        """SELECT p.*, COUNT(i.id) AS n_items FROM projects p
           LEFT JOIN project_items i ON i.project_id = p.id
           GROUP BY p.id ORDER BY p.created_at DESC""")]


def get_project(db: Database, project_id: int) -> Optional[dict]:
    row = db.one("SELECT * FROM projects WHERE id = ?", (project_id,))
    if row is None:
        return None
    p = dict(row)
    p["items"] = [dict(r) for r in db.query(
        "SELECT * FROM project_items WHERE project_id = ? ORDER BY id", (project_id,))]
    return p


def create_project(db: Database, name: str, manufacturing_facility: Optional[str],
                   reaction_facility: Optional[str], build_components: bool,
                   build_reactions: bool, notes: str = "") -> int:
    with db.connect() as conn:
        cur = conn.execute(
            """INSERT INTO projects(name, manufacturing_facility, reaction_facility,
               build_components, build_reactions, notes, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (name, manufacturing_facility or None, reaction_facility or None,
             int(build_components), int(build_reactions), notes,
             datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))
        return int(cur.lastrowid)


def update_project(db: Database, project_id: int, **fields: Any) -> None:
    allowed = {"name", "manufacturing_facility", "reaction_facility", "build_components",
               "build_reactions", "notes"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return
    with db.connect() as conn:
        conn.execute(f"UPDATE projects SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                     (*sets.values(), project_id))


def delete_project(db: Database, project_id: int) -> None:
    with db.connect() as conn:
        conn.execute("DELETE FROM project_items WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))


def add_item(db: Database, project_id: int, type_id: int, quantity: int) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO project_items(project_id, type_id, quantity) VALUES (?, ?, ?)",
                     (project_id, type_id, quantity))


def remove_item(db: Database, project_id: int, item_id: int) -> None:
    with db.connect() as conn:
        conn.execute("DELETE FROM project_items WHERE id = ? AND project_id = ?",
                     (item_id, project_id))


# ── build plan ──────────────────────────────────────────────────

@dataclass
class Job:
    blueprint_type_id: int
    product_type_id: int
    activity: str
    depth: int
    quantity_needed: int = 0
    runs: int = 0
    me: int = 0
    te: int = 0
    me_source: str = ""
    result: dict = field(default_factory=dict)


def build_plan(db: Database, sde: SDE, project: dict, facilities: dict[str, FacilityProfile],
               owned: dict[int, list[OwnedBlueprint]]) -> dict[str, Any]:
    """Expand the project into jobs, blueprints and raw materials.

    Final products are always built. Intermediate materials are built when
    they have a blueprint and the project builds that kind (components =
    manufacturing, reactions). Quantities are aggregated across the tree: a
    type is expanded only after every job that consumes it, so its runs cover
    the total demand.
    """
    mfg = facilities.get((project.get("manufacturing_facility") or "").lower())
    rx = facilities.get((project.get("reaction_facility") or "").lower())
    roots = {}
    for it in project["items"]:
        roots[it["type_id"]] = roots.get(it["type_id"], 0) + it["quantity"]

    def buildable(type_id: int, is_root: bool) -> Optional[dict]:
        bp = sde.get_blueprint(type_id)
        if bp is None or bp["activity"] is None or bp["product_type_id"] != type_id:
            return None
        if is_root:
            return bp
        if bp["activity"] == "manufacturing" and project.get("build_components"):
            return bp
        if bp["activity"] == "reaction" and project.get("build_reactions"):
            return bp
        return None

    # Longest distance from a root, so consumers are always processed first.
    depth: dict[int, int] = {}
    bps: dict[int, dict] = {}

    def visit(type_id: int, d: int, is_root: bool, stack: frozenset) -> None:
        bp = buildable(type_id, is_root)
        if bp is None or type_id in stack:
            return
        bps[type_id] = bp
        if depth.get(type_id, -1) >= d:
            return
        depth[type_id] = d
        for m in bp["activities"][bp["activity"]].get("materials", []):
            visit(int(m["typeID"]), d + 1, False, stack | {type_id})

    for tid in roots:
        visit(tid, 0, True, frozenset())

    demand: dict[int, int] = defaultdict(int, roots)
    cost_index = _cost_indices(db)
    adjusted = {r["type_id"]: r["adjusted_price"] or 0.0
                for r in db.query("SELECT type_id, adjusted_price FROM prices")}
    jobs: list[Job] = []
    for type_id in sorted(depth, key=lambda t: depth[t]):
        bp = bps[type_id]
        activity = bp["activity"]
        act = bp["activities"][activity]
        per_run = int(act["products"][0]["quantity"])
        job = Job(bp["blueprint_type_id"], type_id, activity, depth[type_id],
                  quantity_needed=demand[type_id])
        job.runs = max(1, math.ceil(demand[type_id] / per_run))
        job.me, job.te, job.me_source = _blueprint_efficiency(
            owned.get(bp["blueprint_type_id"], []), activity)
        facility = rx if activity == "reaction" else mfg
        ci = cost_index.get((facility.solar_system_id, activity), 0.0) if facility else None
        job.result = industry_calc.calculate_job(
            sde, bp["blueprint_type_id"], runs=job.runs, me=job.me, te=job.te,
            facility=facility, cost_index=ci if facility else None,
            adjusted_prices=adjusted if facility else None)
        job.result["facility_name"] = facility.name if facility else None
        for m in job.result["materials"]:
            demand[m["type_id"]] += m["quantity"]
        jobs.append(job)

    built = set(depth)
    prices = {r["type_id"]: r["average_price"] or 0.0
              for r in db.query("SELECT type_id, average_price FROM prices")}
    raw = sorted(
        ({"type_id": t, "name": sde.type_name(t), "quantity": q,
          "value": q * prices.get(t, 0.0)} for t, q in demand.items() if t not in built),
        key=lambda r: -r["value"])

    blueprints = []
    for job in jobs:
        bp_id = job.blueprint_type_id
        have = owned.get(bp_id, [])
        bpos = sorted((b for b in have if b.is_original), key=lambda b: (-b.me, -b.te))
        bpcs = sorted((b for b in have if not b.is_original), key=lambda b: (-b.me, -b.runs))
        bpc_runs = sum(max(b.runs, 0) for b in bpcs)
        product = sde.types.get(job.product_type_id)
        tech2 = bool(product and product.meta_group_id in ADVANCED_META_GROUPS)
        if bpos:
            status, label = "ok", "BPO posseduto"
        elif tech2:
            status = "ok" if bpc_runs >= job.runs else "warn"
            label = (f"T2/T3: {bpc_runs} run da BPC" if bpcs else
                     "T2/T3: nessun BPC, serve invenzione")
        elif bpcs:
            status = "ok" if bpc_runs >= job.runs else "warn"
            label = f"Manca il BPO, BPC per {bpc_runs} run"
        else:
            status, label = "missing", "Manca il BPO"
        blueprints.append({
            "blueprint_type_id": bp_id, "name": sde.type_name(bp_id),
            "activity": job.activity, "runs": job.runs, "tech2": tech2,
            "bpos": bpos, "bpcs": bpcs, "bpc_runs": bpc_runs,
            "status": status, "label": label,
        })

    total_cost = sum(j.result.get("job_cost", {}).get("total", 0.0) for j in jobs)
    return {
        "jobs": jobs,
        "blueprints": blueprints,
        "raw": raw,
        "raw_value": sum(r["value"] for r in raw),
        "job_cost": total_cost,
        "missing_bpo": sum(1 for b in blueprints if b["status"] == "missing"),
        "manufacturing_facility": mfg,
        "reaction_facility": rx,
        "needs_reaction_facility": any(j.activity == "reaction" for j in jobs) and rx is None,
        "needs_manufacturing_facility": any(j.activity == "manufacturing" for j in jobs)
                                        and mfg is None,
    }


def _blueprint_efficiency(have: list[OwnedBlueprint], activity: str) -> tuple[int, int, str]:
    """ME/TE to plan with: best owned BPO, else best BPC, else 0/0."""
    if activity == "reaction":
        return 0, 0, "reazione"
    bpos = [b for b in have if b.is_original]
    if bpos:
        b = max(bpos, key=lambda b: (b.me, b.te))
        return b.me, b.te, f"BPO di {b.character_name}"
    if have:
        b = max(have, key=lambda b: (b.me, b.te))
        return b.me, b.te, f"BPC di {b.character_name}"
    return 0, 0, "nessun blueprint: ME/TE 0"


def _cost_indices(db: Database) -> dict[tuple[int, str], float]:
    return {(r["solar_system_id"], r["activity"]): r["cost_index"]
            for r in db.query("SELECT * FROM cost_indices")}


def find_structures(config: Any, character_ids: list[int], system: str,
                    timeout: float = 35.0) -> dict[str, Any]:
    """Structures in a solar system visible to any linked character, plus NPC stations.

    Same discovery as the MCP's list_structures tool (structure search,
    industry jobs, corporation structures), run for every character in parallel.
    """
    from concurrent.futures import ThreadPoolExecutor, wait

    from eve_esi.client import ESIClient, ESIError
    from eve_esi.endpoints import structures, universe

    public = ESIClient(config)
    system = system.strip()
    if system.isdigit():
        system_id = int(system)
    else:
        found = universe.resolve_ids(public, [system]).get("systems", [])
        if not found:
            raise ValueError(f"Sistema solare '{system}' non trovato")
        system_id = found[0]["id"]
    info = universe.get_system_info(public, system_id)
    sysinfo = {"id": system_id, "name": info.get("name"),
               "security_status": info.get("security_status", 0.0)}

    rows: dict[int, dict[str, Any]] = {}
    warnings: set[str] = set()
    pool = ThreadPoolExecutor(max_workers=min(len(character_ids), 4) or 1)
    futures = {pool.submit(structures.find_structures_in_system, ESIClient(config, cid),
                           system_id, sysinfo["name"], timeout=timeout): cid
               for cid in character_ids}
    npc_future = pool.submit(structures.get_npc_stations, public, system_id)
    done, not_done = wait(futures, timeout=timeout + 5)
    pool.shutdown(wait=False, cancel_futures=True)
    if not_done:
        warnings.add(f"{len(not_done)} personaggi non hanno risposto in tempo: riprova.")
    for fut in done:
        try:
            res = fut.result()
        except (ESIError, RuntimeError) as e:
            warnings.add(str(e))
            continue
        warnings.update(res["warnings"])
        for sid, row in res["structures"].items():
            merged = rows.setdefault(sid, dict(row))
            if "services" in row:
                merged["services"] = row["services"]
    try:
        npc = npc_future.result(timeout=5)
    except Exception:  # noqa: BLE001
        npc = []
    owner_ids = [r["owner_id"] for r in [*rows.values(), *npc] if r.get("owner_id")]
    try:
        owners = {n["id"]: n["name"] for n in universe.resolve_names(public, owner_ids)}
    except ESIError:
        owners = {}
    out = []
    for r in rows.values():
        out.append({"id": r["structure_id"], "name": r.get("name"), "type_id": r.get("type_id"),
                    "structure_type": structure_type_for(r.get("type_id")),
                    "owner": owners.get(r.get("owner_id"), ""),
                    "services": [s["name"] for s in r.get("services", [])
                                 if s.get("state") == "online"]})
    for r in npc:
        out.append({"id": r["station_id"], "name": r.get("name"), "type_id": r.get("type_id"),
                    "structure_type": "npc_station", "owner": owners.get(r.get("owner_id"), ""),
                    "services": []})
    out.sort(key=lambda r: (r["structure_type"] is None, r["structure_type"] == "npc_station",
                            r["name"] or ""))
    return {"system": sysinfo, "structures": out, "warnings": sorted(warnings)}


def system_info(config: Any, system_id: int) -> dict[str, Any]:
    from eve_esi.client import ESIClient
    from eve_esi.endpoints import universe
    info = universe.get_system_info(ESIClient(config), system_id)
    return {"id": system_id, "name": info.get("name"),
            "security_status": info.get("security_status", 0.0)}


def format_duration(seconds: Optional[float]) -> str:
    if not seconds:
        return "—"
    return industry_calc._format_duration(seconds)


__all__ = [
    "SDEError", "TAX_KINDS", "TAX_LABELS", "TAX_KINDS_BY_STRUCTURE", "RIG_SIZE_BY_STRUCTURE",
    "RIG_SLOTS", "get_sde", "sde_status", "facility_store", "structure_type_for",
    "rig_options", "facility_view", "owned_blueprints", "list_projects", "get_project",
    "create_project", "update_project", "delete_project", "add_item", "remove_item",
    "build_plan", "format_duration",
]


# ── blueprint catalogue and ME research ─────────────────────────

RESEARCH_ACTIVITY = "researching_material_efficiency"


def default_research_facility(facilities: dict[str, FacilityProfile]) -> Optional[FacilityProfile]:
    """A facility with a research rig, else an engineering complex, else none."""
    from dashboard.research import SCIENCE_HULLS
    fs = list(facilities.values())
    for f in fs:
        if any(r.activity == "research" for r in f.rigs):
            return f
    return next((f for f in fs if f.structure_type in SCIENCE_HULLS), None)


def default_manufacturing_facility(facilities: dict[str, FacilityProfile]) -> Optional[FacilityProfile]:
    from dashboard.research import SCIENCE_HULLS
    fs = list(facilities.values())
    for f in fs:
        if f.structure_type in SCIENCE_HULLS and any(r.activity == "manufacturing" for r in f.rigs):
            return f
    return next((f for f in fs if f.structure_type in SCIENCE_HULLS), None)


def research_context(db: Database) -> dict[str, Any]:
    return {
        "prices": {r["type_id"]: r["average_price"] or 0.0
                   for r in db.query("SELECT type_id, average_price FROM prices")},
        "adjusted": {r["type_id"]: r["adjusted_price"] or 0.0
                     for r in db.query("SELECT type_id, adjusted_price FROM prices")},
        "cost_index": _cost_indices(db),
    }


def analyse_blueprint(sde: SDE, ctx: dict[str, Any], blueprint_type_id: int, current_me: int,
                      research_facility: Optional[FacilityProfile],
                      manufacturing_facility: Optional[FacilityProfile], settings: Any):
    from dashboard.research import analyse_me
    ci = 0.0
    if research_facility is not None:
        ci = ctx["cost_index"].get((research_facility.solar_system_id, RESEARCH_ACTIVITY), 0.0)
    return analyse_me(sde, blueprint_type_id, current_me, prices=ctx["prices"],
                      adjusted=ctx["adjusted"], research_facility=research_facility,
                      research_cost_index=ci, manufacturing_facility=manufacturing_facility,
                      settings=settings)


def next_level_tip(analysis: Any, runs: int) -> str:
    """Tooltip for the recommended ME: what the level after it would take and give."""
    from dashboard.charts import isk
    if analysis.recommended >= 10:
        return f"ME {analysis.recommended}: già al massimo."
    nxt = next((lv for lv in analysis.levels if lv.level == analysis.recommended + 1), None)
    if nxt is None:
        return ""
    why = ("non si ripaga" if nxt.net <= 0 else
           f"rende {isk(nxt.isk_per_hour)} ISK/ora, sotto il minimo")
    return (f"Oltre ME {analysis.recommended}: ME {nxt.level} richiederebbe "
            f"{format_duration(nxt.seconds)} di ricerca in più.\n"
            f"Risparmio extra rispetto a ME {analysis.recommended}: {isk(nxt.savings_total)} ISK "
            f"su {runs} run ({isk(nxt.savings_per_run)} a run).\n"
            f"Costo del job {isk(nxt.cost)} ISK, netto {isk(nxt.net)} ISK: {why}.")


def blueprint_catalogue(db: Database, sde: Optional[SDE], owned: dict[int, list[OwnedBlueprint]],
                        research_facility: Optional[FacilityProfile],
                        manufacturing_facility: Optional[FacilityProfile],
                        settings: Any) -> list[dict[str, Any]]:
    """One row per blueprint type: its BPOs, its BPCs and the ME worth reaching."""
    ctx = research_context(db) if sde else None
    rows = []
    for type_id, items in owned.items():
        bpos = sorted((b for b in items if b.is_original), key=lambda b: (-b.me, -b.te))
        bpcs = sorted((b for b in items if not b.is_original), key=lambda b: (-b.me, -b.te, -b.runs))
        name = sde.type_name(type_id) if sde else db.scalar(
            "SELECT name FROM names WHERE id = ?", (type_id,), f"#{type_id}")
        analysis = None
        if sde and bpos:
            analysis = analyse_blueprint(sde, ctx, type_id, bpos[0].me, research_facility,
                                         manufacturing_facility, settings)
            if analysis.error:
                analysis = None
        todo_seconds = 0.0
        if analysis:
            todo_seconds = sum(lv.seconds for lv in analysis.levels if lv.level <= analysis.recommended)
        bp = sde.get_blueprint(type_id) if sde else None
        rows.append({
            "tip": next_level_tip(analysis, settings.expected_runs) if analysis else "",
            "type_id": type_id, "name": name, "bpos": bpos, "bpcs": bpcs,
            "bpc_runs": sum(max(b.runs, 0) for b in bpcs),
            "characters": sorted({b.character_name for b in items}),
            "activity": bp["activity"] if bp else None,
            "analysis": analysis,
            "to_research": bool(analysis and analysis.recommended > bpos[0].me),
            "todo_seconds": todo_seconds,
        })
    rows.sort(key=lambda r: (not r["bpos"], r["name"]))
    return rows
