"""Real costs of an industry project (tab "Costi reali").

The estimate (``industry.build_plan``) says what a project should cost; this
module records what it did cost, split into acquisition (materials and
components bought: market, contracts, typed by hand) and build (install cost
of the jobs, BPCs, other costs), and compares the two item by item.

Rules (Lorenzo's decisions, see the design doc):
- tracking starts on the project's start date; only linked characters count;
- an industry job whose product the project builds is linked by itself when
  exactly one running project builds it; it can be taken out (never re-linked);
- market buys and contracts are offered and linked with a click, in part too;
  a unit of a purchase belongs to one project only;
- an optional transport cost in ISK/m3 adds volume x rate to bought items;
- the project closes by itself when its main products are delivered.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Optional

from eve_esi.sde import SDE

from dashboard.db import Database
from dashboard.i18n import N_, t

OWN = "(SELECT character_id FROM characters)"
BUILD_ACTIVITIES = (1, 9, 11)  # manufacturing, reactions
KINDS = {"acquisition": N_("Acquisizione"), "build": N_("Costruzione")}
SOURCES = {"job": N_("Job"), "market": N_("Mercato"), "contract": N_("Contratto"),
           "manual": N_("Manuale")}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ── project state ───────────────────────────────────────────────

def start(db: Database, project_id: int, start_date: str, estimate: float) -> None:
    """Start tracking from start_date (YYYY-MM-DD); keeps the estimate of today."""
    with db.connect() as conn:
        conn.execute("""UPDATE projects SET started_at = ?, closed_at = NULL, reopened = NULL,
                        estimate_at_start = COALESCE(estimate_at_start, ?) WHERE id = ?""",
                     (f"{start_date}T00:00:00Z", estimate, project_id))


def set_start(db: Database, project_id: int, start_date: str) -> None:
    """Move the start date; jobs and purchases from then on become eligible."""
    with db.connect() as conn:
        conn.execute("UPDATE projects SET started_at = ? WHERE id = ? AND started_at IS NOT NULL",
                     (f"{start_date}T00:00:00Z", project_id))


def close(db: Database, project_id: int, when: Optional[str] = None) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE projects SET closed_at = ? WHERE id = ?",
                     (when or now_iso(), project_id))


def reopen(db: Database, project_id: int) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE projects SET closed_at = NULL, reopened = 1 WHERE id = ?",
                     (project_id,))


def set_transport(db: Database, project_id: int, isk_m3: Optional[float]) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE projects SET transport_isk_m3 = ? WHERE id = ?",
                     (isk_m3 or None, project_id))


def remember_plan(db: Database, project_id: int, plan: dict) -> None:
    """Products the project builds, so other projects know them when linking jobs."""
    built = sorted({j.product_type_id for j in plan["jobs"]})
    with db.connect() as conn:
        conn.execute("UPDATE projects SET built_types = ? WHERE id = ?",
                     (json.dumps(built), project_id))


def _running(db: Database) -> list[dict]:
    rows = db.query("SELECT id, started_at, built_types FROM projects "
                    "WHERE started_at IS NOT NULL AND closed_at IS NULL")
    return [{"id": r["id"], "started_at": r["started_at"],
             "built": set(json.loads(r["built_types"] or "[]"))} for r in rows]


# ── entries ─────────────────────────────────────────────────────

def entries(db: Database, project_id: int) -> list[dict]:
    rows = db.query(
        """SELECT pc.*, n.name AS type_name, c.name AS character_name
           FROM project_costs pc LEFT JOIN names n ON n.id = pc.type_id
           LEFT JOIN characters c ON c.character_id = pc.ref_char
           WHERE pc.project_id = ? ORDER BY pc.date DESC, pc.id DESC""", (project_id,))
    return [dict(r) for r in rows]


def add_entry(db: Database, project_id: int, kind: str, source: str, amount: float,
              ref_id: Optional[int] = None, ref_char: Optional[int] = None,
              type_id: Optional[int] = None, quantity: Optional[int] = None,
              date: Optional[str] = None, note: str = "", auto: bool = False) -> None:
    if kind not in KINDS or source not in SOURCES:
        raise ValueError(kind)
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO project_costs(project_id, kind, source, ref_id, ref_char, type_id,
               quantity, amount, date, note, auto) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (project_id, kind, source, ref_id, ref_char, type_id, quantity, amount,
             date or now_iso(), note[:200], int(auto)))


def remove_entry(db: Database, project_id: int, entry_id: int) -> None:
    """Take an entry out; a job or purchase taken out is never linked again by itself."""
    row = db.one("SELECT source, ref_id FROM project_costs WHERE id = ? AND project_id = ?",
                 (entry_id, project_id))
    if row is None:
        return
    with db.connect() as conn:
        conn.execute("DELETE FROM project_costs WHERE id = ?", (entry_id,))
        if row["source"] == "job" and row["ref_id"]:
            conn.execute("INSERT OR IGNORE INTO project_cost_dismissed VALUES (?, ?, ?)",
                         (project_id, "job", row["ref_id"]))


def move_entry(db: Database, project_id: int, entry_id: int, to_project: int) -> bool:
    """Move an entry to another project; a job moved away is not linked back by itself."""
    row = db.one("SELECT source, ref_id, date FROM project_costs WHERE id = ? AND project_id = ?",
                 (entry_id, project_id))
    target = db.one("SELECT started_at FROM projects WHERE id = ?", (to_project,))
    if row is None or target is None or to_project == project_id:
        return False
    with db.connect() as conn:
        if target["started_at"] is None:  # not tracked yet: tracking starts with this entry
            since = (row["date"] or now_iso())[:10]
            conn.execute("UPDATE projects SET started_at = ? WHERE id = ?",
                         (f"{since}T00:00:00Z", to_project))
        conn.execute("UPDATE project_costs SET project_id = ?, auto = 0 WHERE id = ?",
                     (to_project, entry_id))
        if row["ref_id"]:
            conn.execute("INSERT OR IGNORE INTO project_cost_dismissed VALUES (?, ?, ?)",
                         (project_id, row["source"], row["ref_id"]))
            conn.execute("DELETE FROM project_cost_dismissed WHERE project_id = ? AND source = ? "
                         "AND ref_id = ?", (to_project, row["source"], row["ref_id"]))
    return True


def move_targets(db: Database, project_id: int) -> list[dict]:
    """Every other project: tracked and running first, then not tracked, then closed."""
    return [dict(r) for r in db.query(
        """SELECT id, name, started_at, closed_at FROM projects WHERE id != ?
           ORDER BY closed_at IS NOT NULL, started_at IS NULL, name COLLATE NOCASE""",
        (project_id,))]


def dismiss(db: Database, project_id: int, source: str, ref_id: int) -> None:
    with db.connect() as conn:
        conn.execute("INSERT OR IGNORE INTO project_cost_dismissed VALUES (?, ?, ?)",
                     (project_id, source, ref_id))


def _dismissed(db: Database, project_id: int) -> set[tuple[str, int]]:
    return {(r[0], r[1]) for r in db.query(
        "SELECT source, ref_id FROM project_cost_dismissed WHERE project_id = ?", (project_id,))}


# ── jobs ────────────────────────────────────────────────────────

def _job_cost(row: Any) -> float:
    """What the wallet charged for the job when known, else ESI's install cost."""
    return float(row["charged"] if row["charged"] is not None else row["cost"] or 0.0)


