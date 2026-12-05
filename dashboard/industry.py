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
    tax_kind,
)
from eve_esi.sde import SDE, SDEError, SDEManager

from dashboard.db import Database
from dashboard.i18n import N_, t

# EVE won't install a job longer than 30 days: an original (or a reaction
# formula) has no run limit, but runs are capped to what fits in that time.
MAX_JOB_SECONDS = 30 * 24 * 3600

TAX_LABELS = {
    "manufacturing": N_("Manufacture"),
    "capital_manufacturing": N_("Capital manufacture"),
    "supercapital_manufacturing": N_("Supercapital manufacture"),
    "reaction": N_("Reazioni"),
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
        "taxes": [(k, t(TAX_LABELS[k]), f.tax_for(k), k in f.tax_rates) for k in kinds],
        "rigs": [industry_calc.describe_rig(sde, r, f.security_class) for r in f.rigs],
        "hull": industry_calc._hull_bonuses(sde, f.structure_type),
    }


def estimate_prices(db: Database) -> dict[int, float]:
    """Unit prices for estimates, from the source chosen in Impostazioni."""
    return {r["type_id"]: r["price"] or 0.0
            for r in db.query("SELECT type_id, price FROM est_prices")}


PRICE_SIDES = {"buy": "Buy", "sell": "Sell", "split": "Split"}


def side_column(db: Database, side: Optional[str]) -> Optional[str]:
    """Janice column for a project's buy/sell/split switch, None if it doesn't apply.

    Keeps the immediate / top-5 choice of Impostazioni; needs Janice active.
    """
    from dashboard import pricing
    ps = pricing.load(db)
    if side not in PRICE_SIDES or not ps.use_janice:
        return None
    return f"{side}_{ps.janice_kind.split('_', 1)[1]}"


def side_prices(db: Database, column: str) -> dict[int, float]:
    from dashboard.db import JANICE_COLUMNS
    if column not in JANICE_COLUMNS:
        return {}
    return {r[0]: r[1] for r in db.query(
        f"SELECT type_id, {column} FROM janice_prices WHERE {column} > 0")}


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
               "build_reactions", "notes", "price_side"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return
    with db.connect() as conn:
        conn.execute(f"UPDATE projects SET {', '.join(f'{k} = ?' for k in sets)} WHERE id = ?",
                     (*sets.values(), project_id))


def delete_project(db: Database, project_id: int) -> None:
    with db.connect() as conn:
        conn.execute("DELETE FROM project_items WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM project_nodes WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM project_costs WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM project_cost_dismissed WHERE project_id = ?", (project_id,))
        conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))


def add_item(db: Database, project_id: int, type_id: int, quantity: int) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO project_items(project_id, type_id, quantity) VALUES (?, ?, ?)",
                     (project_id, type_id, quantity))


def set_item_quantity(db: Database, project_id: int, item_id: int, quantity: int) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE project_items SET quantity = ? WHERE id = ? AND project_id = ?",
                     (max(1, int(quantity)), item_id, project_id))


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
    facility_name: Optional[str] = None
    facility_auto: bool = False
    facility_reason: str = ""
    max_runs: int = 0       # blueprint maxProductionLimit (max runs of a copy)
    source: str = "bpo"     # "bpo": runs limited only by the 30-day job cap; "bpc": copies
    bpc_runs: int = 0       # runs per BPC when source == "bpc"
    batch: int = 0          # runs per job actually used, 0 = one job
    produced: int = 0
    materials_cost: float = 0.0
    install: float = 0.0
    bpc_cost: float = 0.0
    total_cost: float = 0.0
    unit_cost: float = 0.0
    skills: list = field(default_factory=list)     # [{"type_id", "name", "level"}]
    skill_status: str = "unknown"  # ok | missing | unknown (no character skills synced)
    capable: list = field(default_factory=list)    # names of characters that can run it
    skill_gaps: dict = field(default_factory=dict)  # character name -> ["Skill N (ha M)"]


# ── skills ──────────────────────────────────────────────────────

