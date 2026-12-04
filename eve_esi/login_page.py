"""HTML pages shown in the browser at the end of a remote SSO login.

Self-contained (inline CSS, no JavaScript). Portraits and logos are loaded
from CCP's public image server.
"""

from __future__ import annotations

from dataclasses import dataclass
from html import escape
from typing import Optional

from eve_esi.client import ESIClient

IMAGE_SERVER = "https://images.evetech.net"


@dataclass
class LoginIdentity:
    character_id: int
    character_name: str
    corporation_id: Optional[int] = None
    corporation_name: Optional[str] = None
    alliance_id: Optional[int] = None
    alliance_name: Optional[str] = None


def fetch_identity(client: ESIClient, character_id: int, character_name: str) -> LoginIdentity:
    """Look up corporation and alliance of a character (public ESI, best effort)."""
    from eve_esi.endpoints import characters, universe

    ident = LoginIdentity(character_id, character_name)
    try:
        info = characters.get_character_info(client, character_id)
        ident.corporation_id = info.get("corporation_id")
        ident.alliance_id = info.get("alliance_id")
        ids = [i for i in (ident.corporation_id, ident.alliance_id) if i]
        names = {n["id"]: n["name"] for n in universe.resolve_names(client, ids)} if ids else {}
        ident.corporation_name = names.get(ident.corporation_id)
        ident.alliance_name = names.get(ident.alliance_id)
    except Exception:  # noqa: BLE001 - the login itself succeeded; show what we have
        pass
    return ident