def _free_jobs(db: Database, since: str) -> list[Any]:
    """Build jobs of the linked characters started since `since`, not in any project."""
    return db.query(
        f"""SELECT j.*, (SELECT -SUM(amount) FROM journal jo
                          WHERE jo.context_id_type = 'industry_job_id'
                            AND jo.context_id = j.job_id AND jo.amount < 0) AS charged
            FROM industry_jobs j
            WHERE j.character_id IN {OWN} AND j.activity_id IN {BUILD_ACTIVITIES}
              AND j.start_date >= ? AND COALESCE(j.status, '') NOT IN ('cancelled', 'reverted')
              AND j.job_id NOT IN (SELECT ref_id FROM project_costs WHERE source = 'job')
            ORDER BY j.start_date""", (since,))


def link_job(db: Database, project_id: int, job_id: int, auto: bool = False) -> bool:
    row = db.one(
        """SELECT j.*, (SELECT -SUM(amount) FROM journal jo
                         WHERE jo.context_id_type = 'industry_job_id'
                           AND jo.context_id = j.job_id AND jo.amount < 0) AS charged
           FROM industry_jobs j WHERE job_id = ?""", (job_id,))
    if row is None or db.scalar("SELECT 1 FROM project_costs WHERE source = 'job' AND ref_id = ?",
                                (job_id,)):
        return False
    with db.connect() as conn:
        conn.execute("DELETE FROM project_cost_dismissed WHERE project_id = ? AND source = 'job' "
                     "AND ref_id = ?", (project_id, job_id))
    add_entry(db, project_id, "build", "job", _job_cost(row), ref_id=job_id,
              ref_char=row["character_id"], type_id=row["product_type_id"], quantity=row["runs"],
              date=row["start_date"], auto=auto)
    return True