def character_skills(db: Database) -> dict[int, dict]:
    """{character_id: {"name", "skills": {skill_id: level}}} for characters with synced skills."""
    names = {r["character_id"]: r["name"] for r in db.query(
        "SELECT character_id, name FROM characters")}
    out: dict[int, dict] = {}
    for r in db.query("SELECT character_id, skill_id, level FROM char_skills"):
        if r["character_id"] not in names:
            continue
        out.setdefault(r["character_id"], {"name": names[r["character_id"]], "skills": {}})
        out[r["character_id"]]["skills"][r["skill_id"]] = r["level"]
    return out


def check_skills(sde: SDE, required: list[dict], chars: dict[int, dict]) -> dict[str, Any]:
    """Who can run a job needing `required` ([{"typeID", "level"}] from the SDE)."""
    req = [{"type_id": int(r["typeID"]), "name": sde.type_name(int(r["typeID"])),
            "level": int(r["level"])} for r in required]
    if not chars:
        return {"skills": req, "status": "unknown", "capable": [], "gaps": {}}
    capable, gaps = [], {}
    for c in sorted(chars.values(), key=lambda c: c["name"].lower()):
        miss = [t("{skill} {level} (ha {n})", skill=r["name"], level=r["level"],
                  n=c["skills"].get(r["type_id"], 0))
                for r in req if c["skills"].get(r["type_id"], 0) < r["level"]]
        if miss:
            gaps[c["name"]] = miss
        else:
            capable.append(c["name"])
    return {"skills": req, "status": "ok" if capable else "missing",
            "capable": capable, "gaps": gaps}


# ── per-component choices of a project ──────────────────────────

def node_options(db: Database, project_id: int) -> dict[int, dict]:
    return {r["type_id"]: dict(r) for r in db.query(
        "SELECT * FROM project_nodes WHERE project_id = ?", (project_id,))}


_SUFFIX = {"k": 1e3, "m": 1e6, "b": 1e9}


def parse_isk(raw: str) -> Optional[float]:
    """An ISK amount typed by hand: "1234.5", "1.234,5", "1,234.5", "12 000",
    "2.5m", "800k". Empty -> None (no value); raises ValueError when unreadable."""
    s = (raw or "").strip().lower().replace(" ", "").replace(" ", "").replace("'", "")
    s = s.removesuffix("isk")
    if not s:
        return None
    mult = 1.0
    if s[-1] in _SUFFIX:
        mult, s = _SUFFIX[s[-1]], s[:-1]
    if "," in s and "." in s:  # the last separator is the decimal one
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if dec == "," else ",", "").replace(dec, ".")
    elif s.count(",") > 1 or s.count(".") > 1:  # only thousands separators
        s = s.replace(",", "").replace(".", "")
    else:  # one separator: decimal (Italian comma or dot)
        s = s.replace(",", ".")
    value = float(s) * mult
    if not math.isfinite(value) or value < 0:
        raise ValueError(raw)
    return value


def set_node(db: Database, project_id: int, type_id: int, **fields: Any) -> None:
    allowed = {"build", "me", "te", "facility", "bpc_isk_run", "price", "batch_runs",
               "source"}
    sets = {k: v for k, v in fields.items() if k in allowed}
    if not sets:
        return
    with db.connect() as conn:
        conn.execute("INSERT OR IGNORE INTO project_nodes(project_id, type_id) VALUES (?, ?)",
                     (project_id, type_id))
        conn.execute(f"UPDATE project_nodes SET {', '.join(f'{k} = ?' for k in sets)} "
                     "WHERE project_id = ? AND type_id = ?", (*sets.values(), project_id, type_id))


def build_all_subs(db: Database, sde: SDE, project_id: int, type_id: int) -> int:
    """Mark every buildable component under type_id as built. Returns how many."""
    seen: set[int] = set()

    def walk(tid: int) -> None:
        bp = sde.get_blueprint(tid)
        if bp is None or bp["activity"] is None or bp["product_type_id"] != tid:
            return
        for m in bp["activities"][bp["activity"]].get("materials", []):
            mid = int(m["typeID"])
            sub = sde.get_blueprint(mid)
            if mid in seen or sub is None or sub["activity"] is None or sub["product_type_id"] != mid:
                continue
            seen.add(mid)
            set_node(db, project_id, mid, build=1)
            walk(mid)
    walk(type_id)
    return len(seen)


