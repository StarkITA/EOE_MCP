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
from urllib.parse import urlencode, urlparse

import anyio
from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from eve_esi.auth import EVEAuth
from eve_esi.config import AppConfig

from dashboard import charts, queries
from dashboard.categories import CATEGORIES, color_for, nice_ref_type
from dashboard.db import Database
from dashboard.settings import DashboardSettings
from dashboard.sync import DATASETS, Syncer

log = logging.getLogger("dashboard")
HERE = Path(__file__).parent
COOKIE = "eve_dash_session"
IMAGE_SERVER = "https://images.evetech.net"
TABS = ["Tutto"] + [c for c in CATEGORIES if c != "Trasferimenti"]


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
                       CATEGORIES=CATEGORIES, set=set)

    def render(request: Request, name: str, http_status: int = 200, **ctx) -> HTMLResponse:
        ctx.setdefault("user", getattr(request.state, "user", None))
        ctx.setdefault("path", request.url.path)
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
            return HTMLResponse(env.get_template("error.html").render(
                title="EVE SSO non configurato", message=str(e)), status_code=500)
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
                    error = ("Nessun personaggio collegato e nessuna chiave di setup: imposta "
                             "EVE_DASHBOARD_SETUP_KEY (o EVE_MCP_LOGIN_KEY) e riavvia.")
                elif not hmac.compare_digest(key.encode(), settings.setup_key.encode()):
                    await anyio.sleep(1)
                    error = "Chiave di setup errata."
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
            return HTMLResponse(env.get_template("error.html").render(
                title="Login non riuscito", message=msg), status_code=status)

        if "error" in params:
            return fail(params.get("error_description", params["error"]))
        found = pending.pop(params.get("state"))
        if not found or "code" not in params:
            return fail("Link di login sconosciuto o scaduto. Riprova dalla pagina di login.")
        verifier, mode = found
        auth = EVEAuth(dashboard_config())
        try:
            token = await anyio.to_thread.run_sync(
                lambda: auth.complete_login(params["code"], verifier, save=False))
        except Exception as e:  # noqa: BLE001 - shown to the user
            return fail(f"Scambio del codice SSO fallito: {e}")

        auth.token_store.reload()
        known = token.character_id in auth.token_store.get_all()
        session_user = await anyio.to_thread.run_sync(user_of, request)

        if mode == "add":
            if session_user is None:
                return fail("Sessione scaduta: accedi di nuovo prima di aggiungere personaggi.")
            allowed = True
        elif mode == "setup":
            allowed = not auth.token_store.get_all()  # still the very first character
        else:
            allowed = known or session_user is not None
        if not allowed:
            return fail(f"{token.character_name} non è collegato a questo account. Accedi con un "
                        "personaggio già collegato e aggiungilo da Personaggi, oppure collegalo "
                        "dal /login del server MCP.", status=403)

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

    def _int(value: Optional[str]) -> Optional[int]:
        try:
            return int(value) if value else None
        except ValueError:
            return None

    @page
    async def overview(request: Request) -> Response:
        ym = queries.valid_month(request.query_params.get("month"))
        tab = request.query_params.get("tab", "Tutto")
        if tab not in TABS:
            tab = "Tutto"
        category = None if tab == "Tutto" else tab

        def build() -> dict:
            return {
                "ov": queries.overview(db, ym, category),
                "months": queries.available_months(db),
                "wealth": queries.wealth_now(db),
                "wealth_series": queries.wealth_series(db, 90),
            }
        data = await anyio.to_thread.run_sync(build)
        return render(request, "overview.html", ym=ym, tab=tab, tabs=TABS, **data)

    @page
    async def finance(request: Request) -> Response:
        qp = request.query_params
        ym = queries.valid_month(qp.get("month"))
        char = _int(qp.get("char"))
        cat = qp.get("cat") if qp.get("cat") in CATEGORIES + ["Neutro"] else None
        page_no = max(1, _int(qp.get("page")) or 1)

        def build() -> dict:
            rows, total = queries.journal_page(db, ym, char, cat, page_no)
            return {
                "months": queries.available_months(db),
                "chars": queries.characters(db),
                "monthly": queries.monthly_series(db, 12, ym, char),
                "cats": queries.category_table(db, ym, char),
                "rows": rows, "total_rows": total,
            }
        data = await anyio.to_thread.run_sync(build)
        return render(request, "finance.html", ym=ym, char=char, cat=cat, page_no=page_no,
                      per_page=100, **data)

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
            return HTMLResponse(env.get_template("error.html").render(
                title="Operazione non consentita",
                message="Non puoi scollegare il personaggio con cui hai fatto l'accesso."),
                status_code=400)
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
        Mount("/static", StaticFiles(directory=HERE / "static"), name="static"),
    ]
    app = Starlette(routes=routes, lifespan=lifespan)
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