def refresh_job_costs(db: Database, project_id: int) -> None:
    """A job's journal charge may arrive after it was linked: keep amounts current."""
    for e in db.query("SELECT id, ref_id, amount FROM project_costs WHERE project_id = ? "
                      "AND source = 'job'", (project_id,)):
        row = db.one(
            """SELECT j.cost, (SELECT -SUM(amount) FROM journal jo
                                WHERE jo.context_id_type = 'industry_job_id'
                                  AND jo.context_id = j.job_id AND jo.amount < 0) AS charged
               FROM industry_jobs j WHERE job_id = ?""", (e["ref_id"],))
        if row is not None and abs(_job_cost(row) - e["amount"]) > 0.005:
            with db.connect() as conn:
                conn.execute("UPDATE project_costs SET amount = ? WHERE id = ?",
                             (_job_cost(row), e["id"]))


def auto_link_jobs(db: Database, project_id: int) -> list[Any]:
    """Link the jobs that can only belong to this project; return the ambiguous ones
    (another running project builds the same product) as suggestions."""
    running = {p["id"]: p for p in _running(db)}
    me = running.get(project_id)
    if me is None:
        return []
    dismissed = _dismissed(db, project_id)
    ambiguous = []
    for j in _free_jobs(db, me["started_at"]):
        if j["product_type_id"] not in me["built"] or ("job", j["job_id"]) in dismissed:
            continue
        others = [p for pid, p in running.items() if pid != project_id
                  and j["product_type_id"] in p["built"] and j["start_date"] >= p["started_at"]
                  and ("job", j["job_id"]) not in _dismissed(db, pid)]
        if others:
            ambiguous.append(j)
        else:
            link_job(db, project_id, j["job_id"], auto=True)
    return ambiguous


# ── purchases ───────────────────────────────────────────────────

def _used_market(db: Database) -> dict[tuple[int, int], int]:
    return {(r[0], r[1]): r[2] for r in db.query(
        """SELECT ref_id, ref_char, SUM(quantity) FROM project_costs
           WHERE source = 'market' GROUP BY ref_id, ref_char""")}


