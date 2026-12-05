"""Price source for estimates: ESI (CCP average price) or Janice.

Janice (https://janice.e-351.com) appraises items on a real market. Its REST
API v2: ``POST /api/rest/v2/pricer?market=<id>`` with header ``X-ApiKey`` and
a text/plain body of type ids, one per line; the answer is a list of
``{"itemType": {"eid": ...}, "immediatePrices": {...}, "top5AveragePrices":
{...}}`` with ``buyPrice``, ``sellPrice`` and ``splitPrice``.

Every estimate reads the ``est_prices`` view (see db.py), so switching source
here changes asset values, mining, contracts, projects and research alike.
Job costs (estimated item value) always use CCP's adjusted price, as EVE does.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

import requests

from dashboard.db import JANICE_COLUMNS, Database
from dashboard.i18n import N_, t

log = logging.getLogger(__name__)

JANICE_API = "https://janice.e-351.com/api/rest/v2"
# Market ids used by Janice's own Google Sheets script (E-351/janice).
JANICE_MARKETS = {
    2: "Jita 4-4",
    115: "Amarr",
    117: "Dodixie",
    116: "Rens",
    118: "Hek",
    3: "R1O-GN",
    114: "MJ-5F9",
    119: "E8-432",
    120: "R-AG7W",
    6: "NPC",
}
PRICE_KINDS = {
    "split_immediate": N_("Split (immediato)"),
    "sell_immediate": N_("Sell (immediato)"),
    "buy_immediate": N_("Buy (immediato)"),
    "split_top5": N_("Split (media top 5 ordini)"),
    "sell_top5": N_("Sell (media top 5 ordini)"),
    "buy_top5": N_("Buy (media top 5 ordini)"),
}
CHUNK = 500                      # type ids per pricer call
MAX_AGE = timedelta(hours=1)     # refetch Janice prices older than this


class JaniceError(Exception):
    pass


@dataclass
class PriceSettings:
    source: str = "esi"           # "esi" or "janice"
    janice_key: str = ""
    janice_market: int = 2
    janice_kind: str = "split_immediate"
    key_from_env: bool = False

    @property
    def use_janice(self) -> bool:
        return self.source == "janice" and bool(self.janice_key)

    @property
    def label(self) -> str:
        if self.source == "janice":
            return (f"Janice {JANICE_MARKETS.get(self.janice_market, self.janice_market)}, "
                    f"{t(PRICE_KINDS.get(self.janice_kind, self.janice_kind)).lower()}")
        return t("prezzo medio CCP (ESI)")


def _get(db: Database, key: str, default: str = "") -> str:
    row = db.one("SELECT value FROM app_settings WHERE key = ?", (key,))
    return row["value"] if row and row["value"] is not None else default


def _set(conn, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES (?, ?)", (key, value))


def load(db: Database) -> PriceSettings:
    env_key = os.environ.get("JANICE_API_KEY", "")
    key = _get(db, "janice_key")
    try:
        market = int(_get(db, "janice_market", "2"))
    except ValueError:
        market = 2
    kind = _get(db, "janice_kind", "split_immediate")
    return PriceSettings(
        source=_get(db, "price_source", "esi"),
        janice_key=key or env_key,
        janice_market=market if market in JANICE_MARKETS else 2,
        janice_kind=kind if kind in PRICE_KINDS else "split_immediate",
        key_from_env=not key and bool(env_key),
    )


def save(db: Database, source: str, market: int, kind: str,
         key: Optional[str] = None, clear_key: bool = False) -> PriceSettings:
    """Store the settings; key None keeps the saved one. Rebuilds est_prices."""
    old = load(db)
    source = source if source in ("esi", "janice") else "esi"
    market = market if market in JANICE_MARKETS else 2
    kind = kind if kind in PRICE_KINDS else "split_immediate"
    with db.connect() as conn:
        _set(conn, "price_source", source)
        _set(conn, "janice_market", str(market))
        _set(conn, "janice_kind", kind)
        if clear_key:
            _set(conn, "janice_key", "")
        elif key:
            _set(conn, "janice_key", key.strip())
        if market != old.janice_market:
            conn.execute("DELETE FROM janice_prices")  # prices of another market
    new = load(db)
    apply_view(db, new)
    return new


def apply_view(db: Database, settings: PriceSettings) -> None:
    db.set_price_view(settings.janice_kind if settings.use_janice else "")


# ── Janice API ──────────────────────────────────────────────────

def fetch_janice(api_key: str, market: int, type_ids: Iterable[int],
                 session: Optional[requests.Session] = None,
                 timeout: float = 20.0) -> dict[int, dict[str, Optional[float]]]:
    """Janice prices by type id: {type_id: {column: price}} for JANICE_COLUMNS."""
    ids = sorted({int(t) for t in type_ids})
    http = session or requests
    out: dict[int, dict[str, Optional[float]]] = {}
    for i in range(0, len(ids), CHUNK):
        chunk = ids[i:i + CHUNK]
        try:
            r = http.post(f"{JANICE_API}/pricer", params={"market": market},
                          data="\n".join(map(str, chunk)).encode(),
                          headers={"X-ApiKey": api_key, "Content-Type": "text/plain",
                                   "Accept": "application/json"},
                          timeout=timeout)
        except requests.RequestException as e:
            raise JaniceError(t("Janice non raggiungibile: {error}", error=e)) from e
        if r.status_code in (401, 403):
            raise JaniceError(t("Janice ha rifiutato la chiave API (controlla Impostazioni)"))
        if r.status_code == 429:
            raise JaniceError(t("Janice: troppe richieste, riprovo più tardi"))
        if r.status_code >= 400:
            raise JaniceError(t("Janice ha risposto {status}: {text}", status=r.status_code, text=r.text[:200]))
        try:
            data = r.json()
        except ValueError as e:
            raise JaniceError(t("Janice ha risposto con dati non validi")) from e
        for item in data if isinstance(data, list) else []:
            tid = (item.get("itemType") or {}).get("eid")
            if tid is None:
                continue
            imm = item.get("immediatePrices") or {}
            top = item.get("top5AveragePrices") or {}
            out[int(tid)] = {
                "buy_immediate": imm.get("buyPrice"),
                "sell_immediate": imm.get("sellPrice"),
                "split_immediate": imm.get("splitPrice"),
                "buy_top5": top.get("buyPrice"),
                "sell_top5": top.get("sellPrice"),
                "split_top5": top.get("splitPrice"),
            }
    return out


def _now() -> datetime:
    return datetime.now(timezone.utc)


def refresh(db: Database, type_ids: Optional[Iterable[int]] = None,
            settings: Optional[PriceSettings] = None,
            session: Optional[requests.Session] = None,
            max_age: timedelta = MAX_AGE, timeout: float = 20.0) -> int:
    """Fetch Janice prices that are missing or older than max_age.

    type_ids None: everything the dashboard values (assets, mining, contract
    items) plus every type already priced. Returns how many were fetched;
    does nothing when the source isn't Janice. Raises JaniceError.
    """
    settings = settings or load(db)
    if not settings.use_janice:
        return 0
    if type_ids is None:
        wanted = {r[0] for r in db.query(
            """SELECT type_id FROM assets WHERE is_blueprint_copy = 0
               UNION SELECT type_id FROM mining
               UNION SELECT type_id FROM contract_items
               UNION SELECT type_id FROM janice_prices""")}
    else:
        wanted = {int(t) for t in type_ids}
    if not wanted:
        return 0
    cutoff = (_now() - max_age).isoformat()
    fresh = {r[0] for r in db.query(
        "SELECT type_id FROM janice_prices WHERE updated >= ?", (cutoff,))}
    todo = wanted - fresh
    if not todo:
        return 0
    prices = fetch_janice(settings.janice_key, settings.janice_market, todo,
                          session=session, timeout=timeout)
    stamp = _now().isoformat()
    cols = ", ".join(JANICE_COLUMNS)
    with db.connect() as conn:
        conn.executemany(
            f"INSERT OR REPLACE INTO janice_prices(type_id, {cols}, updated) "
            f"VALUES (?, {', '.join('?' * len(JANICE_COLUMNS))}, ?)",
            [(tid, *(p.get(c) for c in JANICE_COLUMNS), stamp) for tid, p in prices.items()])
        # Types Janice doesn't know: remember them so we don't ask every time.
        conn.executemany(
            "INSERT OR IGNORE INTO janice_prices(type_id, updated) VALUES (?, ?)",
            [(tid, stamp) for tid in todo - set(prices)])
        conn.executemany("UPDATE janice_prices SET updated = ? WHERE type_id = ?",
                         [(stamp, tid) for tid in todo - set(prices)])
    return len(prices)


def try_refresh(db: Database, type_ids: Iterable[int],
                timeout: float = 10.0) -> tuple[int, Optional[str]]:
    """refresh() for a page: (prices fetched, error message) instead of raising."""
    try:
        return refresh(db, type_ids, timeout=timeout), None
    except JaniceError as e:
        log.warning("janice: %s", e)
        return 0, t("{error}. Uso i prezzi ESI dove mancano quelli di Janice.", error=e)


def blueprint_type_ids(sde, blueprint_type_ids: Iterable[int]) -> set[int]:
    """Products and materials (manufacturing/reaction) of some blueprints."""
    out: set[int] = set()
    for bp_id in blueprint_type_ids:
        bp = sde.get_blueprint(bp_id)
        if bp is None or bp["activity"] is None:
            continue
        act = bp["activities"][bp["activity"]]
        out.update(int(m["typeID"]) for m in act.get("materials", []))
        out.update(int(m["typeID"]) for m in act.get("products", []))
    return out


def status(db: Database) -> dict:
    row = db.one("SELECT COUNT(*) AS n, MAX(updated) AS last FROM janice_prices "
                 "WHERE split_immediate IS NOT NULL OR sell_immediate IS NOT NULL")
    err = db.one("SELECT last_error, last_ok FROM sync_state "
                 "WHERE character_id = 0 AND dataset = 'janice'")
    return {"count": row["n"] if row else 0, "last": row["last"] if row else None,
            "error": err["last_error"] if err else None}
