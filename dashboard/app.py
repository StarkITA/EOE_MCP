"""Starlette web app: EVE SSO login, session cookie, pages."""

from __future__ import annotations

import base64
import contextlib
import hashlib
import hmac
import json
import logging
import secrets
import sys
import time
from pathlib import Path
from typing import Callable, Optional
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlencode, urlparse

import anyio
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from eve_esi.auth import EVEAuth
from eve_esi.config import AppConfig
from eve_esi.facilities import rig_activity

from dashboard import charts, i18n, pricing, queries, real_costs
from dashboard.i18n import N_, t
from dashboard.categories import CATEGORIES, color_for, nice_ref_type
from dashboard.db import Database
from dashboard.settings import DashboardSettings
from dashboard.sync import DATASETS, Syncer

log = logging.getLogger("dashboard")


class LanguageMiddleware:
    """Set the interface language chosen in Impostazioni for each request."""

    def __init__(self, app, db: Database):
        self.app, self.db = app, db

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not scope["path"].startswith("/static"):
            i18n.set_language(i18n.load(self.db))
        await self.app(scope, receive, send)
HERE = Path(__file__).parent
COOKIE = "eve_dash_session"
IMAGE_SERVER = "https://images.evetech.net"


def static_version() -> str:
    """Short hash of the static files, appended as ?v= so browsers and proxies
    fetch the new CSS/JS after an update instead of a cached copy."""
    import hashlib
    h = hashlib.sha256()
    for f in sorted((HERE / "static").glob("*")):
        if f.is_file():
            h.update(f.name.encode())
            h.update(f.read_bytes())
    return h.hexdigest()[:10]
TABS = [N_("Tutto")] + [c for c in CATEGORIES if c != "Trasferimenti"]


# ── session cookie ──────────────────────────────────────────────

class Sessions:
    """Stateless signed cookie: base64(json).hmac-sha256."""

    def __init__(self, secret: str, max_age: int):
        self.key = hashlib.sha256(secret.encode()).digest()
        self.max_age = max_age

    def _sign(self, payload: bytes) -> str:
        return hmac.new(self.key, payload, hashlib.sha256).hexdigest()

    def dump(self, character_id: int) -> str:
        payload = base64.urlsafe_b64encode(
            json.dumps({"cid": character_id, "iat": int(time.time())}).encode()).decode()
        return f"{payload}.{self._sign(payload.encode())}"

    def load(self, value: Optional[str]) -> Optional[dict]:
        if not value or "." not in value:
            return None
        payload, sig = value.rsplit(".", 1)
        if not hmac.compare_digest(sig, self._sign(payload.encode())):
            return None
        try:
            data = json.loads(base64.urlsafe_b64decode(payload.encode()))
        except (ValueError, json.JSONDecodeError):
            return None
        if time.time() - data.get("iat", 0) > self.max_age:
            return None
        return data


class PendingSSO:
    """SSO logins in progress: state -> (code_verifier, mode, created)."""

    def __init__(self, ttl: int = 600):
        self.ttl = ttl
        self._items: dict[str, tuple[Optional[str], str, float]] = {}

    def add(self, verifier: Optional[str], mode: str, state: str) -> None:
        self._expire()
        self._items[state] = (verifier, mode, time.time())

    def pop(self, state: Optional[str]) -> Optional[tuple[Optional[str], str]]:
        self._expire()
        item = self._items.pop(state or "", None)
        return (item[0], item[1]) if item else None

    def _expire(self) -> None:
        now = time.time()
        for k in [k for k, v in self._items.items() if now - v[2] > self.ttl]:
            del self._items[k]


# ── app factory ─────────────────────────────────────────────────