def market_suggestions(db: Database, project_id: int, since: str, wanted: dict[int, int],
                       limit: int = 50) -> list[dict]:
    """Buys of items the project must buy, with the part not yet in any project."""
    if not wanted:
        return []
    dismissed = _dismissed(db, project_id)
    used = _used_market(db)
    marks = ",".join("?" * len(wanted))
    out = []
    for r in db.query(
            f"""SELECT t.*, n.name AS type_name, c.name AS character_name FROM transactions t
                LEFT JOIN names n ON n.id = t.type_id
                LEFT JOIN characters c ON c.character_id = t.character_id
                WHERE t.is_buy = 1 AND t.character_id IN {OWN} AND t.date >= ?
                  AND t.type_id IN ({marks}) ORDER BY t.date DESC""",
            (since, *wanted)):
        free = r["quantity"] - used.get((r["transaction_id"], r["character_id"]), 0)
        if free <= 0 or ("market", r["transaction_id"]) in dismissed:
            continue
        need = max(0, wanted.get(r["type_id"], 0))
        out.append({**dict(r), "free": free, "suggest": min(free, need) if need else free})
        if len(out) >= limit:
            break
    return out


def link_market(db: Database, project_id: int, transaction_id: int, character_id: int,
                quantity: Optional[int] = None) -> bool:
    r = db.one("SELECT * FROM transactions WHERE transaction_id = ? AND character_id = ? "
               "AND is_buy = 1", (transaction_id, character_id))
    if r is None:
        return False
    free = r["quantity"] - _used_market(db).get((transaction_id, character_id), 0)
    qty = min(free, quantity or free)
    if qty <= 0:
        return False
    add_entry(db, project_id, "acquisition", "market", qty * r["unit_price"],
              ref_id=transaction_id, ref_char=character_id, type_id=r["type_id"],
              quantity=qty, date=r["date"])
    return True


def _contract_received(db: Database, since: str) -> list[dict]:
    """Finished item exchanges where your side received items: what you paid and got."""
    from dashboard.queries import _contracts_with_items

    ids = {r[0] for r in db.query(
        """SELECT contract_id FROM contracts WHERE type = 'item_exchange' AND status = 'finished'
           AND COALESCE(date_completed, date_accepted, date_issued) >= ? AND items_fetched = 1""",
        (since,))}
    out = []
    for c in _contracts_with_items(db, ids).values():
        paid = (c["reward"] if c["you_issued"] else c["price"]) or 0.0
        if c["received"]:
            out.append({**c, "paid": paid})
    return out


def _contract_share(c: dict, wanted: set[int]) -> tuple[float, list[dict]]:
    """Price of the wanted items received, by their share of the received value."""
    items = [i for i in c["received"] if i["type_id"] in wanted]
    total_value = sum(i["value"] for i in c["received"])
    if total_value > 0:
        share = sum(i["value"] for i in items) / total_value
    else:
        share = sum(i["quantity"] for i in items) / max(1, sum(i["quantity"] for i in c["received"]))
    return c["paid"] * share, items


def contract_suggestions(db: Database, project_id: int, since: str,
                         wanted: dict[int, int]) -> list[dict]:
    linked = {r[0] for r in db.query(
        "SELECT ref_id FROM project_costs WHERE source = 'contract'")}
    dismissed = _dismissed(db, project_id)
    out = []
    for c in _contract_received(db, since):
        if c["contract_id"] in linked or ("contract", c["contract_id"]) in dismissed:
            continue
        amount, items = _contract_share(c, set(wanted))
        if items:
            out.append({**c, "amount": amount, "items": items})
    return out


def link_contract(db: Database, project_id: int, contract_id: int, wanted: set[int]) -> bool:
    if db.scalar("SELECT 1 FROM project_costs WHERE source = 'contract' AND ref_id = ?",
                 (contract_id,)):
        return False
    for c in _contract_received(db, "0"):
        if c["contract_id"] != contract_id:
            continue
        amount, items = _contract_share(c, wanted)
        if not items:
            return False
        total = sum(i["value"] for i in items) or len(items)
        for i in items:  # one entry per item, the price split by value
            part = (i["value"] / total) if total and i["value"] else 1 / len(items)
            add_entry(db, project_id, "acquisition", "contract", amount * part,
                      ref_id=contract_id, type_id=i["type_id"], quantity=i["quantity"],
                      date=c["date_completed"] or c["date_accepted"], note=c["title"] or "")
        return True
    return False