_CSS = """
:root {
  --bg: #07090c; --panel: rgba(16, 20, 26, 0.92); --line: #2a323c;
  --text: #d7dde4; --muted: #8592a0; --accent: #d9a441; --accent-dim: #8a6a2c;
  --ok: #5fb37a; --err: #d0574b;
}
* { box-sizing: border-box; }
html, body { margin: 0; height: 100%; }
body {
  font-family: "Segoe UI", "Helvetica Neue", Arial, sans-serif;
  color: var(--text);
  background:
    radial-gradient(ellipse at 20% 10%, rgba(64, 92, 128, 0.25), transparent 55%),
    radial-gradient(ellipse at 85% 90%, rgba(217, 164, 65, 0.10), transparent 50%),
    radial-gradient(1px 1px at 12% 30%, #fff8, transparent),
    radial-gradient(1px 1px at 72% 18%, #fff6, transparent),
    radial-gradient(1px 1px at 40% 75%, #fff5, transparent),
    radial-gradient(1px 1px at 88% 55%, #fff7, transparent),
    radial-gradient(1px 1px at 25% 88%, #fff4, transparent),
    var(--bg);
  display: flex; align-items: center; justify-content: center; padding: 24px;
}
.panel {
  width: 100%; max-width: 560px; background: var(--panel);
  border: 1px solid var(--line); position: relative;
  box-shadow: 0 0 0 1px #000, 0 24px 60px rgba(0, 0, 0, 0.6);
  clip-path: polygon(0 0, calc(100% - 22px) 0, 100% 22px, 100% 100%, 22px 100%, 0 calc(100% - 22px));
}
.bar {
  display: flex; align-items: center; gap: 10px; padding: 12px 20px;
  border-bottom: 1px solid var(--line);
  background: linear-gradient(90deg, rgba(217, 164, 65, 0.14), transparent 70%);
  text-transform: uppercase; letter-spacing: 0.18em; font-size: 12px; color: var(--muted);
}
.dot { width: 8px; height: 8px; border-radius: 50%; background: var(--ok); box-shadow: 0 0 10px var(--ok); }
.dot.err { background: var(--err); box-shadow: 0 0 10px var(--err); }
.content { padding: 28px 28px 24px; }
h1 {
  margin: 0 0 4px; font-weight: 300; font-size: 28px; letter-spacing: 0.04em;
  text-transform: uppercase;
}
.sub { margin: 0 0 24px; color: var(--muted); font-size: 14px; }
.pilot { display: flex; gap: 22px; align-items: stretch; }
.portrait {
  width: 160px; height: 160px; flex: none; border: 1px solid var(--accent-dim);
  padding: 3px; background: #000; position: relative;
}
.portrait img { width: 100%; height: 100%; display: block; }
.portrait::after {
  content: ""; position: absolute; inset: -6px; pointer-events: none;
  border: 1px solid transparent;
  border-image: linear-gradient(135deg, var(--accent), transparent 40%, transparent 60%, var(--accent)) 1;
}
.details { display: flex; flex-direction: column; gap: 12px; min-width: 0; flex: 1; }
.name { font-size: 22px; color: #fff; overflow-wrap: anywhere; }
.org { display: flex; align-items: center; gap: 12px; padding: 8px 10px; border: 1px solid var(--line);
       background: rgba(255, 255, 255, 0.02); }
.org img { width: 40px; height: 40px; flex: none; }
.org .label { font-size: 10px; text-transform: uppercase; letter-spacing: 0.16em; color: var(--muted); }
.org .value { font-size: 14px; overflow-wrap: anywhere; }
.none { color: var(--muted); font-style: italic; }
.footer {
  margin-top: 24px; padding-top: 16px; border-top: 1px solid var(--line);
  font-size: 13px; color: var(--muted); display: flex; justify-content: space-between; gap: 12px;
}
.accent { color: var(--accent); }
form { display: flex; flex-direction: column; gap: 14px; }
label { font-size: 11px; text-transform: uppercase; letter-spacing: 0.16em; color: var(--muted); }
input[type=password] {
  background: #0b0e12; border: 1px solid var(--line); color: var(--text); padding: 12px 14px;
  font-size: 15px; outline: none;
}
input[type=password]:focus { border-color: var(--accent-dim); box-shadow: 0 0 0 1px var(--accent-dim); }
button {
  align-self: flex-start; cursor: pointer; border: 1px solid var(--accent); color: #0b0e12;
  background: linear-gradient(180deg, #e6b65a, var(--accent)); padding: 11px 26px; font-size: 13px;
  text-transform: uppercase; letter-spacing: 0.16em; font-weight: 600;
  clip-path: polygon(0 0, calc(100% - 10px) 0, 100% 10px, 100% 100%, 10px 100%, 0 calc(100% - 10px));
}
button:hover, a.button:hover { filter: brightness(1.1); }
a.button { display: inline-block; text-decoration: none; cursor: pointer; border: 1px solid var(--accent);
  color: #0b0e12; background: linear-gradient(180deg, #e6b65a, var(--accent)); padding: 11px 26px;
  font-size: 13px; text-transform: uppercase; letter-spacing: 0.16em; font-weight: 600;
  clip-path: polygon(0 0, calc(100% - 10px) 0, 100% 10px, 100% 100%, 10px 100%, 0 calc(100% - 10px)); }
a.button.ghost { background: transparent; color: var(--accent); }
.actions { display: flex; flex-wrap: wrap; gap: 12px; margin-top: 24px; }
.error-box { border-left: 3px solid var(--err); background: rgba(208, 87, 75, 0.08);
             padding: 12px 14px; font-family: Consolas, "Courier New", monospace; font-size: 13px;
             overflow-wrap: anywhere; }
@media (max-width: 480px) {
  .pilot { flex-direction: column; align-items: center; text-align: center; }
  .details { width: 100%; }
}
"""


def _page(title: str, body: str) -> str:
    return (
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
        f"<title>{escape(title)}</title><style>{_CSS}</style></head>"
        f"<body><main class=\"panel\">{body}</main></body></html>"
    )


def _org_row(label: str, kind: str, org_id: Optional[int], name: Optional[str]) -> str:
    if not org_id:
        return (f'<div class="org"><div><div class="label">{label}</div>'
                f'<div class="value none">None</div></div></div>')
    img = f"{IMAGE_SERVER}/{kind}/{int(org_id)}/logo?size=64"
    return (f'<div class="org"><img src="{img}" alt="" width="40" height="40">'
            f'<div><div class="label">{label}</div>'
            f'<div class="value">{escape(name or str(org_id))}</div></div></div>')


