# EVE ESI Tool 🚀

An EVE Online ESI API interface with a **Model Context Protocol (MCP) server** for AI agent integration. Connect your EVE character to Claude, Augment Code, Cursor, or any MCP-compatible AI assistant — then ask questions like *"What's in my cargo hold?"*, *"Suggest a Hookbill fit for solo FW"*, or *"What are my most valuable assets?"*

---

## Architecture

```mermaid
graph TB
    subgraph AI["AI Clients"]
        A[Claude Desktop]
        B[Augment Code]
        C[Cursor]
        D[Claude Code CLI]
    end

    subgraph MCP["MCP Server · mcp_server.py"]
        E["34 Tools\n──────────────────\nCharacter · Skills · Assets\nWallet · Fittings · Market\nUniverse · Navigation\nHauling · Fitting Analysis\nCross-Character"]
    end

    subgraph LIB["eve_esi library"]
        F["auth.py\nOAuth2 SSO + PKCE"]
        G["client.py\nESI HTTP Client\nauto token refresh"]
        H["endpoints/\nassets · characters · fittings\nfitting_analysis · hauling · market\nnavigation · skills · universe · wallet"]
    end

    subgraph EVE["EVE Online"]
        I["ESI API\nesi.evetech.net"]
        J["SSO\nlogin.eveonline.com"]
    end

    A & B & C & D -->|"stdio / MCP protocol"| E
    E --> G
    G --> H
    F -->|"tokens.json"| G
    G -->|"HTTPS + JWT Bearer"| I
    F -->|"PKCE / Auth Code flow"| J
```

## OAuth2 Authentication Flow

```mermaid
sequenceDiagram
    participant U as You
    participant CLI as cli.py
    participant Browser as Browser
    participant SSO as EVE SSO
    participant ESI as ESI API

    U->>CLI: python cli.py login
    CLI->>Browser: Open auth URL (PKCE challenge)
    Browser->>SSO: EVE login + scope approval
    SSO->>CLI: Redirect → localhost:8182/callback?code=...
    CLI->>SSO: POST /token (exchange code)
    SSO->>CLI: access_token + refresh_token
    CLI->>CLI: Store encrypted in tokens.json
    Note over CLI,ESI: All future requests auto-refresh token
    CLI->>ESI: GET /characters/{id}/
    ESI->>CLI: Character data ✓
```

---

## Prerequisites

