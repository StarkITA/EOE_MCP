"""Helpers for serving the MCP server over HTTP (Streamable HTTP / SSE).

Used when the server runs remotely, e.g. in Docker behind a reverse proxy:
    - ``RemoteSettings``: transport/host/port/path/auth from CLI args and env vars
    - ``BearerTokenMiddleware``: optional static bearer token on every request
    - ``PendingLogins``: SSO logins started from an MCP tool and completed on
      the server's own ``/callback`` route
"""

from __future__ import annotations

import hmac
import json
import os
import secrets
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from eve_esi.auth import EVEAuth

TRANSPORTS = ("stdio", "streamable-http", "sse")
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")


def normalize_public_url(value: Optional[str]) -> Optional[str]:
    """'eve-dash.example.com/' -> 'https://eve-dash.example.com' (None if empty).

    A URL without scheme would otherwise be treated as a relative path in
    redirects (https://mcp-host/eve-dash.example.com/...).
    """
    value = (value or "").strip().rstrip("/")
    if not value:
        return None
    if "://" not in value:
        import sys
        print(f"WARNING: public URL '{value}' has no scheme; using https://{value}",
              file=sys.stderr)
        value = f"https://{value}"
    return value


def expand_allowed_hosts(hosts: list[str]) -> list[str]:
    """Accept each host with or without a port ("eve.example.com" also allows
    "eve.example.com:443"); proxies differ in whether they forward the port."""
    out: list[str] = []
    for h in hosts:
        h = h.strip().lower()
        if "://" in h:
            h = h.split("://", 1)[1]
        h = h.rstrip("/")
        if not h:
            continue
        out.append(h)
        if not h.endswith(":*") and ":" not in h.rsplit("]", 1)[-1]:
            out.append(f"{h}:*")
    return list(dict.fromkeys(out))


def transport_security_for(settings: "RemoteSettings") -> tuple[Any, str]:
    """TransportSecuritySettings for the HTTP server, plus a log description.

    Host validation (DNS-rebinding protection) is on only when
    EVE_MCP_ALLOWED_HOSTS lists host names; "*" or an empty value turns it off,
    which is what you want behind a reverse proxy that already routes by host.
    """
    from mcp.server.transport_security import TransportSecuritySettings

    hosts = [h for h in settings.allowed_hosts if h.strip()]
    if hosts and "*" not in hosts:
        allowed = expand_allowed_hosts(hosts)
        # Origin is only checked when a client sends one (browsers, web apps).
        origins = settings.allowed_origins or (
            [f"https://{h}" for h in allowed if not h.endswith(":*")]
            + ["https://claude.ai", "https://claude.com"])
        return (TransportSecuritySettings(enable_dns_rebinding_protection=True,
                                          allowed_hosts=allowed,
                                          allowed_origins=origins),
                f"Host validation on: {', '.join(allowed)}")
    if settings.host in LOOPBACK_HOSTS and not hosts:
        return None, "Host validation: mcp default (localhost only)"
    return (TransportSecuritySettings(enable_dns_rebinding_protection=False),
            "Host validation off (any Host header accepted)")


def _env_list(name: str) -> list[str]:
    return [v.strip() for v in os.environ.get(name, "").split(",") if v.strip()]


def _arg(argv: list[str], flag: str) -> Optional[str]:
    if flag in argv:
        idx = argv.index(flag)
        if idx + 1 < len(argv):
            return argv[idx + 1]
    return None


