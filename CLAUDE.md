# EVE ESI Tool - Agent Guidelines

## Project Overview
This is a Python package that interfaces with the EVE Online ESI API via OAuth2 SSO. It exposes an MCP server (`mcp_server.py`) so an AI agent can query character data, assets, market prices, skills, fittings, and more. There is also a CLI (`cli.py`) for manual use.

## Key Files
- `mcp_server.py` - MCP server entry point; defines all tools exposed to the agent
- `cli.py` - Command-line interface for login and manual testing
- `config.yaml` - App credentials and ESI scopes (not committed; use `config.example.yaml` as template)
- `accounts.db` - Accounts, linked characters, encrypted OAuth tokens and facility profiles (not committed); replaces `tokens.json`/`facilities.json`, which are imported once and renamed `*.migrated`
- `eve_esi/` - Core library
  - `accounts.py` - `accounts.db` (SQLite, numbered schema steps): accounts with a main, characters (one account each, `owner_hash`), Fernet-encrypted tokens (`EVE_TOKEN_KEY`), facility profiles per account, legacy-file import
  - `auth.py` - OAuth2 SSO flow; `TokenStore` keeps its old interface on top of `accounts.db`
  - `client.py` - ESI HTTP client with auto token refresh
  - `config.py` - Config loading
  - `endpoints/` - ESI endpoint modules: `assets`, `characters`, `fitting_analysis`, `fittings`, `hauling`, `industry`, `market`, `navigation`, `skills`, `structures`, `universe`, `wallet`
  - `login_page.py` - Styled HTML for /login and the SSO callback (dark theme, portrait/corp/alliance)
  - `remote.py` - HTTP transport settings (env/flags), bearer-token middleware, SSO logins completed on the server's `/callback`
  - `sde.py` - Downloads/caches CCP's Static Data Export (blueprints, types, groups, dogma) in `sde_cache/`
  - `facilities.py` - Saved industry facility profiles (structure, system, rigs, tax), per account in `accounts.db`
  - `industry_calc.py` - Pure industry formulas: materials (ME), time (TE/skills), job cost, profit
- `Dockerfile`, `docker-compose.yml`, `.env.example` - Container setup (Streamable HTTP on :8000 by default, for a reverse proxy); persistent files (config, `accounts.db`, SDE cache) live in the `/data` volume, which is the working directory; `docker-entrypoint.sh` fixes `/data` ownership and drops root to PUID:PGID
- `dashboard/` - Web dashboard (`eve-dashboard`, port 8001, own domain): Starlette + Jinja2 pages, EVE SSO login with signed-cookie session, SQLite history (`dashboard.db`), background ESI sync (`sync.py`), aggregations (`queries.py`), industry projects/structures/blueprints/jobs (`industry.py`, reuses `eve_esi.facilities` and `industry_calc`), ME research value (`research.py`), price source setting and Janice client (`pricing.py`, every estimate reads the `est_prices` view), settings page `/impostazioni`, RIFT history import (`rift_import.py`, `own_characters` table), interface language it/en (`i18n.py`: `_()` in templates, `t()`/`N_()` in Python, dictionaries `locales/it.json`/`en.json` kept in step with `python -m dashboard.i18n_tools`), server-side SVG charts; shares `config.yaml`/`accounts.db` with the MCP; SSO reuses the MCP callback by default (`mcp_server.py` forwards `state=dash-*` to the dashboard)
- `tests/` - pytest suite (`python -m pytest`); SDE fixtures in `tests/fixtures/sde/`

## Scripts Folder
- All temporary or ad-hoc scripts must be saved to `scripts/` (e.g. `scripts/check_cargo.py`)
- Always clean up scripts from `scripts/` after use unless the user asks to keep them
- Never create temporary scripts in the workspace root

## Python Environment
- Run scripts with `python scripts/<filename>.py` from the workspace root
- Use whatever Python executable is available in the environment (`python` or `python3`)

## ESI API Patterns
- Use `client.get(path)` for authenticated requests, `client.get(path, authenticated=False)` for public endpoints
- NPC station IDs are in the `60000000-64000000` range; player structures are `> 1_000_000_000_000`
- Jita is in The Forge region (region_id: `10000002`)
- Blueprint `quantity == -1` means original (BPO); `quantity == -2` means copy (BPC)
- Asset `location_flag` values like `HiSlot*`, `MedSlot*`, `LoSlot*`, `Cargo`, `DroneBay` indicate fitted/carried items

## Code Style
- Use f-strings, type hints, and `from __future__ import annotations`
- Keep endpoint functions in `eve_esi/endpoints/` -- don't inline ESI calls into scripts or mcp_server.py
- All MCP tools return JSON strings (`json.dumps(data, indent=2)`)
- Prefer adding reusable functionality to endpoint modules rather than duplicating logic in scripts