- **Python 3.11+**
- **An EVE Online account**
- **A registered EVE developer application** (free — takes 2 minutes at [developers.eveonline.com](https://developers.eveonline.com/))

---

## Installation

```bash
git clone https://github.com/yourname/eve-esi-tool
cd eve-esi-tool
pip install -e .
```

---

## Step 1 — Register an EVE Application

1. Go to [developers.eveonline.com](https://developers.eveonline.com/) → sign in → **Applications → Create Application**
2. Set **Connection Type** → `Authentication & API Access`
3. Set **Callback URL** → `http://localhost:8182/callback`
4. Add whichever ESI scopes you want (see [Scopes Reference](#scopes-reference) below)
5. Copy your **Client ID** and optionally **Client Secret**

> **PKCE vs Secret:** If you omit `client_secret` from `config.yaml`, the tool uses PKCE (safer for desktop apps). If you include it, it uses the standard Authorization Code flow with Basic Auth.

---

## Step 2 — Configure

```bash
cp config.example.yaml config.yaml
```

Edit `config.yaml`:

```yaml
eve_sso:
  client_id: "YOUR_CLIENT_ID_HERE"
  client_secret: "YOUR_SECRET_HERE"   # optional — remove for PKCE-only
  callback_url: "http://localhost:8182/callback"
  scopes:
    - "esi-skills.read_skills.v1"
    - "esi-skills.read_skillqueue.v1"
    - "esi-characters.read_blueprints.v1"
    - "esi-assets.read_assets.v1"
    - "esi-wallet.read_character_wallet.v1"
    - "esi-fittings.read_fittings.v1"
    - "esi-fittings.write_fittings.v1"
    - "esi-markets.read_character_orders.v1"
    - "esi-industry.read_character_jobs.v1"
    - "esi-location.read_location.v1"
    - "esi-location.read_ship_type.v1"
    - "esi-clones.read_clones.v1"
    - "esi-clones.read_implants.v1"
    - "esi-contracts.read_character_contracts.v1"
    - "esi-universe.read_structures.v1"

token_storage:
  path: "tokens.json"
```

---

## Step 3 — Log In

```bash
python cli.py login
```

A browser window opens for EVE SSO. After you approve, your tokens are saved to `tokens.json`. **Run this once per character.** You can authenticate multiple characters — all tools accept an optional `character_id` parameter.

---

## CLI Reference

```bash
python cli.py login    # Authenticate a character via EVE SSO
python cli.py chars    # List all authenticated characters
python cli.py info     # Show character info (corp, alliance, etc.)
python cli.py skills   # Show skill summary (total SP, top skills)
python cli.py wallet   # Show ISK wallet balance
python cli.py queue    # Show skill training queue
```

---

## Step 4 — Connect to Your AI Tool

The MCP server uses **stdio transport** by default: the AI client launches it as a subprocess and communicates over stdin/stdout. To host it on a server and connect over HTTPS, see [Remote Access and Docker](#remote-access-and-docker).

### Augment Code (VS Code)

Open your VS Code user settings (Ctrl+Shift+P → **"Preferences: Open User Settings (JSON)"**) and add:

```json
{
  "augment.advanced": {
    "mcpServers": {
      "eve-esi": {
        "command": "python",
        "args": ["C:/path/to/eve-esi-tool/mcp_server.py"],
        "cwd": "C:/path/to/eve-esi-tool"
      }
    }
  }
}
```

Then reload VS Code (Ctrl+Shift+P → **"Developer: Reload Window"**). The EVE ESI tools will be available in Agent mode automatically.

> **Windows tip:** Use forward slashes `/` or double backslashes `\\` in the path.

---

### Claude Desktop

Edit `%APPDATA%\Claude\claude_desktop_config.json` on Windows, or `~/Library/Application Support/Claude/claude_desktop_config.json` on macOS. Create the file if it doesn't exist:

```json
{
  "mcpServers": {
    "eve-esi": {
      "command": "python",
      "args": ["/path/to/eve-esi-tool/mcp_server.py"],
      "cwd": "/path/to/eve-esi-tool"
    }
  }
}
```

Restart Claude Desktop. You'll see a **🔨 hammer icon** in the chat input bar when MCP tools are loaded. Click it to see all available tools.

> **Enable developer mode:** In Claude Desktop → Settings → Developer → Enable Developer Mode to see the config file path for your OS.

---

### Cursor

Add to `.cursor/mcp.json` in your project root, or `~/.cursor/mcp.json` globally:

```json
{
  "mcpServers": {
    "eve-esi": {
      "command": "python",
      "args": ["/path/to/eve-esi-tool/mcp_server.py"],
      "cwd": "/path/to/eve-esi-tool"
    }
  }
}
```

Enable MCP in **Cursor Settings → Features → MCP → Enable MCP**.

---

### Claude Code (CLI)

```bash
# Add the server
claude mcp add eve-esi python /path/to/eve-esi-tool/mcp_server.py

# Or add with working directory
claude mcp add eve-esi --cwd /path/to/eve-esi-tool python mcp_server.py

# Verify it's registered
claude mcp list
```

---

## Remote Access and Docker

Besides stdio (the AI client starts the server as a local process), the server can speak **MCP Streamable HTTP**, so you can host it on a server, put it behind your own reverse proxy (HTTPS) and connect to it from anywhere. The Docker image runs in this mode by default.

### Transports

| Transport | Start with | Use for |
|---|---|---|
| `stdio` (default outside Docker) | `eve-mcp` | Local clients that launch the server themselves |
| `streamable-http` (default in Docker) | `eve-mcp --transport http` | Remote access, reverse proxies, multiple clients |
| `sse` | `eve-mcp --transport sse` | Older clients that only support the legacy SSE transport |

HTTP settings (flags win over environment variables):

| Variable | Flag | Default | Meaning |
|---|---|---|---|
| `EVE_MCP_TRANSPORT` | `--transport` | `stdio` | `stdio`, `streamable-http` (or `http`), `sse` |
| `EVE_MCP_HOST` | `--host` | `127.0.0.1` | Bind address (`0.0.0.0` in Docker) |
| `EVE_MCP_PORT` | `--port` | `8000` | Listen port |
| `EVE_MCP_PATH` | `--path` | `/mcp` (`/sse` for SSE) | MCP endpoint path |
| `EVE_MCP_AUTH_TOKEN` | | none | Require `Authorization: Bearer <token>` on every request |
| `EVE_MCP_ALLOW_NO_AUTH` | | `0` | Set to `1` to leave the MCP endpoint open (no token) |
| `EVE_MCP_LOGIN_KEY` | | `EVE_MCP_AUTH_TOKEN` | Access key for the browser `/login` page, independent of the MCP endpoint |
| `EVE_MCP_ALLOWED_HOSTS` | | none | Comma-separated public host names; enables Host header validation (each name is accepted with or without a port; `*` or empty = off) |
| `EVE_MCP_ALLOWED_ORIGINS` | | none | Allowed `Origin` values when `EVE_MCP_ALLOWED_HOSTS` is set (browser clients) |
| `EVE_MCP_CALLBACK_PATH` | | path of `callback_url` | Path of the SSO callback route, if the proxy rewrites paths |

Besides the MCP endpoint, the HTTP server serves `GET /health`, the browser login page `/login` (protected by the access key, see below) and the SSO callback. None of them require the bearer header.

### Authentication

The server holds the tokens of all your characters, so never expose it without authentication. You have two options:

- **Bearer token on the server** (recommended, works with every client): set `EVE_MCP_AUTH_TOKEN` to a long random value (`python -c "import secrets; print(secrets.token_urlsafe(32))"`) and configure the same token in your client.
- **Authentication on the proxy** (basic auth, mTLS, SSO forward-auth, IP allow-list...): set `EVE_MCP_ALLOW_NO_AUTH=1`. Leave the proxy's rules open for the callback path, or character login won't complete.

The server refuses to listen on a non-loopback address with neither of the two set.

The browser login page has its own key, `EVE_MCP_LOGIN_KEY` (it falls back to `EVE_MCP_AUTH_TOKEN`). To keep `/login` protected while leaving the MCP endpoint open, for example for a client that can't send a bearer header:

```bash
EVE_MCP_ALLOW_NO_AUTH=1
EVE_MCP_LOGIN_KEY=<long random key>
```

The server logs a warning at startup whenever the MCP endpoint or `/login` is unprotected.

### Docker setup

The image holds the code; everything that must persist lives in a host folder mounted at `/data`:

| File in `/data` | Purpose |
|---|---|
| `config.yaml` | Your EVE application credentials (you create it) |
| `tokens.json` | Character tokens |
| `facilities.json` | Industry facility profiles |
| `sde_cache/` | Static Data Export download |

**1. Get the code and create the config**

```bash
git clone https://github.com/<you>/EOE_MCP.git
cd EOE_MCP
cp .env.example .env                       # set EVE_MCP_AUTH_TOKEN
mkdir data && cp config.example.yaml data/config.yaml
```

In `data/config.yaml` set `client_id` (and `client_secret` if your EVE app has one), and set `callback_url` to your public URL:

```yaml
eve_sso:
  client_id: "..."
  callback_url: "https://eve.example.com/callback"
```

Register **exactly the same** callback URL in your application at [developers.eveonline.com](https://developers.eveonline.com/).

> **File ownership:** the server runs as an unprivileged user, UID/GID `1000:1000` by default. At startup the container fixes the ownership of `/data` for that user, so a `data` folder created by root works too. To make the files belong to your own host user instead, set `PUID` and `PGID` in `.env` (values from `id -u` and `id -g`).

**2. Start it**

```bash
docker compose up -d --build
docker compose logs -f        # "Uvicorn running on http://0.0.0.0:8000"
curl http://<docker-host>:12430/health
```

Compose publishes the MCP on port 12430 and the dashboard on 12431 (`12430:8000`, `12431:8001`; edit `docker-compose.yml` to change them). They listen on all interfaces so a proxy on another host can reach them: if the Docker host is reachable from the internet, allow only your proxy with a firewall. If your proxy runs in a container on the same host, you can attach both to one Docker network instead and proxy to `http://eve-mcp:8000`.

Without Compose:

```bash
docker build -t eoe-mcp .
docker run -d --name eve-mcp --restart unless-stopped \
  -p 127.0.0.1:8000:8000 --env-file .env -v "$PWD/data:/data" eoe-mcp
```

**3. Configure the reverse proxy**

Forward your HTTPS host to `http://<docker-host>:12430`. Two things matter for MCP: don't buffer responses (replies can be streamed as server-sent events) and allow long-lived requests.

Caddy:

```caddy
eve.example.com {
    reverse_proxy <docker-host>:12430 {
        flush_interval -1
    }
}
```

nginx:

```nginx
server {
    listen 443 ssl;
    server_name eve.example.com;
    # ssl_certificate ... ;

    location / {
        proxy_pass http://<docker-host>:12430;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_buffering off;
        proxy_cache off;
        proxy_read_timeout 1h;
    }
}
```

Optionally set `EVE_MCP_ALLOWED_HOSTS=eve.example.com` in `.env` and restart, so requests with any other Host header are rejected. Do it only if your proxy forwards the original Host header (nginx: `proxy_set_header Host $host;`, Caddy and Traefik do it by default); otherwise every request fails with **421 Invalid Host header**. The server logs at startup whether Host validation is on and, for each rejected request, the Host it received (`Invalid Host header: ...`).

**Serving under a sub-path** (e.g. `https://example.com/eve/`): either keep the prefix (`EVE_MCP_PATH=/eve/mcp`, `callback_url: https://example.com/eve/callback`, proxy without rewriting), or let the proxy strip it and set `EVE_MCP_CALLBACK_PATH=/callback` while `callback_url` keeps the public `/eve/callback`.

**4. Add your characters**

The simplest way is the login page: open `https://eve.example.com/login` in a browser, enter the access key (`EVE_MCP_LOGIN_KEY`, or `EVE_MCP_AUTH_TOKEN` if you didn't set one), then log in with EVE Online and pick the character. The confirmation page shows the character's portrait, corporation and alliance. Repeat for each character.

The access key is there because `/login` is reachable from the internet: without it, anyone could link their own characters to your server. If neither key is set, the page starts the login directly, so **protect `/login` on the proxy** while leaving the callback path open.

You can also ask your assistant:

> *"Add a new EVE character"*

The `start_character_login` tool returns an EVE login link valid for 10 minutes. Open it, log in, pick the character: EVE redirects to `https://eve.example.com/callback`, the server stores the token and the page confirms the character name. Repeat for each character, then *"list my characters"* to check.

Alternatively, from a shell on the server (no browser there needed):

```bash
docker compose run --rm eve-mcp eve-esi login --manual
```

It prints the login URL. Open it on any device, log in, then copy the address the browser lands on (the callback page) and paste it back into the terminal.

**5. Connect your clients**

The MCP endpoint is `https://eve.example.com/mcp` with header `Authorization: Bearer <EVE_MCP_AUTH_TOKEN>`.

Claude Code:

```bash
claude mcp add --transport http eve-esi https://eve.example.com/mcp \
  --header "Authorization: Bearer <token>"
```

Clients configured with JSON (Cursor, VS Code and others that support remote servers):

```json
{
  "mcpServers": {
    "eve-esi": {
      "url": "https://eve.example.com/mcp",
      "headers": { "Authorization": "Bearer <token>" }
    }
  }
}
```

Clients that only launch local processes can bridge with [`mcp-remote`](https://www.npmjs.com/package/mcp-remote):

```json
{
  "mcpServers": {
    "eve-esi": {
      "command": "npx",
      "args": ["mcp-remote", "https://eve.example.com/mcp",
               "--header", "Authorization: Bearer ${EVE_MCP_TOKEN}"],
      "env": { "EVE_MCP_TOKEN": "<token>" }
    }
  }
}
```

> **Claude.ai custom connectors** require OAuth rather than a static bearer token. Use them only with an OAuth-capable proxy in front and `EVE_MCP_ALLOW_NO_AUTH=1`.

### Docker with stdio (local only)

To run the container locally as a stdio server instead:

```json
{
  "mcpServers": {
    "eve-esi": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "-v", "/absolute/path/to/data:/data", "eoe-mcp",
               "eve-mcp", "--transport", "stdio"]
    }
  }
}
```

Use `-i` without `-t`, since a TTY corrupts the MCP stream. (`docker exec` runs as root and would leave root-owned files in `data`: use `docker compose run` or `docker exec --user 1000:1000` for one-off commands.) Log characters in first with `docker run -it --rm -p 8182:8182 -v "$PWD/data:/data" eoe-mcp eve-esi login` (keep `callback_url: http://localhost:8182/callback`), or with `--manual`.

### Updating

```bash
git pull
docker compose up -d --build
```

Your data folder is untouched. The SDE inside it updates itself (see the [Industry Guide](#industry-guide)).

---

## Web Dashboard

A separate web app (`dashboard/`, command `eve-dashboard`) shows the combined
finances and assets of all your linked characters, with a per-character
breakdown. It runs next to the MCP server, on its **own domain and port**
(8001 in the container, published on host port 12431), and shares the MCP's `config.yaml` and `tokens.json`: a character
linked in one shows up in the other, and token refreshes are safe across the
two processes (file lock on `tokens.json`).

**Pages** (UI in Italian): Panoramica (income for a month, a date range or
everything ("Tutto"), ISK/hour, ISK/day, best activity, donuts by source and by
character, income per day, or per month for ranges over three months, net worth
over the same period; tabs per activity), Finanze (12-month income vs expenses, per-category
table, paginated wallet journal with filters), Mercato (sales, buys, fees, top
items, open orders, recent transactions), Contratti (ISK per contract: type,
counterparty, items given/asked, linked journal entries), Asset (value by character and by
location, top items, search), Industria (see below), Personaggi (linked
characters, sync status, missing scopes, add/unlink, sync now).

**Industria.** Four tabs:
- *Progetti*: named build projects with a **build tree**. Every component
  can be bought or built ("Costruisci invece" / "✓ Costruisco", or "Costruisci
  tutti i sotto" for a whole branch); built nodes take their own ME/TE,
  blueprint source and facility. With a *BPO* (default, and always for
  reactions) runs are unlimited, but EVE caps a job at 30 days, so longer work
  becomes several jobs in a row on the same original. With a *BPC* you set the
  runs per copy (capped at the blueprint's maximum runs; default the runs of
  your best owned copy) and pay the BPC ISK/run; copies run in parallel.
  Materials are rounded per job, so the bill of materials follows the split, any node a unit price override. Bought items take a
  hand-set unit price right in the tree or in the shopping list (saved when the
  field is left; "1.234,5", "2,5m", "800k" work; empty = market price again).
  The shopping list shows needed, available and missing quantities: available
  counts your characters' assets inside the saved structures only (also inside
  containers and ships, not fitted modules; needs `esi-assets.read_assets.v1`
  and structures saved with their id, i.e. picked from the system search).
  "Solo quello che manca" hides covered rows and "Copia per Multibuy" copies
  the missing items, one "Name quantity" per line, for EVE's market Multibuy.
  Components can be collapsed ("Comprimi tutto" / "Espandi tutto"; the
  browser remembers it). The facility is
  the node's choice, else the project's, else the saved facility that makes
  the job cheapest (materials + install). Quantities are aggregated across the
  tree and costs roll up from the leaves: tiles show build cost, materials to
  buy, install, BPC, sell value and profit; the bill of materials lists what
  to buy. Blueprints are checked against those your characters own: BPO
  owned, BPC only or **BPO missing**; T2/T3 need BPCs or invention.
  **Supercarriers and titans** are only built on a facility marked
  "cantiere supercapital" (the system with the supercapital construction
  upgrade); the plan switches to it and warns when none is marked.
- *Strutture*: the profiles in `facilities.json` (the same file the MCP uses).
  "Cerca nel sistema" lists the structures in a solar system that any linked
  character can see (structure search, industry jobs, corporation structures)
  plus NPC stations; pick one, choose its rigs and set its taxes. Taxes are per
  kind: manufacturing, capital manufacturing, supercapital manufacturing and
  reactions, shown only where the structure type can run them; a blank kind
  falls back to the manufacturing tax. The "cantiere supercapital" flag
  (`supercapital_yard` in `facilities.json`, also settable from the MCP's
  `save_industry_facility`) marks the supercapital construction system;
  `calculate_industry_job` warns when a titan/supercarrier is computed elsewhere.
- *Blueprint*: catalogue of every blueprint of every character, one row per
  type: BPOs (best ME/TE, who has them), related BPCs (count, total runs, best
  ME/TE), the **ME worth researching** and the research time still missing.
  The detail page lists each BPO/BPC with its location and a level-by-level
  ME research table: time, job cost, savings per run and over the expected
  runs, net gain, payback runs and ISK per hour of research. A level is worth
  it when it pays back over the expected runs and earns at least the minimum
  ISK per research hour; the recommendation stops at the first level that
  doesn't. Expected runs, runs per job, minimum ISK/h and the research and
  manufacturing structures are editable. Research time uses the SDE rank,
  Metallurgy 5 and Advanced Industry 5, the engineering complex hull bonus
  and research rigs; job cost = ME research cost index + tax + SCC 4% on
  0.02 x EIV per level step (EVE University formulas).
- *Costi reali* (project sub-tab): what the project really cost, next to the
  estimate. "Avvia il monitoraggio" sets the start date (and keeps today's
  estimate). From then on manufacturing and reaction jobs whose product the
  project builds are linked automatically (when another running project
  builds the same product they are offered instead; a job taken out is never
  re-linked; "Sposta in…" on a ledger row moves it to any other project, which keeps
  it and starts tracking from the entry's date if it was not tracked; the
  start date can be changed later); market buys and finished item exchanges of items the project
  buys are offered under "Da collegare", linkable in part (a unit belongs to
  one project). Manual entries (acquisition or build, optionally item and
  quantity, e.g. stock), optional transport cost in ISK/m³ (SDE volume x
  rate). Tiles: spent (acquisition / build), estimate at start, forecast
  (spent + estimate of what is left), variance; an item-by-item table
  (needed, covered, estimated, actual, variance, remaining) and the ledger.
  Job cost = wallet charge when known, else ESI's. The project closes by
  itself when the jobs of its main items are delivered (can be reopened).
- *Job*: personal industry jobs of every linked character (scope
  `esi-industry.read_character_jobs.v1`), completed ones included. ESI keeps
  finished jobs for about 90 days, so the sync stores them and the history
  grows from the first sync with the scope. Filters by character, state
  (open, ready to deliver, delivered, cancelled), activity and product; the
  Journal column sums the wallet entries linked to the job id, next to the
  ESI install cost. First step of the real project costs.
- The system field of the structure search and the product field of a
  project autocomplete (solar system names synced weekly from ESI; products
  from the SDE).

Needs the scope `esi-characters.read_blueprints.v1` (in the default scopes).
System cost indices are refreshed hourly from ESI. The SDE is downloaded on
first use into `sde_cache/`, like the MCP.

**History.** ESI only returns the last ~30 days of wallet journal and mining
ledger, so a background job stores everything in SQLite (`data/dashboard.db`)
and the history grows from the first run. Each dataset has a minimum interval
(balance 15 min, journal, transactions and contracts 30 min, orders 20 min,
assets, mining and blueprints 1 h, cost indices 1 h, prices 6 h; contract items once per contract) and is never fetched again before ESI's `Expires`
time. Wallet and asset value are snapshotted daily for the wealth chart.

**How income is counted.** Income = positive journal entries plus the mining
ledger valued at the estimate price (see *Prices*); expenses = negative entries. Escrow,
contract deposits and their refunds ("Neutro") and transfers between your own
characters are left out of both. Market income is gross sales (no cost basis).
Ref types are grouped into activities in `dashboard/categories.py`. Active
hours = distinct UTC hours with at least one income entry. Asset value uses
the estimate price; blueprint copies count as zero.

**Skills.** Each character's skills are synced every 6 h
(`esi-skills.read_skills.v1`, already in the default scopes). A project has a
*Skill* tab: for every item it builds, the skills the blueprint or reaction
formula requires (from the SDE) against each character's active level, with
what is missing on hover. Items no linked character can build get a "skill
mancanti" flag in the tree and a warning at the top. Time and cost estimates
still assume level 5.

**No full reloads.** POST forms (buy/build, node settings, prices, project
and settings forms) are sent in the background by `static/app.js`; the page
the server answers with replaces `<main>` in place, keeping the scroll position
and the collapsed tree. Redirects to another page navigate normally; forms
marked `data-sync` (logout, adding a character via EVE SSO) always do a normal
submit, and any network error falls back to one.

**Prices (Impostazioni).** The ⚙ next to the character name opens the
settings page. Estimates (assets, mining, contract items, project costs and
sell value, ME research savings) use either CCP's average price from ESI
(default) or [Janice](https://janice.e-351.com): market (Jita 4-4, Amarr, …),
price kind (buy/sell/split, immediate or top-5 average) and the API key are
set there (`JANICE_API_KEY` in `.env` is a fallback). Janice is called with
`POST /api/rest/v2/pricer?market=<id>` and header `X-ApiKey`; prices are kept
in `janice_prices` for an hour, refreshed hourly in the background for
everything valued and on opening a project or blueprint page; items Janice
doesn't price fall back to ESI. In a project the *Valore componenti* switch
(Impostazioni / Buy / Sell / Split, saved per project, Janice only) re-prices
components, materials and finished products without touching the setting;
prices set by hand on a node are kept. All estimates read the SQLite view
`est_prices`, rebuilt when the setting changes. Job install costs always use
CCP's adjusted price, as the game does.

**Insight (Finanze).** The *Insight* tab ranks the players and corporations
you exchange the most ISK with: top clients (who paid you) and top suppliers
(whom you paid), plus total volume per counterparty, over the selected month,
3 or 12 months or all history, grouped by person or by corporation. Market
trades come from wallet transactions (`client_id`), everything else from the
journal party that isn't one of your characters; NPCs, escrow/deposits and
transfers between your characters are left out. Counterparties' corporations
come from ESI `POST /characters/affiliation/` (table `affiliations`, refreshed
weekly).

**Import from RIFT (Impostazioni).** ESI returns only the last 30 days of
wallet journal. If you use [RIFT](https://riftforeve.online), upload its
`local.db` (or a zip of RIFT's data folder: only `local.db` is read, never its
`settings.json`, which holds logins) in Impostazioni › *Importa storico da RIFT*.
Journal entries, market transactions (those RIFT can tie to a character through
the journal) and counterparties' corporations are added with INSERT OR IGNORE
on the ESI ids, so re-importing is safe. Characters not linked yet are imported
too and listed in `own_characters`: their rows stay hidden until linked, and
ISK moved between any of your characters (or with their corporations) never
counts as a client or supplier in Insight. Click a counterparty in Insight to
see the entries behind its total.

**Language.** Impostazioni also sets the interface language, Italian (default)
or English, for every page and for messages built by the server. Each string
has an entry in a dictionary file per language, `dashboard/locales/it.json`
and `en.json`: the key is the Italian text used in the code (`{{ _("...") }}`
in templates, `t("...")` in Python, `N_("...")` for constants), the value is
what is shown, with `{name}` placeholders. After adding or changing a string run
`python -m dashboard.i18n_tools`: it adds missing keys (English ones as
`TODO: ...`) and removes unused ones; the test suite fails while a key is
missing or still `TODO`.

**Login.** "Accedi con EVE Online" on `/login`. Only characters already in
`tokens.json` can log in; once logged in, "Aggiungi personaggio" links more.
A character not yet linked is refused and its token is not stored. If no
character is linked at all, the first login needs `EVE_DASHBOARD_SETUP_KEY`
(defaults to `EVE_MCP_LOGIN_KEY`). Sessions are signed cookies (30 days).

### Setup

1. Add the scope `esi-industry.read_character_mining.v1` to your application
   on [developers.eveonline.com](https://developers.eveonline.com/) and to
   `data/config.yaml` (it's in `config.example.yaml`). Characters log in again
   once to grant it; until then the mining tab stays empty and Personaggi
   shows the missing scope.
2. In `.env`: `EVE_DASHBOARD_PUBLIC_URL=https://<dashboard-domain>`.
3. `docker compose up -d --build` starts both services; point the dashboard
   domain on your proxy at `http://<docker-host>:12431/`.

**SSO callback.** No new callback URL is needed: the dashboard sends EVE the
MCP's `callback_url` from `config.yaml`, with a state starting `dash-`. The MCP
forwards such callbacks (code and state, nothing else) to
`<EVE_DASHBOARD_PUBLIC_URL>/auth/callback`, where the dashboard checks the
state, exchanges the code with its own PKCE verifier and sets its session.
Logging in to the dashboard therefore needs the MCP container running. To avoid
that, set `EVE_DASHBOARD_OWN_CALLBACK=1` and register
`https://<dashboard-domain>/auth/callback` as a second callback on the EVE app.

| Variable | Default | Meaning |
|---|---|---|
| `EVE_DASHBOARD_PUBLIC_URL` | — | Public URL (read by both services) |
| `EVE_DASHBOARD_OWN_CALLBACK` | `0` | `1`: EVE redirects straight to `<url>/auth/callback` |
| `EVE_DASHBOARD_CALLBACK_PATH` | `/auth/callback` | Change if your proxy rewrites paths |
| `EVE_DASHBOARD_SETUP_KEY` | `EVE_MCP_LOGIN_KEY` | First login when no character is linked |
| `EVE_DASHBOARD_SECRET` | generated in `data/dashboard_secret` | Session signing key |
| `EVE_DASHBOARD_DB` | `dashboard.db` | SQLite file (relative to `/data`) |
| `EVE_DASHBOARD_SYNC_INTERVAL` | `60` | Seconds between sync checks |
| `EVE_DASHBOARD_SYNC` | `1` | `0` disables the background sync |
| `EVE_DASHBOARD_HOST` / `_PORT` | `0.0.0.0` / `8001` in Docker | Listen address inside the container |

Unlinking a character on Personaggi removes its token from `tokens.json`, so
it disappears from the MCP too; its history stays in the database.

---

## Available MCP Tools

```mermaid
mindmap
  root((EVE ESI\nMCP Tools))
    Character
      list_authenticated_characters
      set_active_character
      get_character_info
      get_character_location
      get_character_ship
      get_character_status
    Skills
      get_skills_summary
      get_skill_queue
      get_character_attributes
      get_active_implants
    Assets
      get_assets_list
      search_assets
      get_assets_summary
    Wallet
      get_wallet_balance
      get_wallet_journal
    Fittings
      get_ship_fittings
      save_ship_fitting
    Market
      get_market_orders
      check_item_price
      get_blueprints_list
      get_industry_jobs_list
    Universe
      lookup_item_type
      search_item_type
      lookup_solar_system
      resolve_eve_names
    Navigation
      plan_route
    Hauling
      find_valuables_to_haul
    Fitting Analysis
      get_ship_fit_stats
      compare_ship_fits
      get_fit_required_skills
      check_fit_readiness
    Cross-Character
      get_all_characters_status
      compare_skills_across_characters
      compare_wallets
```

### Character & Status

| Tool | Description |
|---|---|
| `list_authenticated_characters` | List all characters with location, ship, wallet, and active status |
| `set_active_character` | Set which character tools default to when `character_id` is omitted |
| `get_character_info` | Name, corp, alliance, birthday, security status |
| `get_character_location` | Current solar system |
| `get_character_ship` | Ship currently flying |
| `get_character_status` | One-call snapshot: location + ship + wallet balance |

### Skills

| Tool | Description |
|---|---|
| `get_skills_summary` | Total SP, unallocated SP, all trained skills |
| `get_skill_queue` | Skills in queue with finish times |
| `get_character_attributes` | Int/Mem/Per/Wil/Cha + remap availability |
| `get_active_implants` | Implants currently plugged in |

### Assets & Wallet

| Tool | Description |
|---|---|
| `get_assets_list` | All owned items with location/quantity |
| `search_assets` | Search assets by item type name |
| `get_assets_summary` | Assets grouped by station with ISK values |
| `get_wallet_balance` | ISK balance |
| `get_wallet_journal` | Recent wallet transactions |

### Fittings & Market

| Tool | Description |
|---|---|
| `get_ship_fittings` | All saved fittings in-game |
| `save_ship_fitting` | Save a new fitting to the game ✍️ |
| `get_market_orders` | Character's active sell/buy orders |
| `check_item_price` | Best buy/sell prices in any region (default: Jita) |
| `get_blueprints_list` | All blueprints with ME/TE/runs info |
| `get_industry_jobs_list` | Active/completed manufacturing & research jobs |

### Industry Calculations

| Tool | Description |
|---|---|
| `sde_status` / `sde_update` | Local copy of CCP's Static Data Export (auto-downloaded, checked daily) |
| `find_blueprint` | Base materials, products and time of a blueprint |
| `list_structures` | Player structures (Raitaru, Azbel, Sotiyo, Athanor, Tatara, citadels...) and NPC stations in a system, with type, owner and services |
| `save_industry_facility` | Save a facility profile: structure type, system, rigs, industry tax (or fill system and type from a `structure_id`) |
| `list_industry_facilities` / `delete_industry_facility` | Manage saved facility profiles (shows effective hull and rig bonuses) |
| `inspect_rig` | How a rig or structure is read from the SDE: raw dogma, effective bonuses per security, activity and products |
| `get_system_cost_index` | Industry cost indices of a solar system |
| `calculate_industry_job` | Materials, time, job cost and optional profit of a manufacturing or reaction job |

See the [Industry Guide](#industry-guide) for setup, facility profiles, examples and formulas.

### Universe & Navigation

| Tool | Description |
|---|---|
| `lookup_item_type` | Full type info + dogma attributes for any item ID |
| `search_item_type` | Find item IDs by name |
| `lookup_solar_system` | System info (security, planets, stargates) |
| `resolve_eve_names` | Convert any EVE IDs → names |
| `plan_route` | Multi-system route planner with nearest-neighbour optimization |

### Hauling

| Tool | Description |
|---|---|
| `find_valuables_to_haul` | Scan assets for small/valuable items, plan pickup route with pricing |

### Fitting Analysis

| Tool | Description |
|---|---|
| `get_ship_fit_stats` | Parse an EFT fit → full stats (defense, fitting, nav, cap, mining, cargo) |
| `compare_ship_fits` | Side-by-side comparison of two EFT fits with deltas |
| `get_fit_required_skills` | Extract all skills required to fly a given EFT fit |
| `check_fit_readiness` | Check which characters can fly a fit and what skills they're missing |

### Cross-Character

| Tool | Description |
|---|---|
| `get_all_characters_status` | Location, ship, and wallet for ALL authenticated characters |
| `compare_skills_across_characters` | Compare specific skills (or total SP) across all characters |
| `compare_wallets` | All wallet balances + total ISK across accounts |

> ✍️ `save_ship_fitting` is the only tool that **writes** to your account. All others are read-only.

---

## Example Conversations

Once connected, you can ask natural language questions:

```
"What ship is my character flying and where are they?"
"Show me my top 10 most valuable assets"
"What skills am I training and when does the queue finish?"
"Check the Jita price for a Raven Navy Issue"
"Do I have any active industry jobs?"
"What are my saved fittings for a Rifter?"
"Suggest a solo PvP fit for my Caldari Navy Hookbill based on my skills"
"How much would I make if I sold all my blueprints in Jita?"
"Compare my Covetor fit to a Hulk fit — which is better for moon mining?"
"What skills do I need to fly this Hulk fit?" (paste EFT)
"Which of my characters can fly this fit and what are they missing?"
"Give me a status update on all my characters"
"Compare Mining Barge and Astrogeology skills across all my alts"
"Find all my valuable items scattered around and plan a pickup route back to Jita"
```

---

## Multi-Character Support

You can authenticate multiple EVE characters. Run `python cli.py login` once per character — all tokens are stored in `tokens.json`.

```bash
# Log in additional characters (run once per character)
python cli.py login

# List all authenticated characters
python cli.py chars
```

### Active Character

Use `set_active_character` to choose which character tools default to when `character_id` is omitted. If no active character is set, the first authenticated character is used.

All individual tools also accept an optional `character_id` parameter for ad-hoc queries on a specific alt.

### Cross-Character Tools

These tools operate on **all** authenticated characters at once — no need to query them one by one:

- **`get_all_characters_status`** — Location, ship, and wallet for everyone in one call
- **`compare_skills_across_characters`** — Compare specific skills or total SP side-by-side
- **`compare_wallets`** — All wallet balances + fleet total ISK
- **`check_fit_readiness`** — Check which characters can fly a given fit and what they're missing

---

## Industry Guide

The industry tools calculate what a manufacturing or reaction job needs and costs in a specific facility: materials after ME and rig bonuses, job duration after TE, structure and skills, the job installation cost, and optionally the profit at market prices.

They combine three data sources:

| Source | What it provides | Where it lives |
|---|---|---|
| CCP Static Data Export (SDE) | Blueprint materials, products and times; item names, groups and categories; rig and structure bonuses (dogma) | `sde_cache/` (downloaded automatically) |
| Public ESI | System cost indices, adjusted prices, regional market orders, system security | Fetched live (cost indices and adjusted prices cached for 1 hour) |
| Your facility profiles | Structure type, system, rigs and industry tax, which ESI does not expose | `facilities.json` |
| Authenticated ESI (optional) | Industry, Advanced Industry and Reactions skill levels of a character | Your existing login (`esi-skills.read_skills.v1`) |

None of the industry tools need a logged-in character: without one, skills are assumed at level 5.

### 1. Setup

Nothing extra to install beyond the normal [Installation](#installation) or [Docker](#remote-access-and-docker) setup. With Docker, `facilities.json` and `sde_cache/` are created in your data folder. To run the tests as well:

```bash
pip install -e ".[dev]"
python -m pytest
```

Optional environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `EVE_SDE_DIR` | `sde_cache` | Where the SDE tables are stored |
| `EVE_SDE_BASE_URL` | `https://sde.evetech.net` | SDE server (change only for a mirror) |
| `EVE_FACILITIES_PATH` | `facilities.json` | Where facility profiles are stored |

Relative paths are resolved from the directory the MCP server is started in (`/data` in Docker). If your AI client starts the server from another directory, set absolute paths.

### 2. The SDE: first run and updates

The first industry tool you call downloads the SDE tables it needs (`blueprints`, `types`, `groups`, `categories`, `typeDogma`) as JSON Lines. This takes a little while once; after that the data is loaded from disk.

- **Automatic updates:** once every 24 hours, the next industry call checks whether CCP has published a new release and re-downloads only if it has.
- **Offline:** if the check fails (no network, CCP down), the cached copy is used. Only a missing cache is an error.
- **Manual control:** ask *"What SDE version do you have?"* (`sde_status`) or *"Update the SDE"* (`sde_update`, with `force=true` to re-download anyway).

`sde_status` returns something like:

```json
{
  "cache_dir": "/home/me/EOE_MCP/sde_cache",
  "downloaded": true,
  "release": "20261116T124006Z",
  "downloaded_at": 1764864000.0,
  "checked_at": 1764864000.0
}
```

### 3. Facility profiles

A profile describes one place where you install jobs. Save it once, then refer to it by name.

#### Finding structures

> *"Which structures are there in 5LJ-MD?"*

`list_structures` lists the player structures and NPC stations in a system. ESI has no "structures in a system" endpoint and only shows a structure to characters with docking access, so it collects candidates from what your character can see:

| Source | Needs |
|---|---|
| Structure search by name (structure names start with the system name) | Scope `esi-search.search_structures.v1` |
| Facilities of the character's industry jobs, including completed ones | `esi-industry.read_character_jobs.v1` |
| Locations of the character's assets | `esi-assets.read_assets.v1` |
| The corporation's own structures, with their services | `esi-corporations.read_structures.v1` and the Station Manager role |

Each result has `structure_id`, `name`, `type_name`, `structure_type` (the key used by facility profiles, or `null` for types without industry bonuses), `owner_name`, `found_via`, `accessible_by`, `services` (corporation structures only) and `facility_profile` if you already saved one. Pass `all_characters=true` to combine what all your characters can see (checked in parallel), and `include_assets=true` to also scan asset locations (slow with large asset lists, off by default). Structure details are cached for 24 hours, and the tool answers within about 40 seconds: if ESI is slow it returns what it found so far with a warning, and asking again is faster thanks to the cache.

> The two structure scopes were added in this version. Add them to `scopes` in your `config.yaml` and to your application on developers.eveonline.com, then log your characters in again.

Then save the one you use, in one step:

> *"Save the Raitaru '5LJ-MD - Factory' as 'Home', 1% tax, with these rigs: ..."*

With `structure_id`, the system, its security and the structure type are filled in from ESI. Rigs and tax are still yours to give, because ESI doesn't expose them.

#### Saving by hand

> *"Save my Raitaru in Amamake as 'Home Raitaru', 1% tax, with the Standup M-Set Basic Small Ship Manufacturing Material Efficiency I and Time Efficiency I rigs"*

This calls `save_industry_facility`, which:

1. resolves the system name through ESI and stores its security status;
2. looks up each rig by its exact name in the SDE, so its bonuses and security multipliers come from game data;
3. saves the profile in `facilities.json` (saving the same name again replaces it).

Parameters:

| Parameter | Meaning |
|---|---|
| `name` | Profile name, case-insensitive when used later |
| `solar_system` | System name or ID (optional with `structure_id`) |
| `structure_type` | `npc_station`, `raitaru`, `azbel`, `sotiyo`, `astrahus`, `fortizar`, `keepstar`, `athanor`, `tatara` (optional with `structure_id`) |
| `tax_rate` | Industry tax in percent, as set by the structure owner (NPC stations: `0.25`) |
| `rigs` | Full rig names as shown in game. Names not found in the SDE are kept, with bonuses guessed from the name, and the reply carries a warning |
| `structure_id` | Player structure ID (from `list_structures`) or NPC station ID: fills system and type |
| `notes` | Free text (defaults to the structure name) |

Use `list_industry_facilities` to see them and `delete_industry_facility` to remove one. Both the save reply and the list show `rigs_effective`: each rig's ME/TE/cost bonus in the facility's security class, its activity, which products it applies to and where the numbers came from (`sde_dogma`, `rig_name` or `manual`). The stored rig fields stay `null` on purpose: bonuses are read from the SDE at calculation time, so they follow game changes.

Rigs are recognised by family and activity:

| Rig family | Activity | Applies to |
|---|---|---|
| M-Set `... Material/Time Efficiency` | manufacturing | its product family (e.g. *Basic Medium Ship*, *Equipment*) |
| L-Set `... Manufacturing Efficiency` | manufacturing | its product family, ME and TE |
| XL-Set `Ship Manufacturing Efficiency` | manufacturing | all ships |
| XL-Set `Structure and Component Manufacturing Efficiency` | manufacturing | structures and construction components |
| XL-Set `Equipment and Consumable Manufacturing Efficiency` | manufacturing | modules, ammunition, drones, fighters |
| `Reactor Efficiency` | reaction | all reactions (security multiplier ×1.1 in null-sec) |
| `Laboratory Optimization`, invention/research/copy rigs | research | not used by manufacturing/reaction calculations |
| `Reprocessing Monitor` and other resource rigs | reprocessing | ignored |

#### Editing `facilities.json` by hand

The file is plain JSON keyed by lower-case profile name. Each rig accepts these fields:

```json
{
  "name": "Standup M-Set Basic Small Ship Manufacturing Material Efficiency I",
  "type_id": 43920,
  "me_bonus": null,
  "te_bonus": null,
  "cost_bonus": null,
  "categories": [],
  "groups": [],
  "activity": "manufacturing"
}
```

- `me_bonus` / `te_bonus` / `cost_bonus`: percentages **before** the security multiplier (e.g. `2.0` for a T1 material rig). Leave `null` to read them from the SDE.
- `categories` / `groups`: SDE category or group names the rig applies to (e.g. `["Drone", "Fighter"]` or `["Frigate"]`). When both are empty, applicability is derived from the rig name (see [Limitations](#7-limitations)). Setting either one overrides the name-based guess.
- `activity`: `manufacturing` or `reaction`. Rig names containing "Reactor" are saved as `reaction`.

### 4. Tools and examples

#### `find_blueprint`

> *"What does a Rifter blueprint need?"*

Accepts the product name, the blueprint name or a type ID, and returns base (ME 0) materials, products and time for every activity in the SDE.

#### `get_system_cost_index`

> *"What's the manufacturing cost index in Amamake?"*

Sample output (illustrative values):

```json
{
  "solar_system": {"id": "...", "name": "Amamake", "security_status": "..."},
  "cost_indices": {"manufacturing": 0.05, "reaction": 0.02, "invention": 0.04}
}
```

A system with no recent industry has no entry in ESI and returns empty indices (treated as 0 in calculations).

#### `calculate_industry_job`

> *"How much does it cost to build 10 Rifters with an ME 10 / TE 20 blueprint in Home Raitaru? Use Jita sell prices."*

| Parameter | Default | Meaning |
|---|---|---|
| `item` | | Product or blueprint name, or type ID |
| `runs` | `1` | Number of runs |
| `me`, `te` | `0` | Blueprint ME (0–10) and TE (0–20). Ignored for reactions |
| `facility` | none | Saved profile. Without it: no bonuses, 0.25% tax and cost index 0, so save even NPC stations as a profile (`structure_type=npc_station`) to get their real cost index |
| `character_id` | active character | Whose skills to read |
| `use_character_skills` | `true` | `false` assumes all relevant skills at 5 |
| `alpha_clone` | `false` | Add the 0.25% alpha clone tax |
| `include_job_cost` | `true` | Fetch cost index and adjusted prices |
| `price_source` | `none` | `sell` (lowest sell) or `buy` (highest buy) regional prices for materials and product |
| `region_id` | `10000002` | Region for `price_source` (The Forge) |

Sample output (illustrative prices, trimmed):

```json
{
  "activity": "manufacturing",
  "product": {"type_id": 587, "name": "Rifter", "quantity": 10},
  "runs": 10, "me": 10, "te": 20,
  "facility": "Home Raitaru",
  "security_class": "lowsec",
  "modifiers": {
    "material_multiplier": 0.857142,
    "time_multiplier": 0.286688,
    "hull": {"me": 0.99, "te": 0.85, "cost": 0.97},
    "rigs_applied": [
      {"name": "Standup M-Set Basic Small Ship Manufacturing Material Efficiency I",
       "me_bonus_pct": 3.8, "te_bonus_pct": 0.0, "security_multiplier": 1.9},
      {"name": "Standup M-Set Basic Small Ship Manufacturing Time Efficiency I",
       "me_bonus_pct": 0.0, "te_bonus_pct": 38.0, "security_multiplier": 1.9}
    ],
    "skills": {"industry": 5, "advanced_industry": 5, "reactions": 5}
  },
  "materials": [
    {"type_id": 34, "name": "Tritanium", "base_per_run": 32000, "quantity": 274286,
     "unit_price": 5.0, "total_price": 1371430.0}
  ],
  "time_seconds": 17201,
  "time": "04:46:41",
  "job_cost": {
    "estimated_item_value": 1880500.0,
    "system_cost_index": 0.05,
    "structure_cost_multiplier": 0.97,
    "gross_cost": 91204.25,
    "facility_tax": 18805.0,
    "scc_surcharge": 75220.0,
    "alpha_clone_tax": 0.0,
    "total": 185229.25
  },
  "economics": {
    "material_cost": 1886320.0,
    "total_cost": 2071549.25,
    "cost_per_unit": 207154.92,
    "revenue": 4000000.0,
    "profit": 1928450.75,
    "margin_pct": 48.21
  },
  "sde_release": "20261116T124006Z"
}
```

Always check `rigs_applied`: it lists exactly which rigs affected the job, so a missing or unexpected rig is easy to spot.

More prompts that work well:

```
"Compare building 100 Hammerhead I in Home Raitaru vs my 'Jita 4-4' NPC station profile"
"What's my profit margin on 5 runs of Wolf at ME 2 / TE 4, buying materials at Jita buy prices?"
"Use the skills of my alt 'Industrialist Two' for this calculation"
```

### 5. Formulas

**Materials** (rounded per job, at least one unit per run):

```
quantity = max(runs, ceil(round(base × runs × M, 2)))
M        = (1 − ME/100) × hull_ME × Π(1 − rig_ME% × sec_mult / 100)
```

**Time:**

```
manufacturing: base × runs × (1 − TE/100) × hull_TE × Π(1 − rig_TE% × sec_mult / 100)
               × (1 − 0.04 × Industry) × (1 − 0.03 × Advanced Industry)
reaction:      base × runs × Π(1 − rig_TE% × sec_mult / 100) × (1 − 0.04 × Reactions)
```

**Job installation cost:**

```
EIV      = Σ base quantity (ME 0, no bonuses) × CCP adjusted price × runs
job cost = EIV × (cost index × hull_cost × rig_cost)
         + EIV × facility tax
         + EIV × 4%      (SCC surcharge)
         + EIV × 0.25%   (alpha clones only)
```

**Profit** (only with `price_source`): `revenue − (material cost + job cost)`, with materials priced at the quantities after bonuses.

**Bonus values** (read from the SDE dogma when available, otherwise these defaults):

| Item | Material | Time | Job cost |
|---|---|---|---|
| Raitaru | −1% | −15% | −3% |
| Azbel | −1% | −20% | −4% |
| Sotiyo | −1% | −30% | −5% |
| Citadels, Athanor, Tatara, NPC station | — | — | — |
| T1 / T2 engineering rig (ME) | −2.0% / −2.4% | | |
| T1 / T2 engineering rig (TE) | | −20% / −24% | |

| Security | Rig multiplier |
|---|---|
| High-sec (≥ 0.5) | ×1.0 |
| Low-sec | ×1.9 |
| Null-sec and wormholes | ×2.1 |

### 6. Troubleshooting

| Problem | What to do |
|---|---|
| Client gets **421** (e.g. claude.ai: "requested authentication (status 421)") | If the body is `Invalid Host header`, the server's Host validation rejected the Host your proxy forwards: check `docker compose logs eve-mcp` for `Invalid Host header: ...`, then fix `EVE_MCP_ALLOWED_HOSTS` or remove it. Any other 421 body comes from the reverse proxy (*Misdirected Request*, typically HTTP/2 connection reuse across domains sharing a certificate) |
| `Cannot write the SDE cache` / `Permission denied` | The data folder isn't writable by the server's user. In Docker, restart the container (it fixes `/data` ownership at startup) or run `sudo chown -R 1000:1000 data` on the host |
| `SDE not available and download failed` | The first download needs network access to the SDE server. Check your connection or proxy, then call `sde_update` |
| `Item '...' not found. Similar: [...]` | Names must match exactly (case-insensitive). Use one of the suggested names or the type ID |
| A rig is missing from `rigs_applied` | Check the rig name is exact (look for a warning when saving), or set `categories` / `groups` on it in `facilities.json` |
| `skills_note: Character skills unavailable` | No logged-in character or the token lacks `esi-skills.read_skills.v1`; level 5 was assumed for all skills |
| Cost index is 0 | The system has no recent industry activity in ESI, or no `facility` was given |

### 7. Limitations

- **Rig applicability is guessed from the rig name** (*Basic/Advanced Small/Medium/Large Ship*, *Capital Ship*, *Equipment*, *Ammunition*, *Drone and Fighter*, *Structure*, component rigs). Unusual rigs may not match; override them with `categories` / `groups`.
- **Reaction hull bonuses** are read from the structure's SDE dogma when present; otherwise the Tatara's 25% reaction time bonus is assumed. Check with `inspect_rig("Tatara")`.
- **Not modelled yet:** T2 science skills and encryption skills, industry implants, invention, research and copying jobs.
- **Market prices** come from the whole region (e.g. all of The Forge, not only Jita 4-4), one ESI request per item, so jobs with many materials take longer with `price_source`.
- **The SDE is loaded into memory** when the first industry tool runs. Only industry-relevant dogma attributes are kept.

---

## Project Structure

```
eve-esi-tool/
├── mcp_server.py          # MCP server — 34 tools for AI agents
├── cli.py                 # Command-line interface
├── config.example.yaml    # Config template
├── config.yaml            # Your config (not committed)
├── tokens.json            # OAuth tokens (not committed)
├── Dockerfile             # Container image (data in /data)
├── docker-compose.yml     # Compose setup (MCP on port 12430, dashboard on 12431, ./data volume)
├── .env.example           # Settings for remote/HTTP mode
├── dashboard/             # Web dashboard: SSO login, SQLite history, sync, pages
├── tests/                 # pytest suite
├── scripts/               # Temporary/ad-hoc scripts (auto-cleaned)
├── eve_esi/
│   ├── auth.py            # OAuth2 SSO + PKCE flow + token storage
│   ├── client.py          # ESI HTTP client with auto token refresh
│   ├── config.py          # Config loading (YAML)
│   ├── remote.py          # HTTP transport settings, bearer auth, remote SSO login
│   ├── sde.py             # Static Data Export download/cache (industry data)
│   ├── facilities.py      # Saved industry facility profiles (rigs, tax)
│   ├── industry_calc.py   # Materials / time / job cost / profit formulas
│   └── endpoints/
│       ├── assets.py          # Character assets
│       ├── characters.py      # Character info, location, ship
│       ├── fitting_analysis.py # EFT parsing, stats, comparison, skill requirements
│       ├── fittings.py        # Ship fittings CRUD
│       ├── hauling.py         # Asset analysis & pickup-run planner
│       ├── history.py         # Dashboard sync fetches (with ESI Expires)
│       ├── industry.py        # System cost indices, adjusted prices
│       ├── market.py          # Orders, prices, blueprints, industry
│       ├── navigation.py      # Route planning & multi-stop optimization
│       ├── skills.py          # Skills, queue, attributes, implants
│       ├── universe.py        # Type info, system info, name resolution
│       └── wallet.py          # Wallet balance and journal
└── CLAUDE.md              # Agent instructions (Claude Code / Cursor)
```

---

## Scopes Reference

| Scope | Enables |
|---|---|
| `esi-skills.read_skills.v1` | `get_skills_summary`, `compare_skills_across_characters`, `check_fit_readiness`, `calculate_industry_job` (skills) |
| `esi-skills.read_skillqueue.v1` | `get_skill_queue`, `get_character_attributes` |
| `esi-clones.read_implants.v1` | `get_active_implants` |
| `esi-assets.read_assets.v1` | `get_assets_list`, `search_assets`, `get_assets_summary`, `find_valuables_to_haul` |
| `esi-wallet.read_character_wallet.v1` | `get_wallet_balance`, `get_wallet_journal`, `compare_wallets` |
| `esi-fittings.read_fittings.v1` | `get_ship_fittings` |
| `esi-fittings.write_fittings.v1` | `save_ship_fitting` |
| `esi-markets.read_character_orders.v1` | `get_market_orders` |
| `esi-characters.read_blueprints.v1` | `get_blueprints_list` |
| `esi-industry.read_character_jobs.v1` | `get_industry_jobs_list` |
| `esi-location.read_location.v1` | `get_character_location`, `get_character_status`, `get_all_characters_status` |
| `esi-location.read_ship_type.v1` | `get_character_ship`, `get_character_status`, `get_all_characters_status` |
| `esi-contracts.read_character_contracts.v1` | Web dashboard: Contratti page (contracts and their items) |
| `esi-universe.read_structures.v1` | Asset locations in player structures, `list_structures` |
| `esi-search.search_structures.v1` | `list_structures` (find structures you can dock at) |
| `esi-corporations.read_structures.v1` | `list_structures` (corporation structures and services; Station Manager role) |
| `esi-industry.read_character_mining.v1` | Web dashboard: mining income (personal mining ledger) |

> **Note:** Fitting analysis tools (`get_ship_fit_stats`, `compare_ship_fits`, `get_fit_required_skills`) universe/navigation tools (`plan_route`, `lookup_item_type`, etc.) and industry calculation tools use **public ESI endpoints** and don't require any scopes.

---

## Security Notes

- `tokens.json` and `config.yaml` are excluded from git via `.gitignore`
- Tokens are stored locally — never sent to any third party
- The MCP server only runs when your AI client is active
- All ESI calls go directly to `esi.evetech.net` over HTTPS
- The only write operation is `save_ship_fitting` — no ISK or items can be moved

---

## Troubleshooting

**`No authenticated characters` error**
```bash
python cli.py login   # run this first
```

**`400 Bad Request` during login**
- Make sure your `callback_url` in `config.yaml` exactly matches what you set in the EVE developer portal

**MCP tools not showing in Augment/Claude**
- Check that the `command` path points to the correct Python executable
- Make sure you've run `pip install -e .` in the project directory
- Reload VS Code / restart Claude Desktop after editing the config

**Scope errors on specific tools**
- Re-run `python cli.py login` after adding new scopes to `config.yaml`
- Make sure the new scopes are also added to your EVE developer application

---

*Built with [FastMCP](https://github.com/jlowin/fastmcp) · ESI data from [EVE Online ESI](https://esi.evetech.net/)*