@dataclass
class RemoteSettings:
    transport: str = "stdio"
    host: str = "127.0.0.1"
    port: int = 8000
    path: str = "/mcp"
    auth_token: Optional[str] = None
    allow_no_auth: bool = False
    allowed_hosts: list[str] = field(default_factory=list)
    allowed_origins: list[str] = field(default_factory=list)
    callback_path: Optional[str] = None
    login_key: Optional[str] = None

    @classmethod
    def from_env_and_args(cls, argv: list[str]) -> "RemoteSettings":
        """Command-line flags win over environment variables."""
        transport = _arg(argv, "--transport") or os.environ.get("EVE_MCP_TRANSPORT", "stdio")
        if transport == "http":
            transport = "streamable-http"
        if transport not in TRANSPORTS:
            raise ValueError(f"Unknown transport '{transport}'. Valid: {', '.join(TRANSPORTS)}")
        default_path = "/sse" if transport == "sse" else "/mcp"
        return cls(
            transport=transport,
            host=_arg(argv, "--host") or os.environ.get("EVE_MCP_HOST", "127.0.0.1"),
            port=int(_arg(argv, "--port") or os.environ.get("EVE_MCP_PORT", "8000")),
            path=_arg(argv, "--path") or os.environ.get("EVE_MCP_PATH", default_path),
            auth_token=os.environ.get("EVE_MCP_AUTH_TOKEN") or None,
            allow_no_auth=os.environ.get("EVE_MCP_ALLOW_NO_AUTH", "").lower() in ("1", "true", "yes"),
            allowed_hosts=_env_list("EVE_MCP_ALLOWED_HOSTS"),
            allowed_origins=_env_list("EVE_MCP_ALLOWED_ORIGINS"),
            callback_path=os.environ.get("EVE_MCP_CALLBACK_PATH") or None,
            login_key=os.environ.get("EVE_MCP_LOGIN_KEY") or None,
        )

    @property
    def effective_login_key(self) -> Optional[str]:
        """Key for the browser /login page: EVE_MCP_LOGIN_KEY, else the MCP token."""
        return self.login_key or self.auth_token

    def check_auth_config(self) -> None:
        """Refuse to expose an unauthenticated server beyond loopback by mistake."""
        if self.transport == "stdio" or self.auth_token or self.allow_no_auth:
            return
        if self.host not in LOOPBACK_HOSTS:
            raise ValueError(
                f"Refusing to listen on {self.host} without authentication. Set "
                "EVE_MCP_AUTH_TOKEN, or EVE_MCP_ALLOW_NO_AUTH=1 to leave the MCP endpoint "
                "open (e.g. your reverse proxy authenticates requests)."
            )


class BearerTokenMiddleware:
    """ASGI middleware requiring ``Authorization: Bearer <token>``.

    Paths in ``exempt_paths`` (SSO callback, health check) are left open.
    """

    def __init__(self, app: Any, token: str, exempt_paths: set[str]):
        self.app = app
        self._token = token.encode()
        self.exempt_paths = exempt_paths

    async def __call__(self, scope: dict, receive: Callable, send: Callable) -> None:
        if scope["type"] != "http" or scope.get("path") in self.exempt_paths:
            await self.app(scope, receive, send)
            return
        headers = dict(scope.get("headers") or [])
        auth = headers.get(b"authorization", b"")
        scheme, _, value = auth.partition(b" ")
        if scheme.lower() == b"bearer" and hmac.compare_digest(value.strip(), self._token):
            await self.app(scope, receive, send)
            return
        body = json.dumps({"error": "unauthorized"}).encode()
        await send({
            "type": "http.response.start",
            "status": 401,
            "headers": [
                (b"content-type", b"application/json"),
                (b"www-authenticate", b'Bearer realm="eve-mcp"'),
                (b"content-length", str(len(body)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": body})


class PendingLogins:
    """SSO logins started via MCP and completed on the HTTP callback route."""

    def __init__(self, ttl: int = 600):
        self.ttl = ttl
        self._pending: dict[str, tuple[Optional[str], float]] = {}

    def start(self, auth: EVEAuth) -> str:
        self._expire()
        state = secrets.token_urlsafe(32)
        url, verifier = auth.authorization_url(state)
        self._pending[state] = (verifier, time.time())
        return url

    def pop(self, state: Optional[str]) -> tuple[bool, Optional[str]]:
        """Return (found, code_verifier) and forget the state (single use)."""
        self._expire()
        if not state or state not in self._pending:
            return False, None
        verifier, _ = self._pending.pop(state)
        return True, verifier

    def _expire(self) -> None:
        now = time.time()
        for state in [s for s, (_, t) in self._pending.items() if now - t > self.ttl]:
            del self._pending[state]