# ── summary ─────────────────────────────────────────────────────

def summary(db: Database, sde: Optional[SDE], project: dict, plan: dict) -> dict:
    """Spent, still to spend (estimate), forecast, and the per item comparison."""
    rows_all = entries(db, project["id"])
    covered_qty: dict[int, int] = defaultdict(int)
    acquired_isk: dict[int, float] = defaultdict(float)
    runs_done: dict[int, int] = defaultdict(int)
    built_isk: dict[int, float] = defaultdict(float)
    other = {"acquisition": 0.0, "build": 0.0}
    volume = 0.0
    for e in rows_all:
        if e["source"] == "job":
            runs_done[e["type_id"]] += e["quantity"] or 0
            built_isk[e["type_id"]] += e["amount"]
        elif e["kind"] == "acquisition" and e["type_id"]:
            covered_qty[e["type_id"]] += e["quantity"] or 0
            acquired_isk[e["type_id"]] += e["amount"]
        else:
            other[e["kind"]] += e["amount"]
        if e["kind"] == "acquisition" and e["type_id"] and sde is not None:
            t_info = sde.types.get(e["type_id"])
            volume += (t_info.volume or 0.0) * (e["quantity"] or 0) if t_info else 0.0
    transport = volume * (project.get("transport_isk_m3") or 0.0)

    items = []
    for r in plan["raw"]:
        need, have = r["quantity"], min(covered_qty.get(r["type_id"], 0), r["quantity"])
        real = acquired_isk.get(r["type_id"], 0.0)
        items.append({"kind": "acquisition", "type_id": r["type_id"], "name": r["name"],
                      "needed": need, "covered": covered_qty.get(r["type_id"], 0),
                      "estimated": have * r["unit_price"], "real": real,
                      "remaining": (need - have) * r["unit_price"]})
    for j in plan["jobs"]:
        cost = j.install + j.bpc_cost
        per_run = cost / j.runs if j.runs else 0.0
        done = min(runs_done.get(j.product_type_id, 0), j.runs)
        items.append({"kind": "build", "type_id": j.product_type_id,
                      "name": sde.type_name(j.product_type_id) if sde else str(j.product_type_id),
                      "needed": j.runs, "covered": runs_done.get(j.product_type_id, 0),
                      "estimated": done * per_run, "real": built_isk.get(j.product_type_id, 0.0),
                      "remaining": (j.runs - done) * per_run})
    # bought items not in the plan (changed plan, extra purchases): spent, no estimate
    planned = {(i["kind"], i["type_id"]) for i in items}
    for tid, isk in acquired_isk.items():
        if ("acquisition", tid) not in planned:
            items.append({"kind": "acquisition", "type_id": tid,
                          "name": sde.type_name(tid) if sde else str(tid), "needed": 0,
                          "covered": covered_qty[tid], "estimated": 0.0, "real": isk,
                          "remaining": 0.0})
    for tid, isk in built_isk.items():
        if ("build", tid) not in planned:
            items.append({"kind": "build", "type_id": tid,
                          "name": sde.type_name(tid) if sde else str(tid), "needed": 0,
                          "covered": runs_done[tid], "estimated": 0.0, "real": isk,
                          "remaining": 0.0})
    for i in items:
        i["delta"] = i["real"] - i["estimated"]

    spent_acq = sum(acquired_isk.values()) + other["acquisition"] + transport
    spent_build = sum(built_isk.values()) + other["build"]
    spent = spent_acq + spent_build
    remaining = sum(i["remaining"] for i in items)
    estimate_start = project.get("estimate_at_start")
    estimate_now = plan["build_cost"]
    forecast = spent + remaining
    base = estimate_start if estimate_start is not None else estimate_now
    covered_est = sum(i["estimated"] for i in items)
    return {
        "entries": rows_all, "items": items, "transport": transport, "volume": volume,
        "other_acquisition": other["acquisition"], "other_build": other["build"],
        "spent": spent, "spent_acquisition": spent_acq, "spent_build": spent_build,
        "remaining": remaining, "forecast": forecast, "estimate_start": estimate_start,
        "estimate_now": estimate_now, "delta": forecast - base,
        "delta_pct": (forecast - base) / base * 100 if base else None,
        # like for like: what the covered part cost against what it should have
        "covered_estimate": covered_est,
        "covered_delta": sum(i["real"] for i in items) - covered_est,
    }


