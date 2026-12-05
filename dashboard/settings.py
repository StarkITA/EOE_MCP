"""Dashboard settings from environment variables."""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from eve_esi.remote import normalize_public_url


def _env(name: str, default: Optional[str] = None) -> Optional[str]:
    value = os.environ.get(name)
    return value if value not in (None, "") else default


@dataclass
class DashboardSettings:
    host: str = "127.0.0.1"
    port: int = 8001
    public_url: Optional[str] = None      # e.g. https://eve-dash.example.com
    callback_path: str = "/auth/callback"
    db_path: str = "dashboard.db"
    secret: str = ""
    setup_key: Optional[str] = None       # first login when no character is linked
    sync_interval: int = 60               # seconds between scheduler ticks
    sync_enabled: bool = True
    session_days: int = 30
    # False: reuse the MCP's callback (callback_url in config.yaml); the MCP
    # forwards dashboard logins here. True: EVE redirects straight to
    # <public_url><callback_path>, which must be registered on the EVE app.
    own_callback: bool = False

    @property
    def callback_url(self) -> str:
        base = (self.public_url or f"http://localhost:{self.port}").rstrip("/")
        return f"{base}{self.callback_path}"

    @property
    def secure_cookies(self) -> bool:
        return bool(self.public_url and self.public_url.startswith("https://"))

    @classmethod
    def from_env(cls) -> "DashboardSettings":
        s = cls(
            host=_env("EVE_DASHBOARD_HOST", "127.0.0.1"),
            port=int(_env("EVE_DASHBOARD_PORT", "8001")),
            public_url=normalize_public_url(_env("EVE_DASHBOARD_PUBLIC_URL")),
            callback_path=_env("EVE_DASHBOARD_CALLBACK_PATH", "/auth/callback"),
            db_path=_env("EVE_DASHBOARD_DB", "dashboard.db"),
            setup_key=_env("EVE_DASHBOARD_SETUP_KEY") or _env("EVE_MCP_LOGIN_KEY"),
            sync_interval=int(_env("EVE_DASHBOARD_SYNC_INTERVAL", "60")),
            sync_enabled=_env("EVE_DASHBOARD_SYNC", "1").lower() not in ("0", "false", "no"),
            session_days=int(_env("EVE_DASHBOARD_SESSION_DAYS", "30")),
            own_callback=_env("EVE_DASHBOARD_OWN_CALLBACK", "0").lower() in ("1", "true", "yes"),
        )
        s.secret = _env("EVE_DASHBOARD_SECRET") or _load_or_create_secret(
            Path(s.db_path).with_name("dashboard_secret"))
        return s


def _load_or_create_secret(path: Path) -> str:
    """Session-signing key kept next to the database, created on first start."""
    if path.exists():
        value = path.read_text().strip()
        if value:
            return value
    value = secrets.token_urlsafe(48)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(value)
    return value