def facility_can(f: FacilityProfile, activity: str) -> bool:
    kinds = TAX_KINDS_BY_STRUCTURE.get(f.structure_type, ["manufacturing"])
    return ("reaction" in kinds) if activity == "reaction" else ("manufacturing" in kinds)


FITTED_FLAGS = ("HiSlot", "MedSlot", "LoSlot", "RigSlot", "SubSystemSlot", "ServiceSlot")


def facility_stock(db: Database, facilities: dict[str, FacilityProfile]) -> dict[str, Any]:
    """Items of the linked characters inside the saved facilities.

    Assets in containers or ships count for the structure they sit in (the
    parent chain is followed up to the location that is not an item). Fitted
    modules do not count. Facilities without a structure/station id cannot be
    matched and are listed in ``unmatched``.
    """
    places = {f.structure_id: f.name for f in facilities.values() if f.structure_id}
    unmatched = sorted((f.name for f in facilities.values() if not f.structure_id), key=str.lower)
    rows = db.query("SELECT item_id, type_id, location_id, location_flag, quantity FROM assets")
    parent = {r["item_id"]: r["location_id"] for r in rows}
    root_of: dict[int, int] = {}

    def root(loc: int) -> int:
        seen = []
        while loc in parent and loc not in root_of and loc not in seen:
            seen.append(loc)
            loc = parent[loc]
        top = root_of.get(loc, loc)
        for item in seen:
            root_of[item] = top
        return top

    totals: dict[int, int] = defaultdict(int)
    where: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for r in rows:
        if (r["location_flag"] or "").startswith(FITTED_FLAGS):
            continue
        place = places.get(root(r["location_id"]))
        if place is None:
            continue
        totals[r["type_id"]] += r["quantity"]
        where[r["type_id"]][place] += r["quantity"]
    return {"totals": dict(totals), "where": {k: dict(v) for k, v in where.items()},
            "known": bool(rows), "places": sorted(places.values(), key=str.lower),
            "unmatched": unmatched}