def create_app(
    settings: DashboardSettings,
    load_config: Optional[Callable[[], AppConfig]] = None,
    db: Optional[Database] = None,
    syncer: Optional[Syncer] = None,
) -> Starlette:
    load_config = load_config or AppConfig.load
    db = db or Database(settings.db_path)
    pricing.apply_view(db, pricing.load(db))  # JANICE_API_KEY may have changed

    def dashboard_config() -> AppConfig:
        """config.yaml as the MCP reads it; with own_callback, the dashboard's callback URL.

        By default the MCP's callback (config.yaml) is reused: the MCP forwards
        logins whose state starts with "dash-" to this app's callback route.
        """
        config = load_config().model_copy(deep=True)
        if settings.own_callback:
            config.eve_sso.callback_url = settings.callback_url
        return config

    def sso_callback_url() -> str:
        try:
            return dashboard_config().eve_sso.callback_url
        except ValueError:
            return settings.callback_url

    syncer = syncer or Syncer(db, load_config, interval=settings.sync_interval)
    sessions = Sessions(settings.secret, settings.session_days * 86400)
    pending = PendingSSO()

    env = Environment(loader=FileSystemLoader(HERE / "templates"),
                      autoescape=select_autoescape(["html"]))
    env.filters["isk"] = charts.isk
    env.filters["month_label"] = queries.month_label
    env.filters["ref_type"] = nice_ref_type
    env.globals.update(IMAGE_SERVER=IMAGE_SERVER, color_for=color_for, charts=charts,
                       CATEGORIES=CATEGORIES, set=set, STATIC_V=static_version(),
                       _=t, cat_label=t)

    def error_page(title: str, message: str, status: int) -> HTMLResponse:
        return HTMLResponse(env.get_template("error.html").render(
            title=title, message=message, LANG=i18n.language()), status_code=status)

    def render(request: Request, name: str, http_status: int = 200, **ctx) -> HTMLResponse:
        ctx.setdefault("user", getattr(request.state, "user", None))
        ctx.setdefault("path", request.url.path)
        ctx.setdefault("price_settings", pricing.load(db))
        ctx.setdefault("LANG", i18n.language())
        return HTMLResponse(env.get_template(name).render(request=request, **ctx),
                            status_code=http_status)

    def linked_characters() -> dict:
        try:
            return EVEAuth(load_config()).list_characters()
        except ValueError:
            return {}

    def user_of(request: Request) -> Optional[dict]:
        data = sessions.load(request.cookies.get(COOKIE))
        if not data:
            return None
        tokens = linked_characters()
        if data["cid"] not in tokens:  # character unlinked meanwhile
            return None
        return {"character_id": data["cid"], "name": tokens[data["cid"]].character_name}

    def same_origin(request: Request) -> bool:
        origin = request.headers.get("origin") or request.headers.get("referer")
        if not origin:
            return True  # SameSite=Lax cookie already blocks cross-site POSTs
        return urlparse(origin).netloc == request.headers.get("host", request.url.netloc)

    def page(fn):
        """Require a session; redirect to /login otherwise."""
        async def wrapper(request: Request) -> Response:
            user = await anyio.to_thread.run_sync(user_of, request)
            if user is None:
                return RedirectResponse("/login", status_code=303)
            request.state.user = user
            if request.method == "POST" and not same_origin(request):
                return HTMLResponse("Cross-origin request refused", status_code=403)
            return await fn(request)
        return wrapper

    def sso_redirect(mode: str) -> Response:
        try:
            config = dashboard_config()
        except ValueError as e:
            return error_page(t("EVE SSO non configurato"), str(e), 500)
        auth = EVEAuth(config)
        state = f"dash-{secrets.token_urlsafe(32)}"  # "dash-" lets the MCP forward it
        url, verifier = auth.authorization_url(state)
        pending.add(verifier, mode, state)
        return RedirectResponse(url, status_code=303)

    def set_session(resp: Response, character_id: int) -> Response:
        resp.set_cookie(COOKIE, sessions.dump(character_id), max_age=sessions.max_age,
                        httponly=True, secure=settings.secure_cookies, samesite="lax")
        return resp

    # ── auth routes ─────────────────────────────────────────────

    async def health(request: Request) -> Response:
        return JSONResponse({"status": "ok"})

    async def login(request: Request) -> Response:
        tokens = await anyio.to_thread.run_sync(linked_characters)
        setup = not tokens
        error = None
        if request.method == "POST":
            if not same_origin(request):
                return HTMLResponse("Cross-origin request refused", status_code=403)
            if setup:
                form = await request.form()
                key = str(form.get("key", ""))
                if not settings.setup_key:
                    error = t("Nessun personaggio collegato e nessuna chiave di setup: imposta "
                              "EVE_DASHBOARD_SETUP_KEY (o EVE_MCP_LOGIN_KEY) e riavvia.")
                elif not hmac.compare_digest(key.encode(), settings.setup_key.encode()):
                    await anyio.sleep(1)
                    error = t("Chiave di setup errata.")
                else:
                    return sso_redirect("setup")
            else:
                return sso_redirect("login")
        return render(request, "login.html", http_status=401 if error else 200,
                      setup=setup, error=error, callback_url=sso_callback_url(),
                      via_mcp=not settings.own_callback)

    async def callback(request: Request) -> Response:
        params = request.query_params

        def fail(msg: str, status: int = 400) -> HTMLResponse:
            return error_page(t("Login non riuscito"), msg, status)

        if "error" in params:
            return fail(params.get("error_description", params["error"]))
        found = pending.pop(params.get("state"))
        if not found or "code" not in params:
            return fail(t("Link di login sconosciuto o scaduto. Riprova dalla pagina di login."))
        verifier, mode = found
        auth = EVEAuth(dashboard_config())
        try:
            token = await anyio.to_thread.run_sync(
                lambda: auth.complete_login(params["code"], verifier, save=False))
        except Exception as e:  # noqa: BLE001 - shown to the user
            return fail(t("Scambio del codice SSO fallito: {error}", error=e))

        auth.token_store.reload()
        known = token.character_id in auth.token_store.get_all()
        session_user = await anyio.to_thread.run_sync(user_of, request)

        if mode == "add":
            if session_user is None:
                return fail(t("Sessione scaduta: accedi di nuovo prima di aggiungere personaggi."))
            allowed = True
        elif mode == "setup":
            allowed = not auth.token_store.get_all()  # still the very first character
        else:
            allowed = known or session_user is not None
        if not allowed:
            return fail(t("{name} non è collegato a questo account. Accedi con un "
                          "personaggio già collegato e aggiungilo da Personaggi, oppure collegalo "
                          "dal /login del server MCP.", name=token.character_name), status=403)

        auth.token_store.save_token(token)
        syncer.trigger(token.character_id)
        if mode == "add" and session_user:
            return RedirectResponse(f"/personaggi?added={token.character_id}", status_code=303)
        return set_session(RedirectResponse("/", status_code=303), token.character_id)

    async def logout(request: Request) -> Response:
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(COOKIE)
        return resp

    # ── pages ───────────────────────────────────────────────────

    def _date(value: Optional[str]) -> Optional[date]:
        try:
            return date.fromisoformat(value) if value else None
        except ValueError:
            return None

    def _int(value: Optional[str]) -> Optional[int]:
        try:
            return int(value) if value else None
        except ValueError:
            return None

    @page
    async def overview(request: Request) -> Response:
        qp = request.query_params
        ym = queries.valid_month(qp.get("month"))
        tab = qp.get("tab", "Tutto")
        if tab not in TABS:
            tab = "Tutto"
        category = None if tab == "Tutto" else tab
        kind = qp.get("period") if qp.get("period") in ("range", "all") else "month"
        today = datetime.now(timezone.utc).date()
        date_from = _date(qp.get("from")) or date.fromisoformat(queries.month_bounds(ym)[0])
        date_to = _date(qp.get("to")) or min(
            date.fromisoformat(queries.month_bounds(ym)[1]) - timedelta(days=1), today)
        if date_to < date_from:
            date_from, date_to = date_to, date_from

        def build() -> dict:
            if kind == "all":
                period = queries.data_bounds(db)
                label = t("Tutto") + f" ({period[0]} → {today.isoformat()})"
            elif kind == "range":
                period = (date_from.isoformat(), (date_to + timedelta(days=1)).isoformat())
                label = f"{date_from.isoformat()} → {date_to.isoformat()}"
            else:
                period, label = ym, queries.month_label(ym)
            return {
                "ov": queries.overview(db, period, category),
                "months": queries.available_months(db),
                "wealth": queries.wealth_now(db),
                "wealth_series": queries.wealth_series(db, period=period),
                "wealth_from": queries.bounds(period)[0][:10],
                "period_label": label,
            }
        data = await anyio.to_thread.run_sync(build)
        query = urlencode({"period": kind, "month": ym, **(
            {"from": date_from.isoformat(), "to": date_to.isoformat()} if kind == "range" else {})})
        return render(request, "overview.html", ym=ym, tab=tab, tabs=TABS, period=kind,
                      date_from=date_from.isoformat(), date_to=date_to.isoformat(),
                      period_query=query, **data)

    @page
    async def finance(request: Request) -> Response:
        qp = request.query_params
        ym = queries.valid_month(qp.get("month"))
        char = _int(qp.get("char"))
        cat = qp.get("cat") if qp.get("cat") in CATEGORIES + ["Neutro"] else None
        page_no = max(1, _int(qp.get("page")) or 1)
        view = "insight" if qp.get("view") == "insight" else "journal"
        span = qp.get("span") if qp.get("span") in queries.INSIGHT_SPANS else "12"
        by = "corp" if qp.get("by") == "corp" else "person"

        def build() -> dict:
            common = {"months": queries.available_months(db), "chars": queries.characters(db)}
            if view == "insight":
                cp = _int(qp.get("cp"))
                return {**common, "ins": queries.insight(db, ym, span, by, char),
                        "detail": queries.counterparty_detail(db, ym, span, cp, by, char)
                        if cp else None}
            rows, total = queries.journal_page(db, ym, char, cat, page_no)
            return {
                **common,
                "monthly": queries.monthly_series(db, 12, ym, char),
                "cats": queries.category_table(db, ym, char),
                "rows": rows, "total_rows": total,
            }
        data = await anyio.to_thread.run_sync(build)
        return render(request, "finance.html", ym=ym, char=char, cat=cat, page_no=page_no,
                      per_page=100, view=view, span=span, by=by,
                      spans=queries.INSIGHT_SPANS, **data)

    @page
    async def market(request: Request) -> Response:
        qp = request.query_params
        ym = queries.valid_month(qp.get("month"))
        char = _int(qp.get("char"))

        def build() -> dict:
            return {"months": queries.available_months(db), "chars": queries.characters(db),
                    "m": queries.market_summary(db, ym, char),
                    "orders": queries.open_orders(db, char)}
        data = await anyio.to_thread.run_sync(build)
        return render(request, "market.html", ym=ym, char=char, **data)

    @page
    async def contracts(request: Request) -> Response:
        qp = request.query_params
        ym = queries.valid_month(qp.get("month"))
        char = _int(qp.get("char"))

        def build() -> dict:
            return {"months": queries.available_months(db), "chars": queries.characters(db),
                    "cv": queries.contract_view(db, ym, char),
                    "ov": queries.overview(db, ym, "Contratti")}
        data = await anyio.to_thread.run_sync(build)
        return render(request, "contracts.html", ym=ym, char=char, **data)

    @page
    async def assets(request: Request) -> Response:
        qp = request.query_params
        char = _int(qp.get("char"))
        q = (qp.get("q") or "").strip()[:80]

        def build() -> dict:
            return {"chars": queries.characters(db),
                    "a": queries.asset_view(db, char, q or None)}
        data = await anyio.to_thread.run_sync(build)
        return render(request, "assets.html", char=char, q=q, **data)

    @page
    async def characters_page(request: Request) -> Response:
        def build() -> dict:
            tokens = linked_characters()
            return {"chars": queries.characters(db), "wealth": queries.wealth_now(db),
                    "status": queries.sync_status(db),
                    "scopes": {cid: set(t.scopes) for cid, t in tokens.items()},
                    "wanted_scopes": set(load_config().eve_sso.scopes)}
        data = await anyio.to_thread.run_sync(build)
        return render(request, "characters.html", datasets=DATASETS,
                      added=_int(request.query_params.get("added")),
                      running=syncer.running_since, **data)

    @page
    async def add_character(request: Request) -> Response:
        return sso_redirect("add")

    @page
    async def remove_character(request: Request) -> Response:
        cid = _int(request.path_params.get("cid"))
        if cid is None:
            return RedirectResponse("/personaggi", status_code=303)
        if cid == request.state.user["character_id"]:
            return error_page(t("Operazione non consentita"),
                              t("Non puoi scollegare il personaggio con cui hai fatto l'accesso."), 400)
        await anyio.to_thread.run_sync(lambda: EVEAuth(load_config()).logout(cid))
        await anyio.to_thread.run_sync(syncer.run_once)
        return RedirectResponse("/personaggi", status_code=303)

    @page
    async def sync_now(request: Request) -> Response:
        form = await request.form()
        syncer.trigger(_int(str(form.get("char", ""))))
        nxt = str(form.get("next") or "/personaggi")
        if not nxt.startswith("/") or nxt.startswith("//"):
            nxt = "/personaggi"
        return RedirectResponse(nxt, status_code=303)

    # ── settings ────────────────────────────────────────────────

    @page
    async def settings_page(request: Request) -> Response:
        if request.method == "POST":
            f = await _form(request)

            def save() -> None:
                i18n.save(db, f.get("language", i18n.DEFAULT))
                ps = pricing.save(db, f.get("price_source", "esi"),
                                  _int(f.get("janice_market")) or 2,
                                  f.get("janice_kind", ""), key=f.get("janice_key") or None,
                                  clear_key=f.get("clear_key") == "1")
                syncer.refresh_asset_values()  # today's asset value at the new prices
                if ps.use_janice:
                    syncer.trigger_dataset("janice")
            await anyio.to_thread.run_sync(save)
            return _redirect("/impostazioni?saved=1")

        def build() -> dict:
            ps = pricing.load(db)
            row = db.one("SELECT value FROM app_settings WHERE key = 'rift_import'")
            return {"ps": ps, "janice": pricing.status(db),
                    "markets": pricing.JANICE_MARKETS, "kinds": pricing.PRICE_KINDS,
                    "languages": i18n.LANGUAGES,
                    "rift": json.loads(row["value"]) if row else None,
                    "not_linked": [r["name"] for r in db.query(
                        """SELECT COALESCE(n.name, o.name, '#' || o.character_id) AS name
                           FROM own_characters o LEFT JOIN names n ON n.id = o.character_id
                           WHERE o.character_id NOT IN (SELECT character_id FROM characters)
                           ORDER BY name COLLATE NOCASE""")],
                    "key_hint": ("…" + ps.janice_key[-4:]) if len(ps.janice_key) > 8 else ""}
        data = await anyio.to_thread.run_sync(build)
        return render(request, "settings.html", saved=request.query_params.get("saved"),
                      refreshed=request.query_params.get("refreshed"),
                      price_error=request.query_params.get("err"),
                      rift_done=request.query_params.get("rift"),
                      rift_error=request.query_params.get("rift_err"), **data)

    @page
    async def settings_import_rift(request: Request) -> Response:
        """Upload RIFT's local.db (or a zip of its folder) to import past wallet history."""
        import tempfile

        from dashboard import rift_import
        form = await request.form()
        upload = form.get("file")
        if upload is None or not hasattr(upload, "read"):
            return _redirect("/impostazioni?" + urlencode({"rift_err": t("Scegli un file.")}))
        with tempfile.NamedTemporaryFile(suffix=".upload", delete=False) as tmp:
            while chunk := await upload.read(1 << 20):
                tmp.write(chunk)
        path = Path(tmp.name)

        def run() -> Optional[str]:
            try:
                stats = rift_import.import_rift(db, path)
            except rift_import.RiftImportError as e:
                return str(e)
            finally:
                path.unlink(missing_ok=True)
            stats["at"] = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
            with db.connect() as conn:
                conn.execute("INSERT OR REPLACE INTO app_settings(key, value) "
                             "VALUES ('rift_import', ?)", (json.dumps(stats),))
            syncer.trigger()  # names and corporations of the new counterparties
            return None
        err = await anyio.to_thread.run_sync(run)
        if err:
            return _redirect("/impostazioni?" + urlencode({"rift_err": err}) + "#rift")
        return _redirect("/impostazioni?rift=1#rift")

    @page
    async def settings_refresh_prices(request: Request) -> Response:
        def run() -> tuple[int, Optional[str]]:
            try:
                return pricing.refresh(db, max_age=timedelta(0)), None
            except pricing.JaniceError as e:
                return 0, str(e)
        n, err = await anyio.to_thread.run_sync(run)
        if err:
            return _redirect("/impostazioni?" + urlencode({"err": err}))
        await anyio.to_thread.run_sync(lambda: [syncer.refresh_asset_values()])
        return _redirect(f"/impostazioni?refreshed={n}")

    # ── industry ────────────────────────────────────────────────

    from dashboard import industry as ind

    def _sde_or_error():
        try:
            return ind.get_sde(), None
        except Exception as e:  # noqa: BLE001 - SDEError, network errors
            return None, str(e)

    def _facilities() -> dict:
        return {f.name.lower(): f for f in ind.facility_store().list()}

    def _redirect(url: str) -> Response:
        return RedirectResponse(url, status_code=303)

    async def _form(request: Request) -> dict:
        form = await request.form()
        return {k: str(v).strip() for k, v in form.multi_items()}

    @page
    async def industry_home(request: Request) -> Response:
        return _redirect("/industria/progetti")

    @page
    async def projects_page(request: Request) -> Response:
        if request.method == "POST":
            f = await _form(request)
            if not f.get("name"):
                return _redirect("/industria/progetti")
            pid = await anyio.to_thread.run_sync(lambda: ind.create_project(
                db, f["name"], f.get("manufacturing_facility"), f.get("reaction_facility"),
                f.get("build_components") == "1", f.get("build_reactions") == "1",
                f.get("notes", "")))
            return _redirect(f"/industria/progetti/{pid}")

        def build() -> dict:
            return {"projects": ind.list_projects(db), "facilities": list(_facilities().values())}
        data = await anyio.to_thread.run_sync(build)
        return render(request, "industry_projects.html", section="progetti", **data)

    @page
    async def project_page(request: Request) -> Response:
        pid = request.path_params["pid"]
        error = request.query_params.get("err")
        if request.method == "POST":
            f = await _form(request)
            await anyio.to_thread.run_sync(lambda: ind.update_project(
                db, pid, name=f.get("name") or "Progetto",
                manufacturing_facility=f.get("manufacturing_facility") or None,
                reaction_facility=f.get("reaction_facility") or None,
                build_components=int(f.get("build_components") == "1"),
                build_reactions=int(f.get("build_reactions") == "1"),
                notes=f.get("notes", "")))
            return _redirect(f"/industria/progetti/{pid}")

        tab = request.query_params.get("tab", "")

        def build() -> dict:
            data = _project_plan(pid)
            if data and data["plan"] is not None:
                real_costs.remember_plan(db, pid, data["plan"])
                if tab == "costi":
                    data["costs"] = real_costs.view(db, data["sde"], data["project"],
                                                    data["plan"])
            return data
        data = await anyio.to_thread.run_sync(build)
        if not data:
            return _redirect("/industria/progetti")
        return render(request, "industry_project.html", section="progetti", error=error,
                      tax_labels_it=ind.TAX_LABELS, fmt_dur=ind.format_duration,
                      price_sides=ind.PRICE_SIDES, tab=tab,
                      today=datetime.now(timezone.utc).date().isoformat(), **data)

    def _project_plan(pid: int) -> dict:
        """The project and its estimate (Janice prices refreshed when they are the source)."""
        project = ind.get_project(db, pid)
        if project is None:
            return {}
        facilities = _facilities()
        sde, sde_error = _sde_or_error()
        plan = None
        price_error = None
        if sde is not None:
            for it in project["items"]:
                it["name"] = sde.type_name(it["type_id"])
            owned = ind.owned_blueprints(db)
            try:
                plan = ind.build_plan(db, sde, project, facilities, owned)
                if pricing.load(db).use_janice:
                    ids = {r["type_id"] for r in plan["raw"]} | {
                        j.product_type_id for j in plan["jobs"]}
                    fetched, price_error = pricing.try_refresh(db, ids)
                    if fetched:  # prices changed: costs and auto facilities may too
                        plan = ind.build_plan(db, sde, project, facilities, owned)
            except ValueError as e:
                sde_error = str(e)
        return {"project": project, "facilities": list(facilities.values()), "plan": plan,
                "sde_error": sde_error, "sde": sde, "price_error": price_error}

    @page
    async def project_costs(request: Request) -> Response:
        """Costi reali: start/close, link jobs and purchases, manual entries, transport."""
        pid = request.path_params["pid"]
        f = await _form(request)
        action = f.get("action", "")
        back = f"/industria/progetti/{pid}?tab=costi#vista"

        def apply() -> None:
            if action == "start":
                d = _date(f.get("date")) or datetime.now(timezone.utc).date()
                data = _project_plan(pid)
                estimate = data["plan"]["build_cost"] if data and data["plan"] else None
                real_costs.start(db, pid, d.isoformat(), estimate)
            elif action == "start_date" and _date(f.get("date")):
                real_costs.set_start(db, pid, _date(f.get("date")).isoformat())
            elif action == "close":
                real_costs.close(db, pid)
            elif action == "reopen":
                real_costs.reopen(db, pid)
            elif action == "transport":
                try:
                    rate = ind.parse_isk(f.get("isk_m3") or "")
                except ValueError:
                    return
                real_costs.set_transport(db, pid, rate)
            elif action == "link_job" and _int(f.get("ref")):
                real_costs.link_job(db, pid, int(f["ref"]))
            elif action == "link_market" and _int(f.get("ref")) and _int(f.get("char")):
                real_costs.link_market(db, pid, int(f["ref"]), int(f["char"]),
                                       _int(f.get("quantity")))
            elif action == "link_contract" and _int(f.get("ref")):
                types = {int(x) for x in (f.get("types") or "").split(",") if x.isdigit()}
                real_costs.link_contract(db, pid, int(f["ref"]), types)
            elif action == "dismiss" and _int(f.get("ref")) and f.get("source") in real_costs.SOURCES:
                real_costs.dismiss(db, pid, f["source"], int(f["ref"]))
            elif action == "move" and _int(f.get("entry")) and _int(f.get("to")):
                real_costs.move_entry(db, pid, int(f["entry"]), int(f["to"]))
            elif action == "remove" and _int(f.get("entry")):
                real_costs.remove_entry(db, pid, int(f["entry"]))
            elif action == "manual":
                try:
                    amount = ind.parse_isk(f.get("amount") or "")
                except ValueError:
                    amount = None
                if not amount:
                    return
                type_id = qty = None
                if (f.get("item") or "").strip():
                    sde, _ = _sde_or_error()
                    name = f["item"].strip()
                    type_id = int(name) if name.isdigit() else (
                        sde.find_type_id(name) if sde else None)
                    qty = _int((f.get("quantity") or "").replace(".", "")) or (1 if type_id else None)
                kind = f.get("kind") if f.get("kind") in real_costs.KINDS else "acquisition"
                d = _date(f.get("date"))
                real_costs.add_entry(db, pid, kind, "manual", amount, type_id=type_id,
                                     quantity=qty, note=f.get("note") or "",
                                     date=f"{d.isoformat()}T12:00:00Z" if d else None)
        await anyio.to_thread.run_sync(apply)
        return _redirect(back)

    @page
    async def project_price_side(request: Request) -> Response:
        pid = request.path_params["pid"]
        f = await _form(request)
        side = f.get("side") if f.get("side") in ind.PRICE_SIDES else None
        await anyio.to_thread.run_sync(lambda: ind.update_project(db, pid, price_side=side))
        return _redirect(f"/industria/progetti/{pid}#prezzi")

    @page
    async def project_add_item(request: Request) -> Response:
        pid = request.path_params["pid"]
        f = await _form(request)
        name = f.get("item", "")
        try:
            qty = max(1, int(f.get("quantity") or 1))
        except ValueError:
            qty = 1

        def add() -> Optional[str]:
            sde, err = _sde_or_error()
            if sde is None:
                return err
            tid = int(name) if name.isdigit() else sde.find_type_id(name)
            if tid is None:
                similar = ", ".join(t["name"] for t in sde.search_types(name, limit=8))
                return t("'{name}' non trovato.", name=name) + (
                    " " + t("Simili: {names}", names=similar) if similar else "")
            bp = sde.get_blueprint(tid)
            if bp is None or bp["activity"] is None:
                return t("{name} non si costruisce con un blueprint.", name=sde.type_name(tid))
            ind.add_item(db, pid, bp["product_type_id"], qty)
            return None
        err = await anyio.to_thread.run_sync(add)
        suffix = "?" + urlencode({"err": err}) if err else ""
        return _redirect(f"/industria/progetti/{pid}{suffix}")

    @page
    async def products_suggest(request: Request) -> Response:
        q = (request.query_params.get("q") or "")[:80]

        def search() -> list:
            sde, _ = _sde_or_error()
            return ind.search_products(sde, q) if sde else []
        return JSONResponse(await anyio.to_thread.run_sync(search))

    @page
    async def systems_suggest(request: Request) -> Response:
        q = (request.query_params.get("q") or "")[:60]
        rows = await anyio.to_thread.run_sync(lambda: ind.search_systems(db, q))
        return JSONResponse([{"name": r["name"], "id": r["id"]} for r in rows])

    @page
    async def project_node(request: Request) -> Response:
        """Per-component choices: buy/build, ME/TE, BPC cost, facility, price."""
        pid, tid = request.path_params["pid"], request.path_params["tid"]
        f = await _form(request)
        action = f.get("action", "save")

        def num(key: str, lo: float, hi: float) -> Optional[float]:
            raw = (f.get(key) or "").replace(",", ".").replace(" ", "")
            if raw == "":
                return None
            try:
                return min(hi, max(lo, float(raw)))
            except ValueError:
                return None

        def apply() -> None:
            if action == "build":
                ind.set_node(db, pid, tid, build=1)
            elif action == "buy":
                ind.set_node(db, pid, tid, build=0)
            elif action == "subs":
                sde, _ = _sde_or_error()
                if sde is not None:
                    ind.set_node(db, pid, tid, build=1)
                    ind.build_all_subs(db, sde, pid, tid)
            elif action == "reset":
                with db.connect() as conn:
                    conn.execute("DELETE FROM project_nodes WHERE project_id = ? AND type_id = ?",
                                 (pid, tid))
            elif action == "clear_price":
                ind.set_node(db, pid, tid, price=None)
            else:
                fields: dict = {}
                if "price" in f:  # empty = market price again; unreadable = unchanged
                    try:
                        p = ind.parse_isk(f.get("price") or "")
                        fields["price"] = None if p is None else min(p, 1e15)
                    except ValueError:
                        pass
                if "me" in f:
                    me, te = num("me", 0, 10), num("te", 0, 20)
                    batch = num("batch", 0, 1_000_000)
                    fields["batch_runs"] = int(batch) if batch else None
                    if f.get("source") in ("bpo", "bpc", ""):
                        fields["source"] = f.get("source") or None
                    fields.update(me=None if me is None else int(me),
                                  te=None if te is None else int(te),
                                  bpc_isk_run=num("bpc", 0, 1e15),
                                  facility=f.get("facility") or None)
                ind.set_node(db, pid, tid, **fields)
        await anyio.to_thread.run_sync(apply)
        return _redirect(f"/industria/progetti/{pid}#n{tid}")

    @page
    async def project_item_quantity(request: Request) -> Response:
        pid, iid = request.path_params["pid"], request.path_params["iid"]
        f = await _form(request)
        try:
            qty = int(float(f.get("quantity", "").replace(".", "").replace(",", ".") or 0))
        except ValueError:
            qty = 0
        if qty >= 1:
            await anyio.to_thread.run_sync(
                lambda: ind.set_item_quantity(db, pid, iid, min(qty, 10_000_000)))
        return _redirect(f"/industria/progetti/{pid}")

    @page
    async def project_remove_item(request: Request) -> Response:
        pid, iid = request.path_params["pid"], request.path_params["iid"]
        await anyio.to_thread.run_sync(lambda: ind.remove_item(db, pid, iid))
        return _redirect(f"/industria/progetti/{pid}")

    @page
    async def project_delete(request: Request) -> Response:
        pid = request.path_params["pid"]
        await anyio.to_thread.run_sync(lambda: ind.delete_project(db, pid))
        return _redirect("/industria/progetti")

    @page
    async def facilities_page(request: Request) -> Response:
        def build() -> dict:
            sde, sde_error = _sde_or_error()
            return {"facilities": [ind.facility_view(sde, f) for f in _facilities().values()],
                    "sde_error": sde_error}
        data = await anyio.to_thread.run_sync(build)
        return render(request, "industry_facilities.html", section="strutture",
                      saved=request.query_params.get("saved"), **data)

    @page
    async def facilities_search(request: Request) -> Response:
        system = (request.query_params.get("system") or "").strip()[:60]
        result, error = None, None
        if system:
            def search() -> dict:
                config = load_config()
                return ind.find_structures(config, list(linked_characters()), system)
            try:
                result = await anyio.to_thread.run_sync(search)
            except Exception as e:  # noqa: BLE001 - shown to the user
                error = str(e)
        saved = {f.structure_id: f.name for f in _facilities().values() if f.structure_id}
        return render(request, "industry_search.html", section="strutture", system=system,
                      result=result, error=error, saved=saved)

    @page
    async def facility_edit(request: Request) -> Response:
        qp = request.query_params

        def build() -> dict:
            sde, sde_error = _sde_or_error()
            existing = ind.facility_store().get(qp["name"]) if qp.get("name") else None
            if existing:
                form = {
                    "name": existing.name, "original_name": existing.name,
                    "structure_type": existing.structure_type,
                    "solar_system_id": existing.solar_system_id,
                    "solar_system_name": existing.solar_system_name or "",
                    "structure_id": existing.structure_id or "",
                    "notes": existing.notes or "",
                    "supercapital_yard": existing.supercapital_yard,
                    "taxes": {k: existing.tax_rates.get(k, existing.tax_rate if k == "manufacturing" else "")
                              for k in ind.TAX_KINDS},
                    "rigs": [r.name for r in existing.rigs],
                }
            else:
                tid = _int(qp.get("type_id"))
                form = {
                    "name": qp.get("sname", ""), "original_name": "",
                    "structure_type": ind.structure_type_for(tid) or
                                      ("npc_station" if qp.get("npc") else "raitaru"),
                    "solar_system_id": qp.get("system_id", ""),
                    "solar_system_name": qp.get("system_name", ""),
                    "structure_id": qp.get("structure_id", ""), "notes": "",
                    "supercapital_yard": False,
                    "taxes": {k: "" for k in ind.TAX_KINDS}, "rigs": [],
                }
            form["rigs"] = (form["rigs"] + [""] * ind.RIG_SLOTS)[:max(ind.RIG_SLOTS, len(form["rigs"]))]
            return {"form": form, "rig_options": ind.rig_options(sde) if sde else {},
                    "sde_error": sde_error}
        data = await anyio.to_thread.run_sync(build)
        return render(request, "industry_facility_form.html", section="strutture",
                      structure_types=list(ind.STRUCTURE_TYPES), tax_labels=ind.TAX_LABELS,
                      tax_by_structure=ind.TAX_KINDS_BY_STRUCTURE,
                      rig_size=ind.RIG_SIZE_BY_STRUCTURE, error=qp.get("err"), **data)

    @page
    async def facility_save(request: Request) -> Response:
        f = await _form(request)

        def save() -> Optional[str]:
            from eve_esi.facilities import FacilityProfile, RigProfile
            name = f.get("name", "")
            if not name:
                return t("Serve un nome per la struttura.")
            stype = f.get("structure_type", "npc_station")
            if stype not in ind.STRUCTURE_TYPES:
                return t("Tipo di struttura sconosciuto: {type}", type=stype)
            try:
                system_id = int(f.get("solar_system_id") or 0)
            except ValueError:
                return t("Sistema solare non valido.")
            store = ind.facility_store()
            old = store.get(f.get("original_name") or name)
            if old and old.solar_system_id == system_id:
                sysinfo = {"id": system_id, "name": old.solar_system_name,
                           "security_status": old.security_status}
            else:
                try:
                    sysinfo = ind.system_info(load_config(), system_id)
                except Exception as e:  # noqa: BLE001
                    return t("Non riesco a leggere il sistema {system} da ESI: {error}", system=system_id, error=e)
            taxes: dict[str, float] = {}
            for k in ind.TAX_KINDS:
                raw = f.get(f"tax_{k}", "").replace(",", ".")
                if raw:
                    try:
                        taxes[k] = float(raw)
                    except ValueError:
                        return t("Tassa non valida: {value}", value=raw)
            sde, sde_error = _sde_or_error()
            rigs = []
            for i in range(ind.RIG_SLOTS + 3):
                rname = f.get(f"rig_{i}", "")
                if not rname:
                    continue
                tid = sde.find_type_id(rname) if sde else None
                if sde and tid is None:
                    return t("Rig '{name}' non trovato nell'SDE.", name=rname)
                full = sde.type_name(tid) if sde and tid else rname
                rigs.append(RigProfile(name=full, type_id=tid, activity=rig_activity(full)))
            structure_id = _int(f.get("structure_id"))
            profile = FacilityProfile(
                name=name, structure_type=stype, solar_system_id=system_id,
                solar_system_name=sysinfo.get("name"),
                security_status=sysinfo.get("security_status", 0.0),
                tax_rate=taxes.get("manufacturing", old.tax_rate if old else 0.0),
                tax_rates=taxes, rigs=rigs, structure_id=structure_id,
                notes=f.get("notes") or None,
                supercapital_yard=f.get("supercapital_yard") == "1")
            store.save(profile)
            if old and old.name.lower() != name.lower():
                store.delete(old.name)
            return None

        err = await anyio.to_thread.run_sync(save)
        if err:
            back = {k: v for k, v in f.items() if k in ("original_name",)}
            q = urlencode({"name": back.get("original_name") or f.get("name", ""), "err": err}) \
                if back.get("original_name") else urlencode({
                    "sname": f.get("name", ""), "system_id": f.get("solar_system_id", ""),
                    "structure_id": f.get("structure_id", ""), "err": err})
            return _redirect(f"/industria/strutture/modifica?{q}")
        return _redirect("/industria/strutture?" + urlencode({"saved": f.get("name", "")}))

    @page
    async def facility_delete(request: Request) -> Response:
        f = await _form(request)
        await anyio.to_thread.run_sync(lambda: ind.facility_store().delete(f.get("name", "")))
        return _redirect("/industria/strutture")

    def _research_params(qp, facilities: dict):
        from dashboard.research import DEFAULT_MIN_ISK_HOUR, DEFAULT_RUNS, ResearchSettings

        def num(key: str, default: float, lo: float, hi: float) -> float:
            try:
                return min(hi, max(lo, float((qp.get(key) or "").replace(",", "."))))
            except ValueError:
                return default
        settings = ResearchSettings(
            expected_runs=int(num("runs", DEFAULT_RUNS, 1, 1_000_000)),
            batch_runs=int(num("batch", 0, 0, 1_000_000)),
            min_isk_per_hour=num("min", DEFAULT_MIN_ISK_HOUR / 1e6, 0, 1e6) * 1e6)

        def pick(key: str, default):
            if key not in qp:
                return default
            return facilities.get(qp[key].lower()) if qp[key] else None
        rf = pick("rf", ind.default_research_facility(facilities))
        mf = pick("mf", ind.default_manufacturing_facility(facilities))
        params = {"runs": settings.expected_runs, "batch": settings.batch_runs,
                  "min": settings.min_isk_per_hour / 1e6,
                  "rf": rf.name if rf else "", "mf": mf.name if mf else ""}
        return settings, rf, mf, params

    @page
    async def blueprints_page(request: Request) -> Response:
        qp = request.query_params
        char = _int(qp.get("char"))
        q = (qp.get("q") or "").strip().lower()[:80]
        kind = qp.get("kind", "")
        todo = qp.get("todo") == "1"

        def build() -> dict:
            sde, sde_error = _sde_or_error()
            facilities = _facilities()
            settings, rf, mf, params = _research_params(qp, facilities)
            owned = ind.owned_blueprints(db)
            if char:
                owned = {t: [b for b in items if b.character_id == char] for t, items in owned.items()}
                owned = {t: items for t, items in owned.items() if items}
            price_error = None
            if sde is not None and pricing.load(db).use_janice:
                _, price_error = pricing.try_refresh(
                    db, pricing.blueprint_type_ids(sde, owned), timeout=20.0)
            rows = ind.blueprint_catalogue(db, sde, owned, rf, mf, settings)
            totals = {"bpo": sum(len(r["bpos"]) for r in rows),
                      "bpc": sum(len(r["bpcs"]) for r in rows),
                      "todo": sum(1 for r in rows if r["to_research"]),
                      "todo_seconds": sum(r["todo_seconds"] for r in rows if r["to_research"])}
            if q:
                rows = [r for r in rows if q in r["name"].lower()]
            if kind == "bpo":
                rows = [r for r in rows if r["bpos"]]
            elif kind == "bpc":
                rows = [r for r in rows if r["bpcs"] and not r["bpos"]]
            if todo:
                rows = [r for r in rows if r["to_research"]]
            return {"rows": rows[:1000], "total": len(rows), "totals": totals,
                    "chars": queries.characters(db), "sde_error": sde_error,
                    "facilities": list(facilities.values()), "params": params,
                    "price_error": price_error}
        data = await anyio.to_thread.run_sync(build)
        return render(request, "industry_blueprints.html", section="blueprint", char=char,
                      q=q, kind=kind, todo=todo, fmt_dur=ind.format_duration, **data)

    @page
    async def jobs_page(request: Request) -> Response:
        qp = request.query_params
        char = _int(qp.get("char"))
        state = qp.get("state", "")
        if state not in ("", "open", "ready", "delivered", "cancelled"):
            state = ""
        activity = _int(qp.get("activity"))
        q = (qp.get("q") or "").strip().lower()[:80]

        def build() -> dict:
            sde, sde_error = _sde_or_error()
            return {"jobs": ind.industry_jobs(db, sde, char, state, activity, q),
                    "chars": queries.characters(db), "sde_error": sde_error,
                    "activities": sorted({(k if k != 11 else 9): t(v)
                                          for k, v in ind.ACTIVITIES.items()}.items())}
        data = await anyio.to_thread.run_sync(build)
        return render(request, "industry_jobs.html", section="job", char=char, state=state,
                      activity=activity, q=q, **data)

    @page
    async def blueprint_detail(request: Request) -> Response:
        type_id = request.path_params["type_id"]
        qp = request.query_params

        def build() -> dict:
            sde, sde_error = _sde_or_error()
            facilities = _facilities()
            settings, rf, mf, params = _research_params(qp, facilities)
            items = ind.owned_blueprints(db).get(type_id, [])
            bpos = sorted((b for b in items if b.is_original), key=lambda b: (-b.me, -b.te))
            bpcs = sorted((b for b in items if not b.is_original), key=lambda b: (-b.me, -b.te, -b.runs))
            name = sde.type_name(type_id) if sde else f"#{type_id}"
            analysis = None
            price_error = None
            if sde and pricing.load(db).use_janice:
                _, price_error = pricing.try_refresh(db, pricing.blueprint_type_ids(sde, [type_id]))
            if sde:
                me = _int(qp.get("me"))
                current = me if me is not None and 0 <= me <= 10 else (bpos[0].me if bpos else 0)
                analysis = ind.analyse_blueprint(sde, ind.research_context(db), type_id, current,
                                                 rf, mf, settings)
            product = sde.type_name(analysis.product_type_id) if sde and analysis and \
                analysis.product_type_id else None
            return {"type_id": type_id, "bp_name": name, "bpos": bpos, "bpcs": bpcs,
                    "analysis": analysis, "product": product, "sde_error": sde_error,
                    "next_tip": ind.next_level_tip(analysis, settings.expected_runs)
                    if analysis and not analysis.error else "",
                    "facilities": list(facilities.values()), "params": params,
                    "settings": settings, "price_error": price_error}
        data = await anyio.to_thread.run_sync(build)
        return render(request, "industry_blueprint.html", section="blueprint",
                      fmt_dur=ind.format_duration, **data)

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        if settings.sync_enabled:
            syncer.start()
        yield
        syncer.stop()

    routes = [
        Route("/health", health),
        Route("/login", login, methods=["GET", "POST"]),
        Route(settings.callback_path, callback),
        Route("/logout", logout, methods=["POST"]),
        Route("/", overview),
        Route("/finanze", finance),
        Route("/mercato", market),
        Route("/contratti", contracts),
        Route("/asset", assets),
        Route("/personaggi", characters_page),
        Route("/personaggi/aggiungi", add_character, methods=["POST"]),
        Route("/personaggi/{cid:int}/rimuovi", remove_character, methods=["POST"]),
        Route("/sync", sync_now, methods=["POST"]),
        Route("/impostazioni", settings_page, methods=["GET", "POST"]),
        Route("/impostazioni/prezzi/aggiorna", settings_refresh_prices, methods=["POST"]),
        Route("/impostazioni/importa-rift", settings_import_rift, methods=["POST"]),
        Route("/industria", industry_home),
        Route("/industria/progetti", projects_page, methods=["GET", "POST"]),
        Route("/industria/progetti/{pid:int}", project_page, methods=["GET", "POST"]),
        Route("/industria/progetti/{pid:int}/oggetti", project_add_item, methods=["POST"]),
        Route("/industria/progetti/{pid:int}/prezzi", project_price_side, methods=["POST"]),
        Route("/industria/progetti/{pid:int}/oggetti/{iid:int}/quantita", project_item_quantity,
              methods=["POST"]),
        Route("/industria/progetti/{pid:int}/oggetti/{iid:int}/rimuovi", project_remove_item,
              methods=["POST"]),
        Route("/industria/progetti/{pid:int}/elimina", project_delete, methods=["POST"]),
        Route("/industria/progetti/{pid:int}/nodi/{tid:int}", project_node, methods=["POST"]),
        Route("/industria/progetti/{pid:int}/costi", project_costs, methods=["POST"]),
        Route("/industria/prodotti", products_suggest),
        Route("/industria/sistemi", systems_suggest),
        Route("/industria/strutture", facilities_page),
        Route("/industria/strutture/cerca", facilities_search),
        Route("/industria/strutture/modifica", facility_edit),
        Route("/industria/strutture/salva", facility_save, methods=["POST"]),
        Route("/industria/strutture/elimina", facility_delete, methods=["POST"]),
        Route("/industria/blueprint", blueprints_page),
        Route("/industria/job", jobs_page),
        Route("/industria/blueprint/{type_id:int}", blueprint_detail),
        Mount("/static", StaticFiles(directory=HERE / "static"), name="static"),
    ]
    app = Starlette(routes=routes, lifespan=lifespan,
                    middleware=[Middleware(LanguageMiddleware, db=db)])
    app.state.db = db
    app.state.syncer = syncer
    return app


def main() -> None:
    import uvicorn

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    settings = DashboardSettings.from_env()
    if not settings.public_url:
        print("WARNING: EVE_DASHBOARD_PUBLIC_URL is not set; SSO callback will be "
              f"{settings.callback_url}", file=sys.stderr)
    if settings.own_callback:
        print(f"EVE dashboard on {settings.host}:{settings.port}, SSO callback "
              f"{settings.callback_url} (register it on developers.eveonline.com)",
              file=sys.stderr)
    else:
        print(f"EVE dashboard on {settings.host}:{settings.port}, SSO via the MCP callback "
              "(config.yaml callback_url); the MCP forwards logins to "
              f"{settings.callback_url}", file=sys.stderr)
    uvicorn.run(create_app(settings), host=settings.host, port=settings.port,
                proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
