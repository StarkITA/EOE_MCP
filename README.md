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

The MCP server uses **stdio transport** — the AI client launches it as a subprocess and communicates over stdin/stdout.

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

## Running with Docker

You can run the server in a container instead of installing Python on the host. The image holds the code; everything that must persist lives in a host folder mounted at `/data`:

| File in `/data` | Purpose |
|---|---|
| `config.yaml` | Your EVE application credentials (you create it) |
| `tokens.json` | Character tokens, written by `eve-esi login` |
| `facilities.json` | Industry facility profiles |
| `sde_cache/` | Static Data Export download |

### 1. Build the image

```bash
git clone https://github.com/<you>/EOE_MCP.git
cd EOE_MCP
docker build -t eoe-mcp .
```

### 2. Create the data folder and config

```bash
mkdir data
cp config.example.yaml data/config.yaml
# edit data/config.yaml: client_id (and client_secret if your app has one)
```

Keep `callback_url: "http://localhost:8182/callback"`, the same URL registered in your EVE application.

> **Linux:** the container runs as UID 1000. If your user has a different UID, either `chown 1000:1000 data` or add `--user "$(id -u):$(id -g)"` to every `docker run` below. Docker Desktop on Windows/macOS needs nothing.

### 3. Log in each character

Run once per character. The login callback server listens inside the container on port 8182, so publish that port:

```bash
docker run -it --rm -p 8182:8182 -v "$PWD/data:/data" eoe-mcp eve-esi login
```

The container can't open your browser, so copy the URL it prints into the browser on your host, log in, and pick the character. EVE redirects to `localhost:8182`, which reaches the container, and the token is saved in `data/tokens.json`. Repeat for each character, then check them with:

```bash
docker run --rm -v "$PWD/data:/data" eoe-mcp eve-esi chars
```

### 4. Connect your AI client

MCP clients start the server themselves and talk to it over stdin/stdout, so the client runs `docker run -i` instead of `python`. Use the **absolute** path of your data folder.

**Claude Desktop / Cursor** (`claude_desktop_config.json` or `.cursor/mcp.json`):

```json
{
  "mcpServers": {
    "eve-esi": {
      "command": "docker",
      "args": ["run", "-i", "--rm", "-v", "/absolute/path/to/EOE_MCP/data:/data", "eoe-mcp"]
    }
  }
}
```

On Windows use a path like `C:/Users/you/EOE_MCP/data:/data`.

**Claude Code:**

```bash
claude mcp add eve-esi -- docker run -i --rm -v /absolute/path/to/EOE_MCP/data:/data eoe-mcp
```

Use `-i` without `-t`: a TTY would corrupt the MCP stream. Don't publish port 8182 here, only during login.

### Docker Compose

`docker-compose.yml` does the same with `./data` as the data folder:

```bash
docker compose build
docker compose run --rm --service-ports eve-mcp eve-esi login   # once per character
docker compose run --rm -T eve-mcp                              # MCP over stdio (what a client runs)
```

For an MCP client, use `"command": "docker"` with `"args": ["compose", "-f", "/absolute/path/to/EOE_MCP/docker-compose.yml", "run", "--rm", "-T", "eve-mcp"]`.

To serve over SSE instead of stdio, for clients that connect by URL:

```bash
docker compose --profile sse up eve-mcp-sse    # http://localhost:8000/sse
```

### Updating

```bash
git pull
docker build -t eoe-mcp .
```

Your data folder is untouched. The SDE inside it updates itself (see the [Industry Guide](#industry-guide)).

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
| `save_industry_facility` | Save a facility profile: structure type, system, rigs, industry tax |
| `list_industry_facilities` / `delete_industry_facility` | Manage saved facility profiles |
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

Nothing extra to install beyond the normal [Installation](#installation) or [Docker](#running-with-docker) setup. With Docker, `facilities.json` and `sde_cache/` are created in your data folder. To run the tests as well:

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

> *"Save my Raitaru in Amamake as 'Home Raitaru', 1% tax, with the Standup M-Set Basic Small Ship Manufacturing Material Efficiency I and Time Efficiency I rigs"*

This calls `save_industry_facility`, which:

1. resolves the system name through ESI and stores its security status;
2. looks up each rig by its exact name in the SDE, so its bonuses and security multipliers come from game data;
3. saves the profile in `facilities.json` (saving the same name again replaces it).

Parameters:

| Parameter | Meaning |
|---|---|
| `name` | Profile name, case-insensitive when used later |
| `solar_system` | System name or ID |
| `structure_type` | `npc_station`, `raitaru`, `azbel`, `sotiyo`, `astrahus`, `fortizar`, `keepstar`, `athanor`, `tatara` |
| `tax_rate` | Industry tax in percent, as set by the structure owner (NPC stations: `0.25`) |
| `rigs` | Full rig names as shown in game. Names not found in the SDE are kept, with bonuses guessed from the name, and the reply carries a warning |
| `structure_id`, `notes` | For your reference only |

Use `list_industry_facilities` to see them and `delete_industry_facility` to remove one.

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
| `SDE not available and download failed` | The first download needs network access to the SDE server. Check your connection or proxy, then call `sde_update` |
| `Item '...' not found. Similar: [...]` | Names must match exactly (case-insensitive). Use one of the suggested names or the type ID |
| A rig is missing from `rigs_applied` | Check the rig name is exact (look for a warning when saving), or set `categories` / `groups` on it in `facilities.json` |
| `skills_note: Character skills unavailable` | No logged-in character or the token lacks `esi-skills.read_skills.v1`; level 5 was assumed for all skills |
| Cost index is 0 | The system has no recent industry activity in ESI, or no `facility` was given |

### 7. Limitations

- **Rig applicability is guessed from the rig name** (*Basic/Advanced Small/Medium/Large Ship*, *Capital Ship*, *Equipment*, *Ammunition*, *Drone and Fighter*, *Structure*, component rigs). Unusual rigs may not match; override them with `categories` / `groups`.
- **Not modelled yet:** the Tatara/Athanor reaction role bonuses, T2 science skills and encryption skills, industry implants, invention, research and copying jobs.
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
├── docker-compose.yml     # Compose setup with ./data volume
├── tests/                 # pytest suite
├── scripts/               # Temporary/ad-hoc scripts (auto-cleaned)
├── eve_esi/
│   ├── auth.py            # OAuth2 SSO + PKCE flow + token storage
│   ├── client.py          # ESI HTTP client with auto token refresh
│   ├── config.py          # Config loading (YAML)
│   ├── sde.py             # Static Data Export download/cache (industry data)
│   ├── facilities.py      # Saved industry facility profiles (rigs, tax)
│   ├── industry_calc.py   # Materials / time / job cost / profit formulas
│   └── endpoints/
│       ├── assets.py          # Character assets
│       ├── characters.py      # Character info, location, ship
│       ├── fitting_analysis.py # EFT parsing, stats, comparison, skill requirements
│       ├── fittings.py        # Ship fittings CRUD
│       ├── hauling.py         # Asset analysis & pickup-run planner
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
| `esi-contracts.read_character_contracts.v1` | Future: contract tools |
| `esi-universe.read_structures.v1` | Asset locations in player structures |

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