def build_plan(db: Database, sde: SDE, project: dict, facilities: dict[str, FacilityProfile],
               owned: dict[int, list[OwnedBlueprint]]) -> dict[str, Any]:
    """Expand the project into a build tree, jobs, blueprints and materials to buy.

    Final products are always built. Each component is bought or built by
    its own choice (project_nodes.build), else by the project defaults
    (components = manufacturing, reactions). Quantities are aggregated across
    the tree: a type is expanded only after every job that consumes it, so
    its runs cover the total demand. Costs roll up from the leaves: a built
    component costs its materials, its install cost and its BPC cost.

    Facility per job: the component's own choice, else the project's facility
    for that activity, else the saved facility that makes the job cheapest.
    """
    opts = node_options(db, project["id"]) if project.get("id") else {}
    defaults = {
        "manufacturing": facilities.get((project.get("manufacturing_facility") or "").lower()),
        "reaction": facilities.get((project.get("reaction_facility") or "").lower()),
    }
    roots: dict[int, int] = {}
    for it in project["items"]:
        roots[it["type_id"]] = roots.get(it["type_id"], 0) + it["quantity"]

    def blueprint_of(type_id: int) -> Optional[dict]:
        bp = sde.get_blueprint(type_id)
        if bp is None or bp["activity"] is None or bp["product_type_id"] != type_id:
            return None
        return bp

    def builds(type_id: int, is_root: bool) -> Optional[dict]:
        bp = blueprint_of(type_id)
        if bp is None:
            return None
        if is_root:
            return bp
        choice = opts.get(type_id, {}).get("build")
        if choice is not None:
            return bp if choice else None
        if bp["activity"] == "manufacturing" and project.get("build_components"):
            return bp
        if bp["activity"] == "reaction" and project.get("build_reactions"):
            return bp
        return None

    depth: dict[int, int] = {}
    bps: dict[int, dict] = {}

    def visit(type_id: int, d: int, is_root: bool, stack: frozenset) -> None:
        bp = builds(type_id, is_root)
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

    cost_index = _cost_indices(db)
    adjusted = {r["type_id"]: r["adjusted_price"] or 0.0
                for r in db.query("SELECT type_id, adjusted_price FROM prices")}
    market = estimate_prices(db)
    # Project switch buy/sell/split: every price in the plan, finished
    # products included, unless set by hand on the node.
    column = side_column(db, project.get("price_side"))
    components = side_prices(db, column) if column else {}

    def price(type_id: int) -> float:
        p = opts.get(type_id, {}).get("price")
        if p is not None:
            return float(p)
        return market_price(type_id)

    def market_price(type_id: int) -> float:
        """The price without the hand-set one."""
        if type_id in components:
            return components[type_id]
        return market.get(type_id, 0.0)

    def one_job(bp_id: int, runs: int, me: int, te: int, f: Optional[FacilityProfile],
                activity: str) -> dict:
        ci = cost_index.get((f.solar_system_id, activity), 0.0) if f else None
        return industry_calc.calculate_job(
            sde, bp_id, runs=runs, me=me, te=te, facility=f,
            cost_index=ci if f else None, adjusted_prices=adjusted if f else None)

    def run_job(bp_id: int, runs: int, me: int, te: int, f: Optional[FacilityProfile],
                activity: str, source: str = "bpo", bpc_runs: int = 0) -> dict:
        """All runs of a component, split into jobs as EVE requires.

        BPC: one job per copy of `bpc_runs` runs, run in parallel.
        BPO / reaction formula: no run limit, but a job can't be longer than
        30 days, so longer work becomes several jobs in a row on the same BPO.
        Materials are rounded per job, so splitting can need more of them.
        """
        if source == "bpc":
            batch, sequential = (bpc_runs or runs), False
        else:
            t1 = one_job(bp_id, 1, me, te, f, activity)["time_seconds"]
            batch = max(1, math.ceil(MAX_JOB_SECONDS / t1)) if t1 else runs
            sequential = True
        if batch >= runs:
            res = one_job(bp_id, runs, me, te, f, activity)
            res.update(batches=[runs], batch=batch, sequential=sequential)
            return res
        sizes = [batch] * (runs // batch) + ([runs % batch] if runs % batch else [])
        parts = {n: one_job(bp_id, n, me, te, f, activity) for n in set(sizes)}
        res = dict(parts[sizes[0]])
        mats: dict[int, dict] = {}
        for n in sizes:
            for m in parts[n]["materials"]:
                row = mats.setdefault(m["type_id"], dict(m, quantity=0))
                row["quantity"] += m["quantity"]
        res["materials"] = list(mats.values())
        if "job_cost" in res:
            jc = dict(res["job_cost"])
            for k in ("estimated_item_value", "gross_cost", "facility_tax", "scc_surcharge",
                      "alpha_clone_tax", "total"):
                jc[k] = round(sum(parts[n]["job_cost"][k] for n in sizes), 2)
            res["job_cost"] = jc
        res["product"] = dict(res["product"], quantity=sum(parts[n]["product"]["quantity"]
                                                           for n in sizes))
        res.update(runs=runs, batches=sizes, batch=batch, sequential=sequential)
        if sequential:  # one BPO runs one job at a time
            secs = sum(parts[n]["time_seconds"] for n in sizes)
            res["time_seconds"] = secs
            res["time"] = industry_calc._format_duration(secs)
        else:  # copies run in parallel
            res["time_seconds"] = parts[sizes[0]]["time_seconds"]
            res["time"] = parts[sizes[0]]["time"]
        return res

    def job_value(res: dict) -> float:
        mats = sum(m["quantity"] * price(m["type_id"]) for m in res["materials"])
        return mats + res.get("job_cost", {}).get("total", 0.0)

    demand: dict[int, int] = defaultdict(int, roots)
    jobs: dict[int, Job] = {}
    warnings: list[str] = []
    for type_id in sorted(depth, key=lambda t: depth[t]):
        bp = bps[type_id]
        activity = bp["activity"]
        act = bp["activities"][activity]
        per_run = int(act["products"][0]["quantity"])
        o = opts.get(type_id, {})
        job = Job(bp["blueprint_type_id"], type_id, activity, depth[type_id],
                  quantity_needed=demand[type_id])
        job.runs = max(1, math.ceil(demand[type_id] / per_run))
        job.max_runs = sde.max_runs.get(bp["blueprint_type_id"], 0)
        have = owned.get(bp["blueprint_type_id"], [])
        only_copies = bool(have) and not any(b.is_original for b in have)
        if activity == "reaction":
            job.source = "bpo"  # reaction formulas work like originals
        else:
            job.source = o.get("source") or ("bpc" if only_copies else "bpo")
        if job.source == "bpc":
            owned_runs = max((b.runs for b in have if not b.is_original and b.runs > 0),
                             default=0)
            want = int(o.get("batch_runs") or 0) or owned_runs or job.max_runs or job.runs
            job.bpc_runs = min(want, job.max_runs) if job.max_runs else want
        job.me, job.te, job.me_source = _blueprint_efficiency(have, activity, job.source)
        if o.get("me") is not None:
            job.me, job.me_source = int(o["me"]), t("impostato a mano")
        if o.get("te") is not None:
            job.te = int(o["te"])

        from dashboard.charts import isk
        chosen = facilities.get((o.get("facility") or "").lower()) if o.get("facility") else None
        reason = t("scelta a mano per questo componente") if chosen else ""
        if chosen is None and defaults[activity] is not None:
            chosen = defaults[activity]
            reason = (t("struttura per reazioni del progetto") if activity == "reaction"
                      else t("struttura per manufacture del progetto"))
        supercap = tax_kind(activity, sde.group_name(type_id)) == "supercapital_manufacturing"
        yards = [f for f in facilities.values() if f.supercapital_yard] if supercap else []
        name = sde.type_name(type_id)
        if supercap and not yards:
            warnings.append(t("{name} si costruisce solo nel sistema con l'upgrade per le "
                              "supercapital, ma nessuna struttura salvata ha il flag "
                              "\"cantiere supercapital\": impostalo in Strutture.", name=name))
        elif supercap and chosen is not None and not chosen.supercapital_yard:
            warnings.append(t("{name}: {structure} non è nel sistema delle supercapital, "
                              "uso una struttura con il flag \"cantiere supercapital\".",
                              name=name, structure=chosen.name))
            chosen = None
        if chosen is None:
            candidates = yards or [f for f in facilities.values() if facility_can(f, activity)]
            if candidates:
                scored = sorted(
                    ((job_value(run_job(job.blueprint_type_id, job.runs, job.me, job.te, f,
                                        activity, job.source, job.bpc_runs)), f.name.lower(), f)
                     for f in candidates),
                    key=lambda x: (x[0], x[1]))
                chosen = scored[0][2]
                job.facility_auto = True
                head = (t("solo le strutture con il flag cantiere supercapital; ") if yards else "")
                reason = (head + t("la più economica per questo job (materiali + install):") + "\n"
                          + "\n".join(f"{'→ ' if i == 0 else '   '}{f.name}: {isk(v)} ISK"
                                       for i, (v, _, f) in enumerate(scored[:6])))
            else:
                reason = t("nessuna struttura salvata adatta: stazione NPC senza bonus")
        job.facility_reason = reason
        job.result = run_job(job.blueprint_type_id, job.runs, job.me, job.te, chosen, activity,
                             job.source, job.bpc_runs)
        job.batch = job.result["batch"] if len(job.result["batches"]) > 1 else 0
        job.facility_name = chosen.name if chosen else None
        job.result["facility_name"] = job.facility_name
        job.produced = job.runs * per_run
        job.install = job.result.get("job_cost", {}).get("total", 0.0)
        job.bpc_cost = (float(o.get("bpc_isk_run") or 0.0) * job.runs
                        if job.source == "bpc" else 0.0)
        for m in job.result["materials"]:
            demand[m["type_id"]] += m["quantity"]
        jobs[type_id] = job

    chars = character_skills(db)
    for job in jobs.values():
        bp = bps[job.product_type_id]
        chk = check_skills(sde, bp["activities"][job.activity].get("skills", []), chars)
        job.skills, job.skill_status = chk["skills"], chk["status"]
        job.capable, job.skill_gaps = chk["capable"], chk["gaps"]
        if job.skill_status == "missing":
            warnings.append(t("{name}: nessun personaggio ha le skill per costruirlo "
                              "(vedi la tab Skill).", name=sde.type_name(job.product_type_id)))

    # Costs bottom-up: deepest components first.
    def unit_cost(type_id: int) -> float:
        return jobs[type_id].unit_cost if type_id in jobs else price(type_id)

    for type_id in sorted(jobs, key=lambda t: -depth[t]):
        job = jobs[type_id]
        job.materials_cost = sum(m["quantity"] * unit_cost(m["type_id"])
                                 for m in job.result["materials"])
        job.total_cost = job.materials_cost + job.install + job.bpc_cost
        job.unit_cost = job.total_cost / job.produced if job.produced else 0.0

    built = set(jobs)
    raw = sorted(
        ({"type_id": t, "name": sde.type_name(t), "quantity": q, "unit_price": price(t),
          "value": q * price(t), "override": opts.get(t, {}).get("price") is not None,
          "market_price": market_price(t)}
         for t, q in demand.items() if t not in built),
        key=lambda r: -r["value"])
    stock = facility_stock(db, facilities)
    for r in raw:
        have = stock["totals"].get(r["type_id"], 0)
        r["have"] = have
        r["have_where"] = sorted(stock["where"].get(r["type_id"], {}).items())
        r["missing"] = max(r["quantity"] - have, 0)
        r["missing_value"] = r["missing"] * r["unit_price"]

    blueprints = []
    for job in sorted(jobs.values(), key=lambda j: j.depth):
        bp_id = job.blueprint_type_id
        have = owned.get(bp_id, [])
        bpos = sorted((b for b in have if b.is_original), key=lambda b: (-b.me, -b.te))
        bpcs = sorted((b for b in have if not b.is_original), key=lambda b: (-b.me, -b.runs))
        bpc_runs = sum(max(b.runs, 0) for b in bpcs)
        product = sde.types.get(job.product_type_id)
        tech2 = bool(product and product.meta_group_id in ADVANCED_META_GROUPS)
        if bpos:
            status, label = "ok", t("BPO posseduto")
        elif tech2:
            status = "ok" if bpc_runs >= job.runs else "warn"
            label = (t("T2/T3: {n} run da BPC", n=bpc_runs) if bpcs else
                     t("T2/T3: nessun BPC, serve invenzione"))
        elif bpcs:
            status = "ok" if bpc_runs >= job.runs else "warn"
            label = t("Manca il BPO, BPC per {n} run", n=bpc_runs)
        else:
            status, label = "missing", t("Manca il BPO")
        blueprints.append({
            "blueprint_type_id": bp_id, "name": sde.type_name(bp_id),
            "activity": job.activity, "runs": job.runs, "tech2": tech2,
            "bpos": bpos, "bpcs": bpcs, "bpc_runs": bpc_runs,
            "status": status, "label": label,
        })

    # Tree for display: each parent shows its share of a component.
    def node(type_id: int, qty: int, stack: frozenset, level: int) -> dict:
        job = jobs.get(type_id) if type_id not in stack else None
        bp = blueprint_of(type_id)
        o = opts.get(type_id, {})
        n = {"type_id": type_id, "name": sde.type_name(type_id), "quantity": qty,
             "level": level, "is_root": level == 0, "buildable": bp is not None,
             "building": job is not None, "job": job, "choice": o.get("build"),
             "price": price(type_id), "price_override": o.get("price"),
             "market_price": market_price(type_id),
             "bpc_isk_run": o.get("bpc_isk_run"), "batch_runs": o.get("batch_runs"), "facility_choice": o.get("facility") or "",
             "activity": bp["activity"] if bp else None, "children": []}
        if job is None:
            n["unit_cost"] = price(type_id)
            n["cost"] = qty * price(type_id)
            return n
        share = qty / job.produced if job.produced else 0
        n["unit_cost"] = job.unit_cost
        n["cost"] = qty * job.unit_cost
        n["install"] = job.install * share
        n["bpc"] = job.bpc_cost * share
        if level < 8:
            for m in job.result["materials"]:
                n["children"].append(node(m["type_id"], math.ceil(m["quantity"] * share),
                                          stack | {type_id}, level + 1))
        return n

    tree = [node(t, q, frozenset(), 0) for t, q in roots.items()]
    for n in tree:
        n["sell"] = n["quantity"] * n["price"]
        n["profit"] = n["sell"] - n["cost"]

    build_cost = sum(n["cost"] for n in tree)
    sell = sum(n["sell"] for n in tree)
    job_list = sorted(jobs.values(), key=lambda j: j.depth)

    # Time: the longest chain of jobs (each waits for the components it uses,
    # independent jobs in parallel), and the sum of every job's duration.
    chain: dict[int, float] = {}

    def longest(type_id: int, stack: frozenset) -> float:
        if type_id in chain:
            return chain[type_id]
        job = jobs[type_id]
        below = [longest(m["type_id"], stack | {type_id}) for m in job.result["materials"]
                 if m["type_id"] in jobs and m["type_id"] not in stack]
        chain[type_id] = job.result.get("time_seconds", 0) + max(below, default=0)
        return chain[type_id]

    def job_seconds(job: Job) -> float:
        res = job.result
        if res.get("sequential", True) or len(res.get("batches", [])) <= 1:
            return res.get("time_seconds", 0)
        return res.get("time_seconds", 0) * job.runs / res["batches"][0]  # copies in parallel

    time_chain = max((longest(t, frozenset()) for t in roots if t in jobs), default=0)
    return {
        "time_chain": time_chain,
        "skill_chars": sorted((c["name"] for c in chars.values()), key=str.lower),
        "skills_known": bool(chars),
        "skill_missing": sum(1 for j in job_list if j.skill_status == "missing"),
        "time_jobs": sum(job_seconds(j) for j in job_list),
        "jobs": job_list,
        "tree": tree,
        "blueprints": blueprints,
        "raw": raw,
        "raw_value": sum(r["value"] for r in raw),
        "raw_missing_value": sum(r["missing_value"] for r in raw),
        "raw_missing_count": sum(1 for r in raw if r["missing"]),
        "stock": {k: stock[k] for k in ("known", "places", "unmatched")},
        "job_cost": sum(j.install for j in job_list),
        "bpc_cost": sum(j.bpc_cost for j in job_list),
        "build_cost": build_cost,
        "sell_value": sell,
        "profit": sell - build_cost,
        "profit_pct": (sell - build_cost) / build_cost * 100 if build_cost else None,
        "missing_bpo": sum(1 for b in blueprints if b["status"] == "missing"),
        "warnings": warnings,
        "manufacturing_facility": defaults["manufacturing"],
        "reaction_facility": defaults["reaction"],
        "needs_reaction_facility": any(j.activity == "reaction" and not j.facility_name
                                       for j in job_list),
        "needs_manufacturing_facility": any(j.activity == "manufacturing" and not j.facility_name
                                            for j in job_list),
    }


def _blueprint_efficiency(have: list[OwnedBlueprint], activity: str,
                          source: str = "bpo") -> tuple[int, int, str]:
    """ME/TE to plan with: best owned blueprint of the chosen kind, else any, else 0/0."""
    if activity == "reaction":
        return 0, 0, t("reazione")
    bpos = [b for b in have if b.is_original]
    bpcs = [b for b in have if not b.is_original]
    if source == "bpc" and bpcs:
        b = max(bpcs, key=lambda b: (b.me, b.te))
        return b.me, b.te, t("BPC di {name}", name=b.character_name)
    if bpos:
        b = max(bpos, key=lambda b: (b.me, b.te))
        return b.me, b.te, t("BPO di {name}", name=b.character_name)
    if have:
        b = max(have, key=lambda b: (b.me, b.te))
        return b.me, b.te, t("BPC di {name}", name=b.character_name)
    return 0, 0, t("nessun blueprint: ME/TE 0")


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
            raise ValueError(t("Sistema solare '{system}' non trovato", system=system))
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
        warnings.add(t("{n} personaggi non hanno risposto in tempo: riprova.", n=len(not_done)))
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
    "build_plan", "facility_stock", "format_duration",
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
        "prices": estimate_prices(db),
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
        return t("ME {me}: già al massimo.", me=analysis.recommended)
    nxt = next((lv for lv in analysis.levels if lv.level == analysis.recommended + 1), None)
    if nxt is None:
        return ""
    why = (t("non si ripaga") if nxt.net <= 0 else
           t("rende {isk} ISK/ora, sotto il minimo", isk=isk(nxt.isk_per_hour)))
    me = analysis.recommended
    return "\n".join([
        t("Oltre ME {me}: ME {next} richiederebbe {time} di ricerca in più.",
          me=me, next=nxt.level, time=format_duration(nxt.seconds)),
        t("Risparmio extra rispetto a ME {me}: {total} ISK su {runs} run ({per_run} a run).",
          me=me, total=isk(nxt.savings_total), runs=runs, per_run=isk(nxt.savings_per_run)),
        t("Costo del job {cost} ISK, netto {net} ISK: {why}.",
          cost=isk(nxt.cost), net=isk(nxt.net), why=why)])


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


# ── industry jobs (ESI history) ─────────────────────────────────

ACTIVITIES = {1: N_("Manufacture"), 3: N_("Ricerca TE"), 4: N_("Ricerca ME"), 5: N_("Copia"),
              7: N_("Reverse engineering"), 8: N_("Invenzione"), 9: N_("Reazione"),
              11: N_("Reazione")}
JOB_STATES = {"active": N_("in corso"), "paused": N_("in pausa"), "ready": N_("pronto"),
              "delivered": N_("consegnato"), "cancelled": N_("annullato"),
              "reverted": N_("annullato")}


def job_state(status: Optional[str], end_date: Optional[str], now: Optional[str] = None) -> str:
    """ESI keeps a finished job "active" until someone delivers it: show it as ready."""
    now = now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if status == "active" and end_date and end_date <= now:
        return "ready"
    return status or "active"


def industry_jobs(db: Database, sde: Optional[SDE] = None, character_id: Optional[int] = None,
                  state: str = "", activity: Optional[int] = None, q: str = "",
                  limit: int = 500) -> dict[str, Any]:
    """Jobs of the linked characters, newest first, with what the journal charged
    for each one (entries whose context is the job id)."""
    where: list[str] = ["j.character_id IN (SELECT character_id FROM characters)"]  # linked only
    params: list[Any] = []
    if character_id:
        where.append("j.character_id = ?")
        params.append(character_id)
    if activity in (9, 11):
        where.append("j.activity_id IN (9, 11)")
    elif activity:
        where.append("j.activity_id = ?")
        params.append(activity)
    rows = db.query(
        f"""SELECT j.*, c.name AS character_name, f.name AS facility_name,
                   p.name AS product_name, b.name AS blueprint_name,
                   (SELECT -SUM(amount) FROM journal jo WHERE jo.context_id_type = 'industry_job_id'
                      AND jo.context_id = j.job_id AND jo.amount < 0) AS charged
            FROM industry_jobs j
            LEFT JOIN characters c ON c.character_id = j.character_id
            LEFT JOIN names f ON f.id = j.facility_id
            LEFT JOIN names p ON p.id = j.product_type_id
            LEFT JOIN names b ON b.id = j.blueprint_type_id
            WHERE {" AND ".join(where)} ORDER BY j.start_date DESC""", params)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = []
    for r in rows:
        d = dict(r)
        d["state"] = job_state(r["status"], r["end_date"], now)
        pid = r["product_type_id"] or r["blueprint_type_id"]
        d["product_name"] = ((sde.type_name(pid) if sde and pid else None) or r["product_name"]
                             or (f"#{pid}" if pid else "—"))
        d["activity"] = t(ACTIVITIES.get(r["activity_id"], N_("Altro")))
        d["state_label"] = t(JOB_STATES.get(d["state"], N_("in corso")))
        d["facility_name"] = r["facility_name"] or (f"#{r['facility_id']}" if r["facility_id"] else "")
        out.append(d)
    if state == "open":
        out = [d for d in out if d["state"] in ("active", "paused", "ready")]
    elif state:
        out = [d for d in out if d["state"] == state or (state == "cancelled" and d["state"] == "reverted")]
    if q:
        out = [d for d in out if q in d["product_name"].lower()]
    open_jobs = [d for d in out if d["state"] in ("active", "paused", "ready")]
    return {"rows": out[:limit], "total": len(out),
            "open": len(open_jobs), "ready": sum(1 for d in out if d["state"] == "ready"),
            "cost": sum(d["cost"] or 0 for d in out),
            "charged": sum(d["charged"] or 0 for d in out)}