def delivered_units(db: Database, project_id: int, plan: dict) -> dict[int, int]:
    """Units of each product delivered by the jobs linked to the project."""
    per_run = {j.product_type_id: (j.produced / j.runs if j.runs else 1) for j in plan["jobs"]}
    out: dict[int, int] = defaultdict(int)
    for r in db.query(
            """SELECT j.product_type_id, j.runs FROM project_costs pc
               JOIN industry_jobs j ON j.job_id = pc.ref_id
               WHERE pc.project_id = ? AND pc.source = 'job' AND j.status = 'delivered'""",
            (project_id,)):
        out[r["product_type_id"]] += int((r["runs"] or 0) * per_run.get(r["product_type_id"], 1))
    return out


def maybe_close(db: Database, project: dict, plan: dict) -> bool:
    """Close the project once every main product has been delivered."""
    if not project.get("started_at") or project.get("closed_at") or project.get("reopened"):
        return False
    wanted: dict[int, int] = defaultdict(int)
    for it in project["items"]:
        wanted[it["type_id"]] += it["quantity"]
    built = {j.product_type_id for j in plan["jobs"]}
    if not wanted or any(t not in built for t in wanted):
        return False
    got = delivered_units(db, project["id"], plan)
    if all(got.get(t, 0) >= q for t, q in wanted.items()):
        last = db.scalar(
            """SELECT MAX(j.completed_date) FROM project_costs pc
               JOIN industry_jobs j ON j.job_id = pc.ref_id
               WHERE pc.project_id = ? AND pc.source = 'job'""", (project["id"],))
        close(db, project["id"], last or now_iso())
        project["closed_at"] = last or now_iso()
        return True
    return False


def wanted_purchases(plan: dict, project_id: int, db: Database) -> dict[int, int]:
    """Items the project buys and how many are still not covered."""
    covered = {r[0]: r[1] for r in db.query(
        """SELECT type_id, SUM(quantity) FROM project_costs WHERE project_id = ?
           AND kind = 'acquisition' AND type_id IS NOT NULL GROUP BY type_id""", (project_id,))}
    return {r["type_id"]: r["quantity"] - covered.get(r["type_id"], 0) for r in plan["raw"]}


def view(db: Database, sde: Optional[SDE], project: dict, plan: dict) -> dict:
    """Everything the Costi reali tab shows; links jobs and closes as a side effect."""
    remember_plan(db, project["id"], plan)
    ambiguous_jobs: list[Any] = []
    if project.get("started_at") and not project.get("closed_at"):
        ambiguous_jobs = auto_link_jobs(db, project["id"])
    refresh_job_costs(db, project["id"])
    if project.get("started_at"):
        maybe_close(db, project, plan)
    data = summary(db, sde, project, plan)
    data["ambiguous_jobs"] = [
        {**dict(j), "cost_isk": _job_cost(j),
         "product_name": sde.type_name(j["product_type_id"]) if sde else str(j["product_type_id"])}
        for j in ambiguous_jobs]
    data["market"], data["contracts"] = [], []
    if project.get("started_at") and not project.get("closed_at"):
        wanted = wanted_purchases(plan, project["id"], db)
        data["market"] = market_suggestions(db, project["id"], project["started_at"], wanted)
        data["contracts"] = contract_suggestions(db, project["id"], project["started_at"], wanted)
    data["move_targets"] = move_targets(db, project["id"])
    data["kinds"] = {k: t(v) for k, v in KINDS.items()}
    data["sources"] = {k: t(v) for k, v in SOURCES.items()}
    return data
