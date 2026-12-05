"""Read-side aggregations for the dashboard pages.

Definitions (see README "Dashboard"):
- Income = positive journal entries, plus the mining ledger valued at CCP's
  average price. Expenses = negative journal entries.
- Left out of both: "Neutro" ref types (escrow, deposits and their refunds)
  and transfers where both parties are your own linked characters.
- Market income is gross sales (no cost basis): see the Mercato page for buys.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from dashboard.categories import CATEGORIES
from dashboard.db import Database
from dashboard.i18n import N_, t

# OWN: linked characters, the only ones shown. MINE: also your characters known
# from imported history but not linked yet (their rows wait in the database);
# ISK between any two of MINE is a transfer, not income or expense.
OWN = "(SELECT character_id FROM characters)"
MINE = f"({OWN[1:-1]} UNION SELECT character_id FROM own_characters)"
COUNTED = (f"j.category != 'Neutro' AND NOT (COALESCE(j.first_party_id, 0) IN {MINE} "
           f"AND COALESCE(j.second_party_id, 0) IN {MINE}) AND j.character_id IN {OWN}")
MINING_VALUE = "m.quantity * COALESCE(p.price, 0)"

MONTHS_IT = [N_("gennaio"), N_("febbraio"), N_("marzo"), N_("aprile"), N_("maggio"),
             N_("giugno"), N_("luglio"), N_("agosto"), N_("settembre"), N_("ottobre"),
             N_("novembre"), N_("dicembre")]


def month_name(m: int) -> str:
    return t(MONTHS_IT[m - 1])


def month_label(ym: str) -> str:
    y, m = ym.split("-")
    return f"{month_name(int(m))} {y}"


def current_month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def month_bounds(ym: str) -> tuple[str, str]:
    y, m = (int(x) for x in ym.split("-"))
    start = date(y, m, 1)
    end = date(y + (m == 12), m % 12 + 1, 1)
    return start.isoformat(), end.isoformat()


def shift_month(ym: str, delta: int) -> str:
    y, m = (int(x) for x in ym.split("-"))
    idx = y * 12 + (m - 1) + delta
    return f"{idx // 12:04d}-{idx % 12 + 1:02d}"


Period = "str | tuple[str, str]"  # a month "YYYY-MM" or (start, end) ISO dates, end excluded


def bounds(period) -> tuple[str, str]:
    """[start, end) of a month "YYYY-MM" or of a (start, end) pair."""
    return tuple(period) if isinstance(period, (tuple, list)) else month_bounds(period)


def data_bounds(db: Database) -> tuple[str, str]:
    """From the first day with data (journal, mining or net worth) to tomorrow: "Tutto"."""
    first = db.scalar(f"""SELECT MIN(d) FROM (
        SELECT MIN(date) AS d FROM journal WHERE character_id IN {OWN}
        UNION ALL SELECT MIN(date) FROM mining WHERE character_id IN {OWN}
        UNION ALL SELECT MIN(date) FROM snapshots WHERE character_id IN {OWN})""")
    tomorrow = (datetime.now(timezone.utc).date() + timedelta(days=1)).isoformat()
    return (str(first)[:10] if first else current_month() + "-01"), tomorrow


def valid_month(value: Optional[str]) -> str:
    try:
        if value:
            month_bounds(value)
            return value
    except (ValueError, IndexError):
        pass
    return current_month()


def available_months(db: Database) -> list[str]:
    rows = db.query(f"SELECT DISTINCT substr(date, 1, 7) AS ym FROM journal "
                    f"WHERE character_id IN {OWN} "
                    "UNION SELECT DISTINCT substr(date, 1, 7) FROM mining ORDER BY ym DESC")
    months = [r["ym"] for r in rows]
    cur = current_month()
    if cur not in months:
        months.insert(0, cur)
    return months


@dataclass
class Slice:
    key: str
    label: str
    value: float
    color: str = ""
    extra: dict = field(default_factory=dict)


@dataclass
class ActivityStats:
    category: str
    total: float = 0.0
    hours: int = 0
    days: int = 0

    @property
    def per_hour(self) -> Optional[float]:
        return self.total / self.hours if self.hours else None

    @property
    def per_day(self) -> Optional[float]:
        return self.total / self.days if self.days else None


OTHER_COLOR = "#6b7785"


def character_colors(chars: list[dict]) -> dict[int, str]:
    """Fixed color per character (name order); past 7 characters they share gray.

    Colors follow the character, never its rank, so they stay the same across
    months and tabs.
    """
    from dashboard.categories import SERIES_COLORS
    return {c["character_id"]: (SERIES_COLORS[i] if i < 7 else OTHER_COLOR)
            for i, c in enumerate(chars)}


def characters(db: Database) -> list[dict]:
    rows = db.query(
        """SELECT c.character_id, c.name, c.corporation_id, c.alliance_id,
                  corp.name AS corporation_name, ally.name AS alliance_name
           FROM characters c
           LEFT JOIN names corp ON corp.id = c.corporation_id
           LEFT JOIN names ally ON ally.id = c.alliance_id
           ORDER BY c.name COLLATE NOCASE""")
    return [dict(r) for r in rows]


def income_rows(db: Database, ym, category: Optional[str] = None,
                character_id: Optional[int] = None) -> list[dict]:
    """Every income entry of the month (or period): journal (+) and valued mining."""
    start, end = bounds(ym)
    sql = f"""
        SELECT j.character_id, j.category, j.date, j.amount, 1 AS timed
        FROM journal j
        WHERE j.date >= :start AND j.date < :end AND j.amount > 0 AND {COUNTED}
        UNION ALL
        SELECT m.character_id, 'Mining', m.date, {MINING_VALUE}, 0
        FROM mining m LEFT JOIN est_prices p ON p.type_id = m.type_id
        WHERE m.date >= :start AND m.date < :end AND m.character_id IN {OWN}
    """
    rows = [dict(r) for r in db.query(sql, {"start": start, "end": end})]
    if category:
        rows = [r for r in rows if r["category"] == category]
    if character_id:
        rows = [r for r in rows if r["character_id"] == character_id]
    return rows


def expense_total(db: Database, ym, category: Optional[str] = None,
                  character_id: Optional[int] = None) -> float:
    start, end = bounds(ym)
    sql = (f"SELECT SUM(-j.amount) FROM journal j WHERE j.date >= ? AND j.date < ? "
           f"AND j.amount < 0 AND {COUNTED}")
    params: list = [start, end]
    if category:
        sql += " AND j.category = ?"
        params.append(category)
    if character_id:
        sql += " AND j.character_id = ?"
        params.append(character_id)
    return float(db.scalar(sql, tuple(params), default=0.0))


def expense_rows(db: Database, ym, category: Optional[str] = None) -> list[dict]:
    """Every counted expense entry of the month or period (amount positive)."""
    start, end = bounds(ym)
    sql = (f"SELECT j.character_id, j.category, j.date, -j.amount AS amount FROM journal j "
           f"WHERE j.date >= ? AND j.date < ? AND j.amount < 0 AND {COUNTED}")
    params: list = [start, end]
    if category:
        sql += " AND j.category = ?"
        params.append(category)
    return [dict(r) for r in db.query(sql, tuple(params))]


def activity_stats(rows: list[dict]) -> ActivityStats:
    s = ActivityStats(category=rows[0]["category"] if rows else "")
    s.total = sum(r["amount"] for r in rows)
    # Active hours only exist for timestamped entries; mining is per day.
    s.hours = len({r["date"][:13] for r in rows if r["timed"]})
    s.days = len({r["date"][:10] for r in rows if r["amount"] > 0})
    return s


def overview(db: Database, ym, category: Optional[str] = None,
             net: Optional[bool] = None) -> dict:
    """Month view, or any period ((start, end) ISO dates). Periods longer than
    three months chart one bar per month instead of per day. With net (default for Contratti, where buying is as common
    as selling) the daily chart and the per-character figures are income minus
    expenses, so they can go below zero."""
    from dashboard.categories import color_for
    from dashboard.charts import isk

    net = (category == "Contratti") if net is None else net
    rows = income_rows(db, ym, category)
    chars = characters(db)
    names = {c["character_id"]: c["name"] for c in chars}
    color_by_char = character_colors(chars)

    total = activity_stats(rows)
    by_cat: dict[str, list[dict]] = defaultdict(list)
    by_char: dict[int, float] = defaultdict(float)
    by_day: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for r in rows:
        by_cat[r["category"]].append(r)
        by_char[r["character_id"]] += r["amount"]
        by_day[r["date"][:10]][r["category"]] += r["amount"]
    out_by_day: dict[str, float] = defaultdict(float)
    if net:
        for r in expense_rows(db, ym, category):
            by_char[r["character_id"]] -= r["amount"]
            out_by_day[r["date"][:10]] += r["amount"]

    stats = {c: activity_stats(rs) for c, rs in by_cat.items()}
    for c, s in stats.items():
        s.category = c
    source_slices = [Slice(c, c, stats[c].total, color_for(c))
                     for c in CATEGORIES if c in stats and stats[c].total > 0]
    char_rows = sorted(
        (Slice(str(cid), names.get(cid, f"#{cid}"), v, color_by_char.get(cid, OTHER_COLOR))
         for cid, v in by_char.items() if v > 0 or (net and v < 0)),
        key=lambda s: -s.value)
    # Characters beyond the 7 colored slots share one gray "Altri" slice.
    # A donut can only show shares of a positive total.
    char_slices = [s for s in char_rows if s.color != OTHER_COLOR and s.value > 0]
    others = [s for s in char_rows if s.color == OTHER_COLOR and s.value > 0]
    if others:
        char_slices.append(Slice("others", f"Altri ({len(others)})",
                                 sum(s.value for s in others), OTHER_COLOR))

    with_hours = [s for s in stats.values() if s.per_hour]
    with_days = [s for s in stats.values() if s.per_day]
    start, end = bounds(ym)
    d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    today = datetime.now(timezone.utc).date()
    last = min(d1 - timedelta(days=1), today)
    monthly = (d1 - d0).days > 93
    one_month = (d0.year, d0.month) == (last.year, last.month)

    def tip_for(title: str, parts: dict, spent: float) -> tuple[float, str]:
        total_day = sum(parts.values())
        if net:
            return total_day - spent, "\n".join([
                t("{when}: netto {net} ISK", when=title, net=isk(total_day - spent)),
                t("Entrate: {isk}", isk=isk(total_day)), t("Uscite: {isk}", isk=isk(spent))])
        tip = f"{title}: {isk(total_day)} ISK"
        for c in CATEGORIES:
            if parts.get(c):
                tip += f"\n{t(c)}: {isk(parts[c])}"
        return total_day, tip

    days = []
    if monthly:
        by_month: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
        out_by_month: dict[str, float] = defaultdict(float)
        for key, parts in by_day.items():
            for c, v in parts.items():
                by_month[key[:7]][c] += v
        for key, v in out_by_day.items():
            out_by_month[key[:7]] += v
        ym_i, ym_last = d0.strftime("%Y-%m"), last.strftime("%Y-%m")
        while ym_i <= ym_last:
            value, tip = tip_for(month_label(ym_i), by_month[ym_i], out_by_month.get(ym_i, 0.0))
            days.append({"date": ym_i, "label": month_label(ym_i)[:3] + " " + ym_i[2:4],
                         "total": value, "parts": dict(by_month[ym_i]), "tip": tip})
            ym_i = shift_month(ym_i, 1)
    else:
        d = d0
        while d <= last:
            key = d.isoformat()
            value, tip = tip_for(f"{d.day} {month_name(d.month)}", by_day[key],
                                 out_by_day.get(key, 0.0))
            days.append({"date": key, "label": str(d.day) if one_month else f"{d.day}/{d.month}",
                         "total": value, "parts": dict(by_day[key]), "tip": tip})
            d += timedelta(days=1)

    return {
        "total": total,
        "expenses": expense_total(db, ym, category),
        "stats": stats,
        "best_hour": max(with_hours, key=lambda s: s.per_hour) if with_hours else None,
        "best_day": max(with_days, key=lambda s: s.per_day) if with_days else None,
        "by_source": source_slices,
        "by_character": char_slices,
        "by_character_all": char_rows,
        "days": days,
        "char_colors": color_by_char,
        "net": net,
        "bucket": "month" if monthly else "day",
    }


def monthly_series(db: Database, months: int = 12, end_month: Optional[str] = None,
                   character_id: Optional[int] = None) -> list[dict]:
    end_month = end_month or current_month()
    out = []
    for i in range(months - 1, -1, -1):
        ym = shift_month(end_month, -i)
        income = sum(r["amount"] for r in income_rows(db, ym, character_id=character_id))
        out.append({"month": ym, "label": month_label(ym)[:3] + " " + ym[2:4],
                    "income": income, "expenses": expense_total(db, ym, character_id=character_id)})
    return out


def category_table(db: Database, ym: str, character_id: Optional[int] = None) -> list[dict]:
    start, end = month_bounds(ym)
    sql = f"""SELECT j.category,
                     SUM(CASE WHEN j.amount > 0 THEN j.amount ELSE 0 END) AS income,
                     SUM(CASE WHEN j.amount < 0 THEN -j.amount ELSE 0 END) AS expenses,
                     COUNT(*) AS n
              FROM journal j WHERE j.date >= ? AND j.date < ? AND {COUNTED}"""
    params: list = [start, end]
    if character_id:
        sql += " AND j.character_id = ?"
        params.append(character_id)
    sql += " GROUP BY j.category"
    rows = {r["category"]: dict(r) for r in db.query(sql, tuple(params))}
    mining = sum(r["amount"] for r in income_rows(db, ym, "Mining", character_id))
    if mining:
        rows["Mining"] = {"category": "Mining", "income": mining, "expenses": 0.0, "n": 0}
    return [dict(rows[c], net=rows[c]["income"] - rows[c]["expenses"])
            for c in CATEGORIES if c in rows]


def journal_page(db: Database, ym: str, character_id: Optional[int] = None,
                 category: Optional[str] = None, page: int = 1,
                 per_page: int = 100) -> tuple[list[dict], int]:
    start, end = month_bounds(ym)
    where = [f"j.date >= ? AND j.date < ? AND j.character_id IN {OWN}"]
    params: list = [start, end]
    if character_id:
        where.append("j.character_id = ?")
        params.append(character_id)
    if category:
        where.append("j.category = ?")
        params.append(category)
    cond = " AND ".join(where)
    total = int(db.scalar(f"SELECT COUNT(*) FROM journal j WHERE {cond}", tuple(params), 0))
    rows = db.query(
        f"""SELECT j.*, c.name AS character_name,
                   (COALESCE(j.first_party_id, 0) IN {MINE}
                    AND COALESCE(j.second_party_id, 0) IN {MINE}) AS internal
            FROM journal j JOIN characters c ON c.character_id = j.character_id
            WHERE {cond} ORDER BY j.date DESC, j.id DESC LIMIT ? OFFSET ?""",
        tuple(params) + (per_page, (page - 1) * per_page))
    return [dict(r) for r in rows], total


# ── wealth ──────────────────────────────────────────────────────

def wealth_now(db: Database) -> dict[int, dict]:
    """Latest wallet and asset value per character."""
    out: dict[int, dict] = {}
    for c in characters(db):
        cid = c["character_id"]
        wallet = db.scalar("SELECT wallet FROM snapshots WHERE character_id=? AND wallet "
                           "IS NOT NULL ORDER BY date DESC LIMIT 1", (cid,), 0.0)
        assets = db.scalar("SELECT assets_value FROM snapshots WHERE character_id=? AND "
                           "assets_value IS NOT NULL ORDER BY date DESC LIMIT 1", (cid,), 0.0)
        out[cid] = {"wallet": wallet, "assets": assets}
    return out


def wealth_series(db: Database, days: int = 90, period: Optional[Period] = None) -> list[dict]:
    """Daily totals (wallet, assets) over all characters, last known value carried forward.
    With a period (month or (start, end) with end excluded) only its days, up to today;
    otherwise the last `days` days."""
    if period is not None:
        since, until = bounds(period)
        since, until = since[:10], until[:10]
    else:
        since = (datetime.now(timezone.utc).date() - timedelta(days=days)).isoformat()
        until = "9999-12-31"
    rows = db.query(f"SELECT * FROM snapshots WHERE character_id IN {OWN} ORDER BY date")
    if not rows:
        return []
    by_date: dict[str, list] = defaultdict(list)
    for r in rows:
        by_date[r["date"]].append(r)
    last_wallet: dict[int, float] = {}
    last_assets: dict[int, float] = {}
    out = []
    d = date.fromisoformat(rows[0]["date"])
    today = datetime.now(timezone.utc).date()
    while d <= today:
        key = d.isoformat()
        for r in by_date.get(key, []):
            if r["wallet"] is not None:
                last_wallet[r["character_id"]] = r["wallet"]
            if r["assets_value"] is not None:
                last_assets[r["character_id"]] = r["assets_value"]
        if key >= until:
            break
        if key >= since:
            w, a = sum(last_wallet.values()), sum(last_assets.values())
            out.append({"date": key, "wallet": w, "assets": a, "total": w + a})
        d += timedelta(days=1)
    return out


# ── market ──────────────────────────────────────────────────────

def market_summary(db: Database, ym: str, character_id: Optional[int] = None) -> dict:
    start, end = month_bounds(ym)
    where = f"t.date >= ? AND t.date < ? AND t.character_id IN {OWN}"
    params: list = [start, end]
    if character_id:
        where += " AND t.character_id = ?"
        params.append(character_id)
    tot = db.one(f"""SELECT
            SUM(CASE WHEN t.is_buy = 0 THEN t.quantity * t.unit_price ELSE 0 END) AS sold,
            SUM(CASE WHEN t.is_buy = 1 THEN t.quantity * t.unit_price ELSE 0 END) AS bought,
            COUNT(*) AS n FROM transactions t WHERE {where}""", tuple(params))
    fees = expense_total(db, ym, "Mercato", character_id)

    def top(is_buy: int) -> list[dict]:
        return [dict(r) for r in db.query(
            f"""SELECT t.type_id, COALESCE(n.name, '#' || t.type_id) AS name,
                       SUM(t.quantity) AS qty, SUM(t.quantity * t.unit_price) AS value,
                       SUM(t.quantity * t.unit_price) / SUM(t.quantity) AS avg_price
                FROM transactions t LEFT JOIN names n ON n.id = t.type_id
                WHERE {where} AND t.is_buy = ? GROUP BY t.type_id
                ORDER BY value DESC LIMIT 15""", tuple(params) + (is_buy,))]

    recent = [dict(r) for r in db.query(
        f"""SELECT t.*, COALESCE(n.name, '#' || t.type_id) AS type_name,
                   COALESCE(l.name, '#' || t.location_id) AS location_name,
                   c.name AS character_name
            FROM transactions t
            LEFT JOIN names n ON n.id = t.type_id
            LEFT JOIN names l ON l.id = t.location_id
            JOIN characters c ON c.character_id = t.character_id
            WHERE {where} ORDER BY t.date DESC LIMIT 200""", tuple(params))]
    return {"sold": tot["sold"] or 0.0, "bought": tot["bought"] or 0.0, "n": tot["n"] or 0,
            "fees": fees, "top_sold": top(0), "top_bought": top(1), "recent": recent}


def open_orders(db: Database, character_id: Optional[int] = None) -> list[dict]:
    sql = f"""SELECT o.*, COALESCE(n.name, '#' || o.type_id) AS type_name,
                     COALESCE(l.name, '#' || o.location_id) AS location_name,
                     c.name AS character_name
              FROM orders o LEFT JOIN names n ON n.id = o.type_id
              LEFT JOIN names l ON l.id = o.location_id
              JOIN characters c ON c.character_id = o.character_id
              WHERE o.character_id IN {OWN}"""
    params: tuple = ()
    if character_id:
        sql += " AND o.character_id = ?"
        params = (character_id,)
    return [dict(r) for r in db.query(sql + " ORDER BY o.is_buy_order, type_name", params)]


# ── assets ──────────────────────────────────────────────────────

def asset_view(db: Database, character_id: Optional[int] = None,
               search: Optional[str] = None) -> dict:
    rows = [dict(r) for r in db.query(
        f"""SELECT a.*, COALESCE(n.name, '#' || a.type_id) AS type_name,
                   CASE WHEN a.is_blueprint_copy = 1 THEN 0
                        ELSE COALESCE(p.price, 0) END AS price
            FROM assets a LEFT JOIN names n ON n.id = a.type_id
            LEFT JOIN est_prices p ON p.type_id = a.type_id
            WHERE a.character_id IN {OWN}""")]
    parent = {r["item_id"]: r["location_id"] for r in rows}

    def root(loc: int) -> int:
        seen = 0
        while loc in parent and seen < 20:
            loc = parent[loc]
            seen += 1
        return loc

    loc_ids = {root(r["location_id"]) for r in rows}
    loc_names = {}
    if loc_ids:
        marks = ",".join("?" * len(loc_ids))
        loc_names = {r["id"]: r["name"] for r in db.query(
            f"SELECT id, name FROM names WHERE id IN ({marks})", tuple(loc_ids))}

    by_char: dict[int, float] = defaultdict(float)
    by_loc: dict[int, float] = defaultdict(float)
    items: dict[int, dict] = {}
    for r in rows:
        if character_id and r["character_id"] != character_id:
            continue
        value = r["quantity"] * r["price"]
        r["value"] = value
        r["root_location"] = root(r["location_id"])
        by_char[r["character_id"]] += value
        by_loc[r["root_location"]] += value
        it = items.setdefault(r["type_id"], {"type_id": r["type_id"], "name": r["type_name"],
                                             "qty": 0, "value": 0.0, "price": r["price"]})
        it["qty"] += r["quantity"]
        it["value"] += value

    names = {c["character_id"]: c["name"] for c in characters(db)}
    found = []
    if search:
        needle = search.lower()
        found = sorted(
            ({**r, "character_name": names.get(r["character_id"], ""),
              "location_name": loc_names.get(r["root_location"], f"#{r['root_location']}")}
             for r in rows if "value" in r and needle in r["type_name"].lower()),
            key=lambda r: -r["value"])[:300]
    return {
        "total": sum(by_char.values()),
        "by_character": sorted(({"character_id": c, "name": names.get(c, f"#{c}"), "value": v}
                                for c, v in by_char.items()), key=lambda x: -x["value"]),
        "by_location": sorted(({"location_id": l, "name": loc_names.get(l, f"#{l}"), "value": v}
                               for l, v in by_loc.items()), key=lambda x: -x["value"])[:30],
        "top_items": sorted(items.values(), key=lambda x: -x["value"])[:50],
        "search": found,
        "count": sum(1 for r in rows if "value" in r),
    }


def sync_status(db: Database) -> dict[int, dict[str, dict]]:
    out: dict[int, dict[str, dict]] = defaultdict(dict)
    for r in db.query("SELECT * FROM sync_state"):
        out[r["character_id"]][r["dataset"]] = dict(r)
    return out


# ── contracts ───────────────────────────────────────────────────

CONTRACT_TYPES_IT = {"item_exchange": N_("Scambio oggetti"), "auction": N_("Asta"),
                     "courier": N_("Corriere"), "loan": N_("Prestito"), "unknown": N_("Sconosciuto")}
CONTRACT_STATUS_IT = {"outstanding": N_("Aperto"), "in_progress": N_("In corso"),
                      "finished_issuer": N_("Completato"), "finished_contractor": N_("Completato"),
                      "finished": N_("Completato"), "cancelled": N_("Annullato"), "rejected": N_("Rifiutato"),
                      "failed": N_("Fallito"), "deleted": N_("Eliminato"), "reversed": N_("Stornato")}


def contract_view(db: Database, ym: str, character_id: Optional[int] = None) -> dict:
    """ISK per contract in the month, from journal entries linked by context_id.

    Same rules as the other totals: escrow/deposits and contracts between your
    own characters are left out.
    """
    start, end = month_bounds(ym)
    where = f"j.date >= ? AND j.date < ? AND {COUNTED} AND j.category = 'Contratti'"
    params: list = [start, end]
    if character_id:
        where += " AND j.character_id = ?"
        params.append(character_id)
    entries = [dict(r) for r in db.query(
        f"""SELECT j.*, c.name AS character_name FROM journal j
            JOIN characters c ON c.character_id = j.character_id
            WHERE {where} ORDER BY j.date DESC""", tuple(params))]

    own = {c["character_id"] for c in characters(db)} | {
        r["character_id"] for r in db.query("SELECT character_id FROM own_characters")}
    names = {}

    def name(i: Optional[int]) -> str:
        if not i:
            return ""
        if i not in names:
            names[i] = db.scalar("SELECT name FROM names WHERE id = ?", (i,), f"#{i}")
        return names[i]

    groups: dict = {}
    for e in entries:
        key = e["context_id"] if e["context_id_type"] == "contract_id" and e["context_id"] else None
        g = groups.setdefault(key, {"contract_id": key, "income": 0.0, "expenses": 0.0,
                                    "entries": [], "characters": set(), "last": e["date"]})
        g["income" if e["amount"] > 0 else "expenses"] += abs(e["amount"])
        g["entries"].append(e)
        g["characters"].add(e["character_name"])

    out = []
    for key, g in groups.items():
        g["net"] = g["income"] - g["expenses"]
        g["characters"] = sorted(g["characters"])
        g["contract"] = None
        g["items_given"], g["items_asked"] = [], []
        if key is not None:
            row = db.one("SELECT * FROM contracts WHERE contract_id = ?", (key,))
            if row:
                c = dict(row)
                c["type_it"] = CONTRACT_TYPES_IT.get(c["type"] or "", c["type"] or "")
                c["status_it"] = CONTRACT_STATUS_IT.get(c["status"] or "", c["status"] or "")
                other = (c["acceptor_id"] or c["assignee_id"]) if c["issuer_id"] in own \
                    else c["issuer_id"]
                c["counterparty_id"] = other
                c["counterparty"] = name(other)
                c["counterparty_own"] = other in own
                c["start_location"] = name(c["start_location_id"])
                c["end_location"] = name(c["end_location_id"])
                g["contract"] = c
                for it in db.query(
                    """SELECT ci.*, COALESCE(n.name, '#' || ci.type_id) AS type_name,
                              COALESCE(p.price, 0) AS price
                       FROM contract_items ci LEFT JOIN names n ON n.id = ci.type_id
                       LEFT JOIN est_prices p ON p.type_id = ci.type_id
                       WHERE ci.contract_id = ? ORDER BY ci.quantity * price DESC""", (key,)):
                    (g["items_given"] if it["is_included"] else g["items_asked"]).append(dict(it))
        if g["contract"] is None and g["entries"]:
            # No contract details (older than ESI's window): show the other party.
            e = g["entries"][0]
            other = e["second_party_id"] if e["first_party_id"] in own else e["first_party_id"]
            g["counterparty"] = name(other)
        out.append(g)
    out.sort(key=lambda g: g["last"], reverse=True)
    return {
        "contracts": out,
        "income": sum(g["income"] for g in out),
        "expenses": sum(g["expenses"] for g in out),
        "count": sum(1 for g in out if g["contract_id"] is not None),
    }


# ── insight: clients and suppliers ──────────────────────────────

INSIGHT_SPANS = {"1": N_("Mese selezionato"), "3": N_("Ultimi 3 mesi"),
                 "12": N_("Ultimi 12 mesi"), "all": N_("Tutto lo storico")}
NPC_IDS = "BETWEEN 500000 AND 3999999"  # factions, NPC corporations, agents
# Corporations of your characters: wallet moves with them are transfers too.
OWN_CORPS = "(SELECT corporation_id FROM characters WHERE corporation_id IS NOT NULL)"


def span_bounds(ym: str, span: str) -> tuple[Optional[str], str]:
    """Period ending with month ym: 1, 3 or 12 months, or everything before it."""
    end = month_bounds(ym)[1]
    if span == "all":
        return None, end
    return month_bounds(shift_month(ym, -(int(span) - 1)))[0], end


def _counterparty_rows(db: Database, start: Optional[str], end: str,
                       character_id: Optional[int] = None,
                       only: Optional[list[int]] = None) -> list:
    """The journal entries and market transactions counterparties() adds up."""
    where_j, where_t, params_j, params_t = ["j.date < ?"], ["t.date < ?"], [end], [end]
    if start:
        where_j.append("j.date >= ?"); params_j.append(start)
        where_t.append("t.date >= ?"); params_t.append(start)
    if character_id:
        where_j.append("j.character_id = ?"); params_j.append(character_id)
        where_t.append("t.character_id = ?"); params_t.append(character_id)
    extra, params_o = "", []
    if only:
        extra = f" AND cp IN ({','.join('?' * len(only))})"
        params_o = list(only)
    return db.query(
        f"""SELECT * FROM (
              SELECT CASE WHEN j.first_party_id IN {MINE} THEN j.second_party_id
                          ELSE j.first_party_id END AS cp, j.amount, j.category,
                     j.date, j.character_id, 'journal' AS source, j.ref_type,
                     j.description, j.reason, NULL AS type_id, NULL AS quantity,
                     NULL AS unit_price, j.context_id, j.context_id_type
              FROM journal j
              WHERE {COUNTED}
                AND (j.ref_type != 'market_transaction' OR NOT EXISTS (
                     SELECT 1 FROM transactions t2 WHERE t2.character_id = j.character_id
                       AND (t2.journal_ref_id = j.id
                            OR (j.context_id_type = 'market_transaction_id'
                                AND t2.transaction_id = j.context_id))))
                AND {' AND '.join(where_j)}
              UNION ALL
              SELECT t.client_id, CASE WHEN t.is_buy THEN -1 ELSE 1 END
                                  * t.quantity * t.unit_price, 'Mercato',
                     t.date, t.character_id, 'market', CASE WHEN t.is_buy THEN 'buy'
                     ELSE 'sell' END, NULL, NULL, t.type_id, t.quantity, t.unit_price, NULL, NULL
              FROM transactions t
              WHERE t.character_id IN {OWN} AND {' AND '.join(where_t)}
            ) WHERE cp IS NOT NULL AND cp != 0 AND NOT (cp {NPC_IDS})
              AND cp NOT IN {MINE} AND cp NOT IN {OWN_CORPS}{extra}
            ORDER BY date DESC""", (*params_j, *params_t, *params_o))


def _contracts_with_items(db: Database, ids: set[int]) -> dict[int, dict]:
    """Synced contracts with their items, seen from your side: "given" are the
    items you handed over, "received" the ones you got."""
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    mine = {r[0] for r in db.query(MINE[1:-1])}
    out: dict[int, dict] = {}
    for c in db.query(f"SELECT * FROM contracts WHERE contract_id IN ({marks})", tuple(ids)):
        c = dict(c)
        c["type_it"] = CONTRACT_TYPES_IT.get(c["type"] or "", c["type"] or "")
        c["status_it"] = CONTRACT_STATUS_IT.get(c["status"] or "", c["status"] or "")
        c["you_issued"] = c["issuer_id"] in mine
        c["given"], c["received"], c["items_value"] = [], [], 0.0
        out[c["contract_id"]] = c
    for it in db.query(
            f"""SELECT ci.contract_id, ci.type_id, ci.quantity, ci.is_included,
                       n.name AS type_name, COALESCE(p.price, 0) AS price
                FROM contract_items ci LEFT JOIN names n ON n.id = ci.type_id
                LEFT JOIN est_prices p ON p.type_id = ci.type_id
                WHERE ci.contract_id IN ({marks}) ORDER BY ci.record_id""", tuple(ids)):
        c = out.get(it["contract_id"])
        if c is None:
            continue
        item = {**dict(it), "value": it["quantity"] * it["price"],
                "type_name": it["type_name"] or f"#{it['type_id']}"}
        # is_included: offered by the issuer; asked otherwise
        gave = bool(it["is_included"]) == c["you_issued"]
        (c["given"] if gave else c["received"]).append(item)
        c["items_value"] += item["value"] if not gave else -item["value"]
    return out


def counterparty_detail(db: Database, ym: str, span: str, cp: int, by: str,
                        character_id: Optional[int] = None, limit: int = 1000) -> dict:
    """Entries behind one row of Insight (a person, or a corporation and its people)."""
    start, end = span_bounds(ym, span)
    ids = [cp]
    if by == "corp":
        ids += [r["character_id"] for r in db.query(
            "SELECT character_id FROM affiliations WHERE corporation_id = ?", (cp,))]
    rows = [dict(r) for r in _counterparty_rows(db, start, end, character_id, ids)]
    lookup = {r["id"]: r["name"] for r in db.query(
        f"SELECT id, name FROM names WHERE id IN ({','.join('?' * len(ids))})", tuple(ids))}
    chars = {c["character_id"]: c["name"] for c in characters(db)}
    types = {r["id"]: r["name"] for r in db.query(
        "SELECT id, name FROM names WHERE id IN (SELECT DISTINCT type_id FROM transactions)")}
    contracts = _contracts_with_items(db, {r["context_id"] for r in rows
                                           if r["context_id_type"] == "contract_id"
                                           and r["context_id"]})
    for r in rows:
        if r["context_id_type"] == "contract_id" and r["context_id"]:
            r["contract"] = contracts.get(r["context_id"])
            r["contract_id"] = r["context_id"]
        r["character_name"] = chars.get(r["character_id"], f"#{r['character_id']}")
        r["party_name"] = lookup.get(r["cp"], f"#{r['cp']}")
        r["type_name"] = types.get(r["type_id"], f"#{r['type_id']}") if r["type_id"] else None
    return {"id": cp, "name": lookup.get(cp, f"#{cp}"), "by": by, "count": len(rows),
            "income": sum(r["amount"] for r in rows if r["amount"] > 0),
            "expenses": -sum(r["amount"] for r in rows if r["amount"] < 0),
            "rows": rows[:limit], "truncated": len(rows) > limit}


def counterparties(db: Database, start: Optional[str], end: str,
                   character_id: Optional[int] = None) -> list[dict]:
    """ISK exchanged with each other player or corporation in [start, end).

    Market trades come from wallet transactions (buyer/seller = client_id,
    value = quantity × unit price), or from the journal entry when its
    transaction is missing (history imported from RIFT); everything else
    (contracts, donations…) from the journal, with the party that isn't one of your characters.
    Left out: NPCs (bounties, taxes, broker fees), escrow/deposits (Neutro),
    ISK moved between your own characters (linked or known from an import)
    and to/from your characters' corporations: transfers ("giroconti"), not
    clients or suppliers.
    income = what they paid you (clients), expenses = what you paid them
    (suppliers).
    """
    rows = _counterparty_rows(db, start, end, character_id)
    agg: dict[int, dict] = {}
    for r in rows:
        a = agg.setdefault(r["cp"], {"id": r["cp"], "income": 0.0, "expenses": 0.0, "n": 0,
                                     "cats": defaultdict(float)})
        if r["amount"] > 0:
            a["income"] += r["amount"]
        else:
            a["expenses"] -= r["amount"]
        a["n"] += 1
        a["cats"][r["category"]] += abs(r["amount"])
    if not agg:
        return []
    info = {r["id"]: dict(r) for r in db.query(
        f"""SELECT n.id, n.name, n.category, a.corporation_id, a.alliance_id,
                   corp.name AS corporation_name, ally.name AS alliance_name
            FROM names n
            LEFT JOIN affiliations a ON a.character_id = n.id
            LEFT JOIN names corp ON corp.id = a.corporation_id
            LEFT JOIN names ally ON ally.id = a.alliance_id
            WHERE n.id IN ({','.join('?' * len(agg))})""", tuple(agg))}
    out = []
    for cid, a in agg.items():
        i = info.get(cid, {})
        kind = i.get("category") or "unknown"
        corp_id = cid if kind == "corporation" else i.get("corporation_id")
        out.append({
            **a, "kind": kind, "name": i.get("name") or f"#{cid}",
            "corporation_id": corp_id,
            "corporation_name": i.get("name") if kind == "corporation"
            else i.get("corporation_name"),
            "alliance_name": i.get("alliance_name"),
            "total": a["income"] + a["expenses"],
            "cat_volume": dict(a["cats"]),
            "cats": [c for c, _ in sorted(a["cats"].items(), key=lambda kv: -kv[1])],
        })
    return out


def group_by_corporation(people: list[dict]) -> list[dict]:
    """Sum counterparties per corporation (characters whose corporation is unknown
    stay on their own)."""
    corps: dict[int, dict] = {}
    alone: list[dict] = []
    for p in people:
        if not p["corporation_id"]:
            alone.append(p)
            continue
        c = corps.setdefault(p["corporation_id"], {
            "id": p["corporation_id"], "kind": "corporation",
            "name": p["corporation_name"] or f"#{p['corporation_id']}",
            "alliance_name": p["alliance_name"], "income": 0.0, "expenses": 0.0, "n": 0,
            "members": [], "cats": defaultdict(float)})
        c["income"] += p["income"]
        c["expenses"] += p["expenses"]
        c["n"] += p["n"]
        if p["kind"] != "corporation":
            c["members"].append(p["name"])
        for cat, v in p["cat_volume"].items():
            c["cats"][cat] += v
    for c in corps.values():
        c["total"] = c["income"] + c["expenses"]
        c["cats"] = [k for k, _ in sorted(c["cats"].items(), key=lambda kv: -kv[1])]
        c["members"].sort(key=str.lower)
    return list(corps.values()) + alone


def insight(db: Database, ym: str, span: str, by: str,
            character_id: Optional[int] = None, top: int = 15) -> dict:
    start, end = span_bounds(ym, span)
    people = counterparties(db, start, end, character_id)
    rows = group_by_corporation(people) if by == "corp" else people
    income = sum(r["income"] for r in rows)
    expenses = sum(r["expenses"] for r in rows)
    clients = sorted((r for r in rows if r["income"] > 0), key=lambda r: -r["income"])
    suppliers = sorted((r for r in rows if r["expenses"] > 0), key=lambda r: -r["expenses"])
    by_volume = sorted(rows, key=lambda r: -r["total"])
    return {
        "start": start, "end": end, "count": len(rows), "income": income,
        "expenses": expenses, "clients": clients[:top], "suppliers": suppliers[:top],
        "by_volume": by_volume[:top * 2],
        "clients_n": len(clients), "suppliers_n": len(suppliers),
    }