def _actions(add_url: Optional[str], dashboard_url: Optional[str]) -> str:
    links = []
    if add_url:
        links.append(f'<a class="button" href="{escape(add_url, quote=True)}">Add another character</a>')
    if dashboard_url:
        links.append(f'<a class="button ghost" href="{escape(dashboard_url, quote=True)}">Open the dashboard</a>')
    return f'<div class="actions">{"".join(links)}</div>' if links else ""


def render_success(ident: LoginIdentity, add_url: Optional[str] = None,
                   dashboard_url: Optional[str] = None) -> str:
    portrait = f"{IMAGE_SERVER}/characters/{int(ident.character_id)}/portrait?size=256"
    body = f"""
<div class="bar"><span class="dot"></span>EVE SSO &middot; Authorization complete</div>
<div class="content">
  <h1>Pilot linked</h1>
  <p class="sub">This character is now available to your assistant.</p>
  <div class="pilot">
    <div class="portrait"><img src="{portrait}" alt="" width="152" height="152"></div>
    <div class="details">
      <div class="name">{escape(ident.character_name)}</div>
      {_org_row("Corporation", "corporations", ident.corporation_id, ident.corporation_name)}
      {_org_row("Alliance", "alliances", ident.alliance_id, ident.alliance_name)}
    </div>
  </div>
  {_actions(add_url, dashboard_url)}
  <div class="footer">
    <span>Character ID <span class="accent">{int(ident.character_id)}</span></span>
    <span>You can close this window.</span>
  </div>
</div>"""
    return _page(f"Linked: {ident.character_name}", body)


def render_error(message: str, hint: str = "Ask your assistant for a new login link and try again.",
                 retry_url: Optional[str] = None) -> str:
    body = f"""
<div class="bar"><span class="dot err"></span>EVE SSO &middot; Authorization failed</div>
<div class="content">
  <h1>Login failed</h1>
  <p class="sub">{escape(hint)}</p>
  <div class="error-box">{escape(message)}</div>
  {_actions(retry_url, None).replace("Add another character", "Try again")}
  <div class="footer"><span>No character was added.</span><span>You can close this window.</span></div>
</div>"""
    return _page("Login failed", body)



def render_login_form(error: Optional[str] = None, remembered: bool = False) -> str:
    """Form asking for the server's access key before starting an SSO login.

    remembered: the key was entered recently in this browser (signed cookie),
    so only the EVE login button is shown.
    """
    err = f'<div class="error-box">{escape(error)}</div>' if error else ""
    if remembered:
        body = f"""
<div class="bar"><span class="dot"></span>EVE SSO &middot; Add a character</div>
<div class="content">
  <h1>Link a pilot</h1>
  <p class="sub">Log in with EVE Online to add or re-authorize a character. Pick a different
  character on the EVE login page to add another one.</p>
  {err}
  <form method="post" action=""><button type="submit">Log in with EVE Online</button></form>
  <div class="footer"><span>Tokens are stored only on this server.</span><span></span></div>
</div>"""
        return _page("Link a pilot", body)
    body = f"""
<div class="bar"><span class="dot{' err' if error else ''}"></span>EVE SSO &middot; Add a character</div>
<div class="content">
  <h1>Link a pilot</h1>
  <p class="sub">Enter this server's access key, then log in with EVE Online to add or
  re-authorize a character.</p>
  {err}
  <form method="post" action="">
    <label for="key">Access key</label>
    <input id="key" name="key" type="password" autocomplete="current-password" required autofocus>
    <button type="submit">Log in with EVE Online</button>
  </form>
  <div class="footer"><span>Tokens are stored only on this server.</span><span></span></div>
</div>"""
    return _page("Link a pilot", body)
