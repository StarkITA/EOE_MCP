"""MCP Server exposing EVE Online ESI tools for AI agent integration.

Run with:
    python mcp_server.py                   # stdio transport (default, for Claude Desktop / Augment)
    python mcp_server.py --transport sse    # SSE transport for web clients
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from eve_esi.config import AppConfig
from eve_esi.client import ESIClient, ESIError
from eve_esi.endpoints import characters, skills, assets, wallet, fittings, market, universe
from eve_esi.endpoints import navigation, hauling, fitting_analysis, industry, structures
from eve_esi.endpoints import skills as skills_mod
from eve_esi import industry_calc
from eve_esi.facilities import (
    STRUCTURE_TYPES, TAX_KINDS, FacilityProfile, FacilityStore, RigProfile, rig_activity,
)
from eve_esi.sde import SDE, SDEError, SDEManager
from eve_esi.remote import PendingLogins

# Initialize MCP server
mcp = FastMCP(
    "EVE Online ESI",
    instructions=(
        "You are an EVE Online assistant with access to the ESI API. "
        "You can look up character information, skills, assets, wallet balances, "
        "market data, ship fittings, and more. Use these tools to help players "
        "optimize their gameplay, suggest ship fits, analyze market opportunities, "
        "and manage their EVE Online activities."
    ),
)

# Set by main() when serving over HTTP; enables the browser login tool.
_http_mode = False
_pending_logins = PendingLogins()

# Global client instance - lazily initialized
_config: AppConfig | None = None
_clients: dict[int, ESIClient] = {}
_active_character_id: int | None = None


def _get_config() -> AppConfig:
    global _config
    if _config is None:
        _config = AppConfig.load()
    return _config


def _get_client(character_id: int | None = None) -> ESIClient:
    global _active_character_id
    config = _get_config()
    if character_id is None:
        if _active_character_id is not None:
            character_id = _active_character_id
        else:
            # Use first available character
            from eve_esi.auth import TokenStore
            store = TokenStore(config.token_storage.path)
            chars = store.get_all()
            if not chars:
                raise RuntimeError("No authenticated characters. Run `python cli.py login` first.")
            character_id = next(iter(chars))

    if character_id not in _clients:
        _clients[character_id] = ESIClient(config, character_id)
    return _clients[character_id]


def _get_all_clients() -> list[ESIClient]:
    """Get ESIClient instances for all authenticated characters."""
    config = _get_config()
    from eve_esi.auth import TokenStore
    store = TokenStore(config.token_storage.path)
    chars = store.get_all()
    clients = []
    for cid in chars:
        if cid not in _clients:
            _clients[cid] = ESIClient(config, cid)
        clients.append(_clients[cid])
    return clients


# ──────────────────────────────────────────────
# Character Tools
# ──────────────────────────────────────────────

@mcp.tool()
def list_authenticated_characters() -> str:
    """List all authenticated EVE characters with their status.

    Shows character ID, name, corporation, current location, ship, wallet,
    token status, and whether they are the active character."""
    config = _get_config()
    from eve_esi.auth import TokenStore
    store = TokenStore(config.token_storage.path)
    chars = store.get_all()
    if not chars:
        return "No authenticated characters. Run `python cli.py login` to add one."
    result = []
    default_id = _active_character_id if _active_character_id in chars else next(iter(chars))
    for cid, token in chars.items():
        entry: dict[str, Any] = {
            "character_id": cid,
            "character_name": token.character_name,
            "is_active": cid == default_id,
            "token_valid": not token.is_expired,
        }
        # Try to enrich with live data (best-effort)
        try:
            client = _get_client(cid)
            loc = characters.get_character_location(client)
            if "solar_system_id" in loc:
                sys_info = universe.get_system_info(client, loc["solar_system_id"])
                entry["location"] = sys_info.get("name", str(loc["solar_system_id"]))
            ship = characters.get_character_ship(client)
            if "ship_type_id" in ship:
                type_info = universe.get_type_info(client, ship["ship_type_id"])
                entry["ship"] = type_info.get("name", "Unknown")
                entry["ship_name"] = ship.get("ship_name", "")
            entry["wallet_isk"] = wallet.get_wallet_balance(client)
        except Exception:
            entry["location"] = "unavailable"
        result.append(entry)
    return json.dumps(result, indent=2)


@mcp.tool()
def start_character_login() -> str:
    """Start an EVE SSO login to add (or re-authorize) a character.

    Only when the server runs over HTTP (remote mode). Returns a link to open in
    a browser; after logging in, EVE redirects to this server's callback and the
    character is saved. Then use list_authenticated_characters to confirm.
    """
    if not _http_mode:
        return json.dumps({"error": "Browser login from the assistant needs the HTTP transport. "
                                    "Run `eve-esi login` on the server instead."})
    from eve_esi.auth import EVEAuth
    try:
        config = _get_config()
    except ValueError as e:
        return json.dumps({"error": f"EVE SSO is not configured: {e}"})
    url = _pending_logins.start(EVEAuth(config))
    out = {"login_url": url, "expires_in_minutes": _pending_logins.ttl // 60,
           "callback_url": config.eve_sso.callback_url}
    if "localhost" in config.eve_sso.callback_url or "127.0.0.1" in config.eve_sso.callback_url:
        out["warning"] = ("callback_url points to localhost: set it to this server's public "
                          "URL (e.g. https://eve.example.com/callback) in config.yaml and in "
                          "your EVE developer application.")
    return json.dumps(out, indent=2)


@mcp.tool()
def set_active_character(character_id: int) -> str:
    """Set the active character that tools will use by default.

    All tools that accept an optional character_id will use this character
    when no character_id is explicitly provided.

    Args:
        character_id: The character ID to set as active.
    """
    global _active_character_id
    config = _get_config()
    from eve_esi.auth import TokenStore
    store = TokenStore(config.token_storage.path)
    chars = store.get_all()
    if character_id not in chars:
        return json.dumps({"error": f"Character {character_id} is not authenticated."})
    _active_character_id = character_id
    name = chars[character_id].character_name
    return json.dumps({
        "active_character_id": character_id,
        "active_character_name": name,
        "message": f"{name} is now the active character.",
    }, indent=2)


@mcp.tool()
def get_character_info(character_id: int | None = None) -> str:
    """Get public information about an EVE character including name, corp, birthday, etc.
    If character_id is not provided, uses the default authenticated character."""
    client = _get_client(character_id)
    cid = character_id or client.character_id
    info = characters.get_character_info(client, cid)
    return json.dumps(info, indent=2)


@mcp.tool()
def get_character_location(character_id: int | None = None) -> str:
    """Get the current in-game location of a character (system, station/structure)."""
    client = _get_client(character_id)
    location = characters.get_character_location(client)
    # Resolve system name
    if "solar_system_id" in location:
        try:
            sys_info = universe.get_system_info(client, location["solar_system_id"])
            location["solar_system_name"] = sys_info.get("name", "Unknown")
        except Exception:
            pass
    return json.dumps(location, indent=2)


@mcp.tool()
def get_character_ship(character_id: int | None = None) -> str:
    """Get the ship the character is currently flying."""
    client = _get_client(character_id)
    ship = characters.get_character_ship(client)
    # Resolve ship type name
    if "ship_type_id" in ship:
        try:
            type_info = universe.get_type_info(client, ship["ship_type_id"])
            ship["ship_type_name"] = type_info.get("name", "Unknown")
        except Exception:
            pass
    return json.dumps(ship, indent=2)


# ──────────────────────────────────────────────
# Skills Tools
# ──────────────────────────────────────────────

@mcp.tool()
def get_skills_summary(character_id: int | None = None) -> str:
    """Get a summary of the character's skills including total SP and skill list.
    Returns total_sp, unallocated_sp, and all trained skills with levels."""
    client = _get_client(character_id)
    data = skills.get_skills(client)
    return json.dumps(data, indent=2)


@mcp.tool()
def get_skill_queue(character_id: int | None = None) -> str:
    """Get the character's current skill training queue.
    Shows what skills are training and when they'll finish."""
    client = _get_client(character_id)
    queue = skills.get_skill_queue(client)
    # Resolve skill names
    skill_ids = list({s["skill_id"] for s in queue})
    if skill_ids:
        try:
            names = universe.resolve_names(client, skill_ids)
            name_map = {n["id"]: n["name"] for n in names}
            for entry in queue:
                entry["skill_name"] = name_map.get(entry["skill_id"], "Unknown")
        except Exception:
            pass
    return json.dumps(queue, indent=2)


@mcp.tool()
def get_character_attributes(character_id: int | None = None) -> str:
    """Get the character's attributes (intelligence, memory, perception, willpower, charisma)
    and any active neural remaps."""
    client = _get_client(character_id)
    attrs = skills.get_attributes(client)
    return json.dumps(attrs, indent=2)


@mcp.tool()
def get_active_implants(character_id: int | None = None) -> str:
    """Get the character's currently active implants."""
    client = _get_client(character_id)
    implant_ids = skills.get_implants(client)
    result = []
    for imp_id in implant_ids:
        try:
            info = universe.get_type_info(client, imp_id)
            result.append({"type_id": imp_id, "name": info.get("name", "Unknown")})
        except Exception:
            result.append({"type_id": imp_id, "name": "Unknown"})
    return json.dumps(result, indent=2)


# ──────────────────────────────────────────────
# Assets Tools
# ──────────────────────────────────────────────

@mcp.tool()
def get_assets_list(character_id: int | None = None) -> str:
    """Get all assets owned by the character. Returns item IDs, type IDs,
    locations, quantities. Can be a large list for veteran characters."""
    client = _get_client(character_id)
    items = assets.get_assets(client)
    # Resolve type names for the first 100 unique types
    type_ids = list({i["type_id"] for i in items})[:100]
    if type_ids:
        try:
            names = universe.resolve_names(client, type_ids)
            name_map = {n["id"]: n["name"] for n in names}
            for item in items:
                if item["type_id"] in name_map:
                    item["type_name"] = name_map[item["type_id"]]
        except Exception:
            pass
    return json.dumps(items, indent=2)


@mcp.tool()
def search_assets(
    type_name: str,
    character_id: int | None = None,
) -> str:
    """Search character assets by item type name. More targeted than get_assets_list."""
    client = _get_client(character_id)
    # First resolve the name to type IDs
    id_results = universe.resolve_ids(client, [type_name])
    target_type_ids = set()
    for category in id_results.values():
        if isinstance(category, list):
            for item in category:
                if isinstance(item, dict) and "id" in item:
                    target_type_ids.add(item["id"])

    if not target_type_ids:
        return json.dumps({"error": f"No types found matching '{type_name}'"})

    all_assets = assets.get_assets(client)
    matching = [a for a in all_assets if a["type_id"] in target_type_ids]

    # Resolve names
    type_ids = list({i["type_id"] for i in matching})
    if type_ids:
        try:
            names = universe.resolve_names(client, type_ids)
            name_map = {n["id"]: n["name"] for n in names}
            for item in matching:
                item["type_name"] = name_map.get(item["type_id"], "Unknown")
        except Exception:
            pass

    return json.dumps(matching, indent=2)


# ──────────────────────────────────────────────
# Wallet Tools
# ──────────────────────────────────────────────

@mcp.tool()
def get_wallet_balance(character_id: int | None = None) -> str:
    """Get the character's current ISK wallet balance."""
    client = _get_client(character_id)
    balance = wallet.get_wallet_balance(client)
    return json.dumps({"balance_isk": balance}, indent=2)


@mcp.tool()
def get_wallet_journal(character_id: int | None = None) -> str:
    """Get the character's wallet journal (recent financial transactions)."""
    client = _get_client(character_id)
    journal = wallet.get_wallet_journal(client)
    return json.dumps(journal, indent=2)


# ──────────────────────────────────────────────
# Fittings Tools
# ──────────────────────────────────────────────

@mcp.tool()
def get_ship_fittings(character_id: int | None = None) -> str:
    """Get all saved ship fittings for the character."""
    client = _get_client(character_id)
    fits = fittings.get_fittings(client)
    # Resolve ship type names
    ship_type_ids = list({f["ship_type_id"] for f in fits})
    if ship_type_ids:
        try:
            names = universe.resolve_names(client, ship_type_ids)
            name_map = {n["id"]: n["name"] for n in names}
            for fit in fits:
                fit["ship_type_name"] = name_map.get(fit["ship_type_id"], "Unknown")
        except Exception:
            pass
    return json.dumps(fits, indent=2)


@mcp.tool()
def save_ship_fitting(
    name: str,
    description: str,
    ship_type_id: int,
    items: list[dict[str, Any]],
    character_id: int | None = None,
) -> str:
    """Save a new ship fitting to the character's fitting list.

    Args:
        name: Fitting name
        description: Fitting description
        ship_type_id: Type ID of the ship hull
        items: List of modules, each with {type_id, flag, quantity}.
            flag examples: HiSlot0-7, MedSlot0-7, LoSlot0-7, RigSlot0-2,
                          SubSystemSlot0-3, DroneBay, FighterBay, Cargo
    """
    client = _get_client(character_id)
    result = fittings.create_fitting(client, name, description, ship_type_id, items)
    return json.dumps(result, indent=2)


# ──────────────────────────────────────────────
# Market Tools
# ──────────────────────────────────────────────

@mcp.tool()
def get_market_orders(character_id: int | None = None) -> str:
    """Get the character's active market orders."""
    client = _get_client(character_id)
    orders = market.get_character_orders(client)
    return json.dumps(orders, indent=2)


@mcp.tool()
def check_item_price(
    type_id: int,
    region_id: int = 10000002,
) -> str:
    """Check market prices for an item in a region.
    Default region is The Forge (Jita). Returns buy and sell orders.

    Common region IDs:
        10000002 = The Forge (Jita)
        10000043 = Domain (Amarr)
        10000032 = Sinq Laison (Dodixie)
        10000042 = Metropolis (Hek)
        10000030 = Heimatar (Rens)
    """
    client = _get_public_client()
    orders = market.get_market_orders_region(client, region_id, type_id)

    buy_orders = [o for o in orders if o.get("is_buy_order")]
    sell_orders = [o for o in orders if not o.get("is_buy_order")]

    buy_orders.sort(key=lambda o: o["price"], reverse=True)
    sell_orders.sort(key=lambda o: o["price"])

    result = {
        "type_id": type_id,
        "region_id": region_id,
        "best_buy_price": buy_orders[0]["price"] if buy_orders else None,
        "best_sell_price": sell_orders[0]["price"] if sell_orders else None,
        "total_buy_volume": sum(o["volume_remain"] for o in buy_orders),
        "total_sell_volume": sum(o["volume_remain"] for o in sell_orders),
        "top_5_buy_orders": buy_orders[:5],
        "top_5_sell_orders": sell_orders[:5],
    }
    return json.dumps(result, indent=2)


@mcp.tool()
def get_blueprints_list(character_id: int | None = None) -> str:
    """Get all blueprints owned by the character with ME/TE/runs info."""
    client = _get_client(character_id)
    bps = market.get_blueprints(client)
    type_ids = list({b["type_id"] for b in bps})[:100]
    if type_ids:
        try:
            names = universe.resolve_names(client, type_ids)
            name_map = {n["id"]: n["name"] for n in names}
            for bp in bps:
                if bp["type_id"] in name_map:
                    bp["type_name"] = name_map[bp["type_id"]]
        except Exception:
            pass
    return json.dumps(bps, indent=2)


@mcp.tool()
def get_industry_jobs_list(
    include_completed: bool = False,
    character_id: int | None = None,
) -> str:
    """Get the character's industry jobs (manufacturing, research, etc.)."""
    client = _get_client(character_id)
    jobs = market.get_industry_jobs(client, include_completed)
    return json.dumps(jobs, indent=2)


# ──────────────────────────────────────────────
# Universe / Lookup Tools
# ──────────────────────────────────────────────

@mcp.tool()
def lookup_item_type(type_id: int) -> str:
    """Look up detailed information about an EVE item type by its type ID.
    Returns name, description, attributes, group, etc."""
    client = _get_public_client()
    info = universe.get_type_info(client, type_id)
    return json.dumps(info, indent=2)


@mcp.tool()
def search_item_type(name: str) -> str:
    """Search for an EVE item type by name. Returns matching type IDs and names."""
    client = _get_public_client()
    results = universe.resolve_ids(client, [name])
    return json.dumps(results, indent=2)


@mcp.tool()
def lookup_solar_system(system_id: int) -> str:
    """Look up information about a solar system by its ID."""
    client = _get_public_client()
    info = universe.get_system_info(client, system_id)
    return json.dumps(info, indent=2)


@mcp.tool()
def resolve_eve_names(ids: list[int]) -> str:
    """Resolve EVE IDs to names. Works for characters, corporations, alliances,
    types, systems, stations, etc."""
    client = _get_public_client()
    names = universe.resolve_names(client, ids)
    return json.dumps(names, indent=2)


# ──────────────────────────────────────────────
# High-Level Tools
# ──────────────────────────────────────────────

@mcp.tool()
def get_character_status(character_id: int | None = None) -> str:
    """Get a combined snapshot of the character: location, ship, and wallet balance."""
    client = _get_client(character_id)
    location = characters.get_character_location(client)
    ship = characters.get_character_ship(client)
    balance = wallet.get_wallet_balance(client)

    # Resolve names
    if "solar_system_id" in location:
        try:
            sys_info = universe.get_system_info(client, location["solar_system_id"])
            location["solar_system_name"] = sys_info.get("name", "Unknown")
        except Exception:
            pass
    if "ship_type_id" in ship:
        try:
            type_info = universe.get_type_info(client, ship["ship_type_id"])
            ship["ship_type_name"] = type_info.get("name", "Unknown")
        except Exception:
            pass

    return json.dumps({
        "location": location,
        "ship": ship,
        "wallet_balance_isk": balance,
    }, indent=2)


@mcp.tool()
def plan_route(
    systems: list[int],
    start: int = 30000142,
    end: int | None = None,
    flag: str = "shortest",
) -> str:
    """Plan an efficient multi-stop route between solar systems.

    Uses nearest-neighbour heuristic to minimise total jumps.

    Args:
        systems: List of solar system IDs to visit.
        start: Starting system (default: Jita 30000142).
        end: Return-to system (defaults to start).
        flag: 'shortest', 'secure', or 'insecure'.
    """
    client = _get_public_client()
    result = navigation.plan_multi_stop_route(client, systems, start=start, end=end, flag=flag)
    return json.dumps(result, indent=2)


@mcp.tool()
def get_assets_summary(character_id: int | None = None) -> str:
    """Get assets grouped by location with names and estimated ISK values.

    Much more useful than the raw asset list — shows totals per station."""
    client = _get_client(character_id)
    result = hauling.get_assets_summary_by_location(client)
    return json.dumps(result, indent=2)


@mcp.tool()
def find_valuables_to_haul(
    exclude_system: int = 30000142,
    max_cargo_m3: float = 135.0,
    min_value_isk: float = 500_000,
    max_unit_volume: float = 10.0,
    include_blueprints: bool = True,
    route_flag: str = "shortest",
    character_id: int | None = None,
) -> str:
    """Find valuable, portable items outside a home system and plan a pickup route.

    Automatically resolves locations, fetches prices, packs cargo by ISK/m³,
    and generates a nearest-neighbour route.

    Args:
        exclude_system: System to exclude from pickup (default: Jita).
        max_cargo_m3: Available cargo space (e.g. 135 m³ for an Ares).
        min_value_isk: Minimum value to consider for non-blueprint items.
        max_unit_volume: Max packaged volume per unit for non-BP items.
        include_blueprints: Whether to include BPOs/BPCs.
        route_flag: 'shortest', 'secure', or 'insecure'.
    """
    client = _get_client(character_id)
    result = hauling.find_portable_valuables(
        client,
        exclude_system=exclude_system,
        max_cargo_m3=max_cargo_m3,
        min_value_isk=min_value_isk,
        max_unit_volume=max_unit_volume,
        include_blueprints=include_blueprints,
        route_flag=route_flag,
    )
    return json.dumps(result, indent=2)


@mcp.tool()
def get_ship_fit_stats(eft_text: str) -> str:
    """Analyse a ship fitting from EFT format and return approximate stats.

    Computes defense (HP, EHP, resistances), fitting (CPU/PG), navigation,
    targeting, capacitor, mining yield, and cargo/ore hold.

    Args:
        eft_text: EFT-format fitting block, e.g.:
            [Covetor, My Fit]
            Mining Laser Upgrade II
            ...
    """
    client = _get_public_client()
    result = fitting_analysis.get_fit_stats(client, eft_text)
    return json.dumps(result, indent=2)


@mcp.tool()
def compare_ship_fits(eft_text_a: str, eft_text_b: str) -> str:
    """Compare two ship fittings side by side with delta values.

    Takes two EFT-format fitting blocks and returns stats for each plus
    a comparison with absolute and percentage differences.

    Args:
        eft_text_a: First fitting in EFT format.
        eft_text_b: Second fitting in EFT format.
    """
    client = _get_public_client()
    result = fitting_analysis.compare_fits(client, eft_text_a, eft_text_b)
    return json.dumps(result, indent=2)


@mcp.tool()
def get_fit_required_skills(eft_text: str) -> str:
    """Extract all skills required to fly a given ship fit.

    Parses the EFT-format fitting, looks up each hull/module/rig/drone's
    required skills from dogma attributes, and returns a deduplicated list
    with the maximum level needed for each skill.

    Args:
        eft_text: Ship fitting in EFT format.
    """
    client = _get_public_client()
    result = fitting_analysis.get_fit_required_skills(client, eft_text)
    return json.dumps(result, indent=2)


@mcp.tool()
def check_fit_readiness(eft_text: str) -> str:
    """Check which authenticated characters can fly a given fit.

    For each character, shows whether they meet all skill requirements,
    which skills they're missing entirely, and which are under-trained.

    Args:
        eft_text: Ship fitting in EFT format.
    """
    client = _get_client()
    char_clients = _get_all_clients()
    result = fitting_analysis.check_fit_readiness(client, eft_text, char_clients)
    return json.dumps(result, indent=2)


# ──────────────────────────────────────────────
# Cross-Character Tools
# ──────────────────────────────────────────────

@mcp.tool()
def get_all_characters_status() -> str:
    """Get a combined status snapshot for ALL authenticated characters.

    Returns location, ship, and wallet balance for every character in one call.
    Useful for a quick overview of all your accounts."""
    clients = _get_all_clients()
    results = []
    for client in clients:
        entry: dict[str, Any] = {"character_id": client.character_id}
        try:
            cid = client.character_id
            info = characters.get_character_info(client, cid)
            entry["character_name"] = info.get("name", "Unknown")

            loc = characters.get_character_location(client)
            if "solar_system_id" in loc:
                sys_info = universe.get_system_info(client, loc["solar_system_id"])
                entry["system"] = sys_info.get("name", str(loc["solar_system_id"]))
                entry["solar_system_id"] = loc["solar_system_id"]
            if "station_id" in loc:
                entry["station_id"] = loc["station_id"]

            ship = characters.get_character_ship(client)
            if "ship_type_id" in ship:
                type_info = universe.get_type_info(client, ship["ship_type_id"])
                entry["ship"] = type_info.get("name", "Unknown")
                entry["ship_name"] = ship.get("ship_name", "")

            entry["wallet_isk"] = wallet.get_wallet_balance(client)
        except Exception as e:
            entry["error"] = str(e)
        results.append(entry)
    return json.dumps(results, indent=2)


@mcp.tool()
def compare_skills_across_characters(skill_names: list[str] | None = None) -> str:
    """Compare skills across all authenticated characters.

    If skill_names is provided, only those skills are compared.
    Otherwise compares total SP and top-level skill stats.

    Args:
        skill_names: Optional list of skill names to compare (e.g. ['Mining', 'Astrogeology']).
    """
    clients = _get_all_clients()
    results = []

    # Resolve skill name -> type_id if filter provided
    target_skill_ids: set[int] | None = None
    skill_id_to_name: dict[int, str] = {}
    if skill_names:
        ref_client = clients[0] if clients else _get_client()
        id_results = universe.resolve_ids(ref_client, skill_names)
        target_skill_ids = set()
        for category in id_results.values():
            if isinstance(category, list):
                for item in category:
                    if isinstance(item, dict) and "id" in item:
                        target_skill_ids.add(item["id"])
                        skill_id_to_name[item["id"]] = item.get("name", str(item["id"]))

    for client in clients:
        entry: dict[str, Any] = {"character_id": client.character_id}
        try:
            cid = client.character_id
            info = characters.get_character_info(client, cid)
            entry["character_name"] = info.get("name", "Unknown")

            skill_data = skills.get_skills(client)
            entry["total_sp"] = skill_data.get("total_sp", 0)
            entry["unallocated_sp"] = skill_data.get("unallocated_sp", 0)

            trained = skill_data.get("skills", [])
            entry["skills_trained"] = len(trained)

            if target_skill_ids is not None:
                skill_map = {s["skill_id"]: s for s in trained}
                matched = {}
                for sid in target_skill_ids:
                    name = skill_id_to_name.get(sid, str(sid))
                    if sid in skill_map:
                        matched[name] = {
                            "level": skill_map[sid].get("active_skill_level", 0),
                            "sp": skill_map[sid].get("skillpoints_in_skill", 0),
                        }
                    else:
                        matched[name] = {"level": 0, "sp": 0}
                entry["requested_skills"] = matched
        except Exception as e:
            entry["error"] = str(e)
        results.append(entry)
    return json.dumps(results, indent=2)


@mcp.tool()
def compare_wallets() -> str:
    """Compare wallet balances across all authenticated characters.

    Returns each character's ISK balance and a total."""
    clients = _get_all_clients()
    results = []
    total = 0.0
    for client in clients:
        entry: dict[str, Any] = {"character_id": client.character_id}
        try:
            cid = client.character_id
            info = characters.get_character_info(client, cid)
            entry["character_name"] = info.get("name", "Unknown")
            balance = wallet.get_wallet_balance(client)
            entry["wallet_isk"] = balance
            total += balance
        except Exception as e:
            entry["error"] = str(e)
        results.append(entry)
    return json.dumps({"characters": results, "total_isk": total}, indent=2)


# ──────────────────────────────────────────────
# Industry Calculation Tools
# ──────────────────────────────────────────────

_sde_manager: SDEManager | None = None
_facility_store: FacilityStore | None = None
_public_cache: dict[str, tuple[float, Any]] = {}
_PUBLIC_CACHE_TTL = 3600


def _get_sde() -> SDE:
    global _sde_manager
    if _sde_manager is None:
        _sde_manager = SDEManager()
    return _sde_manager.get()


def _get_facility_store() -> FacilityStore:
    global _facility_store
    if _facility_store is None:
        _facility_store = FacilityStore()
    return _facility_store


def _get_public_client() -> ESIClient:
    """Client for public endpoints; works without config.yaml or logged-in characters."""
    try:
        return _get_client()
    except (RuntimeError, ValueError):
        try:
            return ESIClient(_get_config())
        except ValueError:
            return ESIClient(None)


def _cached(key: str, loader: Any) -> Any:
    """Cache large public ESI responses (cost indices, adjusted prices) for an hour."""
    now = time.time()
    hit = _public_cache.get(key)
    if hit and now - hit[0] < _PUBLIC_CACHE_TTL:
        return hit[1]
    value = loader()
    _public_cache[key] = (now, value)
    return value


def _resolve_item(sde: SDE, item: str) -> int:
    item = item.strip()
    if item.isdigit():
        return int(item)
    type_id = sde.find_type_id(item)
    if type_id is None:
        matches = sde.search_types(item, limit=10)
        raise ValueError(f"Item '{item}' not found. Similar: {matches}")
    return type_id


def _resolve_system(client: ESIClient, system: str) -> dict[str, Any]:
    system = system.strip()
    if system.isdigit():
        system_id = int(system)
    else:
        found = universe.resolve_ids(client, [system]).get("systems", [])
        if not found:
            raise ValueError(f"Solar system '{system}' not found")
        system_id = found[0]["id"]
    info = universe.get_system_info(client, system_id)
    return {"id": system_id, "name": info.get("name"), "security_status": info.get("security_status", 0.0)}


def _best_prices(client: ESIClient, type_ids: list[int], region_id: int, side: str) -> dict[int, float]:
    """Best regional price per type: lowest sell or highest buy."""
    prices: dict[int, float] = {}
    for tid in type_ids:
        orders = market.get_market_orders_region(client, region_id, tid, order_type=side)
        values = [o["price"] for o in orders]
        if values:
            prices[tid] = min(values) if side == "sell" else max(values)
    return prices


@mcp.tool()
def sde_status() -> str:
    """Show the local Static Data Export (SDE) cache status: release, download time, location."""
    global _sde_manager
    if _sde_manager is None:
        _sde_manager = SDEManager()
    return json.dumps(_sde_manager.status(), indent=2)


@mcp.tool()
def sde_update(force: bool = False) -> str:
    """Download CCP's Static Data Export if missing or a newer release exists.

    The SDE is also checked automatically once a day when industry tools run.

    Args:
        force: Re-download even if the cached release is current.
    """
    global _sde_manager
    if _sde_manager is None:
        _sde_manager = SDEManager()
    try:
        return json.dumps(_sde_manager.update(force=force), indent=2)
    except SDEError as e:
        return json.dumps({"error": str(e)})
    except Exception as e:  # network errors etc.
        return json.dumps({"error": f"SDE update failed: {e}"})


@mcp.tool()
def find_blueprint(name: str) -> str:
    """Find the blueprint for an item (or the item a blueprint makes) in the SDE.

    Returns base materials, products and time for manufacturing/reactions.

    Args:
        name: Item or blueprint name (exact, case-insensitive) or type ID.
    """
    try:
        sde = _get_sde()
    except SDEError as e:
        return json.dumps({"error": str(e)})
    try:
        type_id = _resolve_item(sde, name)
    except ValueError as e:
        return json.dumps({"error": str(e)})
    bp = sde.get_blueprint(type_id)
    if bp is None:
        return json.dumps({"error": f"No blueprint produces '{sde.type_name(type_id)}'"})
    acts = {}
    for activity, data in bp["activities"].items():
        acts[activity] = {
            "time_seconds": data.get("time"),
            "materials": [{"type_id": m["typeID"], "name": sde.type_name(m["typeID"]),
                           "quantity": m["quantity"]} for m in data.get("materials", [])],
            "products": [{"type_id": p["typeID"], "name": sde.type_name(p["typeID"]),
                          "quantity": p["quantity"]} for p in data.get("products", [])],
        }
    return json.dumps({
        "blueprint_type_id": bp["blueprint_type_id"],
        "blueprint_name": sde.type_name(bp["blueprint_type_id"]),
        "product_type_id": bp["product_type_id"],
        "product_name": sde.type_name(bp["product_type_id"]) if bp["product_type_id"] else None,
        "activities": acts,
    }, indent=2)


@mcp.tool()
def save_industry_facility(
    name: str,
    solar_system: str | None = None,
    structure_type: str | None = None,
    tax_rate: float = 0.25,
    rigs: list[str] | None = None,
    structure_id: int | None = None,
    notes: str | None = None,
    capital_tax_rate: float | None = None,
    supercapital_tax_rate: float | None = None,
    reaction_tax_rate: float | None = None,
    supercapital_yard: bool = False,
) -> str:
    """Save (or replace) an industry facility profile used by calculate_industry_job.

    ESI does not expose structure rigs or industry tax, so they are stored here.

    Args:
        name: Profile name, e.g. "Home Raitaru".
        solar_system: Solar system name or ID (security status is looked up via ESI).
            Optional when structure_id is given.
        structure_type: npc_station, raitaru, azbel, sotiyo, astrahus, fortizar,
            keepstar, athanor or tatara. Optional when structure_id is given
            (default npc_station otherwise).
        tax_rate: Facility industry tax in percent (NPC stations: 0.25).
        rigs: Full rig names, e.g.
            "Standup M-Set Basic Medium Ship Manufacturing Material Efficiency II".
            Bonuses and security multipliers are read from the SDE.
        structure_id: Player structure ID (see list_structures) or NPC station ID.
            System and structure type are filled in from ESI.
        notes: Free text.
        capital_tax_rate: Tax in percent for capital ships (carriers, dreads, FAX,
            freighters, Rorqual), if the owner sets it apart. Default: tax_rate.
        supercapital_tax_rate: Tax in percent for supercarriers and titans. Default: tax_rate.
        reaction_tax_rate: Tax in percent for reactions. Default: tax_rate.
        supercapital_yard: True if this structure is in the system with the supercapital
            construction upgrade (the only place supercarriers and titans can be built).
    """
    try:
        sde = _get_sde()
    except SDEError as e:
        return json.dumps({"error": str(e)})
    client = _get_public_client()
    try:
        if structure_id is not None:
            if structure_id >= structures.PLAYER_STRUCTURE_MIN_ID:
                info = structures.get_structure(_get_client(), structure_id)
                if info is None:
                    raise ValueError(f"Structure {structure_id} is not accessible to the active character")
                type_key = {v["type_id"]: k for k, v in STRUCTURE_TYPES.items()}.get(info.get("type_id"))
                if structure_type is None and type_key is None:
                    raise ValueError(
                        f"Structure type '{sde.type_name(info.get('type_id'))}' has no known industry "
                        f"bonuses; pass structure_type explicitly ({', '.join(STRUCTURE_TYPES)})")
                structure_type = structure_type or type_key
            else:
                info = universe.get_station_info(client, structure_id)
                structure_type = structure_type or "npc_station"
            solar_system = solar_system or str(info["solar_system_id" if "solar_system_id" in info else "system_id"])
            notes = notes or info.get("name")
        if solar_system is None:
            raise ValueError("solar_system is required when structure_id is not given")
        structure_type = structure_type or "npc_station"
        system = _resolve_system(client, solar_system)
        rig_profiles = []
        for rig_name in rigs or []:
            rig_id = sde.find_type_id(rig_name)
            activity = rig_activity(sde.type_name(rig_id) if rig_id else rig_name)
            rig_profiles.append(RigProfile(name=sde.type_name(rig_id) if rig_id else rig_name,
                                           type_id=rig_id, activity=activity))
        profile = FacilityProfile(
            name=name, structure_type=structure_type.strip().lower(),
            solar_system_id=system["id"], solar_system_name=system["name"],
            security_status=system["security_status"], tax_rate=tax_rate,
            tax_rates={k: v for k, v in (("manufacturing", tax_rate),
                                         ("capital_manufacturing", capital_tax_rate),
                                         ("supercapital_manufacturing", supercapital_tax_rate),
                                         ("reaction", reaction_tax_rate)) if v is not None},
            rigs=rig_profiles, structure_id=structure_id, notes=notes,
            supercapital_yard=supercapital_yard,
        )
        _get_facility_store().save(profile)
    except (ValueError, ESIError, OSError, RuntimeError) as e:
        return json.dumps({"error": str(e)})
    out = _facility_view(profile, sde)
    unknown = [r.name for r in profile.rigs if r.type_id is None]
    if unknown:
        out["warning"] = f"Rigs not found in SDE (bonuses guessed from name): {unknown}"
    return json.dumps(out, indent=2)


@mcp.tool()
def list_structures(
    solar_system: str,
    character_id: int | None = None,
    all_characters: bool = False,
    include_assets: bool = False,
    include_npc_stations: bool = True,
) -> str:
    """List player structures (Raitaru, Azbel, Sotiyo, Athanor, Tatara, citadels...)
    and NPC stations in a solar system, to pick a facility for industry calculations.

    Player structures are only visible to characters with docking access, so they
    are found through structure search, the character's industry jobs and assets,
    and the corporation's structures (with services, if the character has the role).
    Rigs and tax are not in ESI: use save_industry_facility with structure_id to
    turn a structure into a facility profile.

    Args:
        solar_system: Solar system name or ID, e.g. "5LJ-MD".
        character_id: Character whose access is used (default: active character).
        all_characters: Combine what every logged-in character can see.
        include_assets: Also scan asset locations (slow for large asset lists).
        include_npc_stations: Include NPC stations in the system.
    """
    public = _get_public_client()
    try:
        system = _resolve_system(public, solar_system)
        clients = _get_all_clients() if all_characters else [_get_client(character_id)]
    except (ValueError, ESIError, RuntimeError) as e:
        return json.dumps({"error": str(e)})

    rows: dict[int, dict[str, Any]] = {}
    warnings: set[str] = set()
    inaccessible = 0

    def character_name(client: ESIClient) -> str:
        token = client.auth.token_store.get(client.character_id) if client.auth else None
        return token.character_name if token else str(client.character_id)

    # Characters are checked in parallel; each search has its own time budget so
    # the tool answers well within MCP client timeouts.
    from concurrent.futures import ThreadPoolExecutor, wait
    pool = ThreadPoolExecutor(max_workers=min(len(clients), 4) or 1)
    futures = {
        pool.submit(structures.find_structures_in_system, c, system["id"], system["name"],
                    include_assets=include_assets, timeout=35.0): c
        for c in clients
    }
    npc_future = pool.submit(structures.get_npc_stations, public, system["id"]) \
        if include_npc_stations else None
    done, not_done = wait(futures, timeout=40.0)
    pool.shutdown(wait=False, cancel_futures=True)
    for future in not_done:
        warnings.add(f"{character_name(futures[future])}: timed out, ask again (results are cached).")
    for future in done:
        client = futures[future]
        name = character_name(client)
        try:
            found = future.result()
        except (ESIError, RuntimeError) as e:
            warnings.add(f"{name}: {e}")
            continue
        warnings.update(found["warnings"])
        inaccessible += found["inaccessible"]
        for sid, row in found["structures"].items():
            merged = rows.setdefault(sid, {**row, "accessible_by": []})
            merged["found_via"] = sorted(set(merged["found_via"]) | set(row["found_via"]))
            for key in ("services", "state"):
                if key in row:
                    merged[key] = row[key]
            merged["accessible_by"].append(name)

    npc = []
    if npc_future is not None:
        try:
            npc = npc_future.result(timeout=5.0)
        except Exception as e:  # noqa: BLE001 - ESI error or timeout
            warnings.add(f"NPC stations: {e or 'timed out'}")

    try:
        sde: SDE | None = _get_sde()
    except SDEError:
        sde = None
    type_keys = {v["type_id"]: k for k, v in STRUCTURE_TYPES.items() if v["type_id"]}
    owner_ids = [r["owner_id"] for r in [*rows.values(), *npc] if r.get("owner_id")]
    try:
        owners = {n["id"]: n["name"] for n in universe.resolve_names(public, owner_ids)}
    except ESIError:
        owners = {}
    profiles = {p.structure_id: p.name for p in _get_facility_store().list() if p.structure_id}

    def enrich(row: dict[str, Any], key: str) -> dict[str, Any]:
        tid = row.get("type_id")
        row["type_name"] = sde.type_name(tid) if sde and tid else None
        row["structure_type"] = "npc_station" if key == "station_id" else type_keys.get(tid)
        row["owner_name"] = owners.get(row.get("owner_id"))
        row["facility_profile"] = profiles.get(row[key])
        return row

    out = {
        "solar_system": system,
        "structures": sorted((enrich(r, "structure_id") for r in rows.values()),
                             key=lambda r: (r["structure_type"] is None, r.get("name") or "")),
        "npc_stations": [enrich(r, "station_id") for r in npc],
        "characters_checked": len(clients),
    }
    if inaccessible:
        out["inaccessible_structures"] = (
            f"{inaccessible} known structure(s) could not be read (no docking access); "
            "their system is unknown.")
    if warnings:
        out["warnings"] = sorted(warnings)
    out["next_step"] = ("To use one in calculations: save_industry_facility(name=..., "
                        "structure_id=<id>, tax_rate=..., rigs=[...]).")
    return json.dumps(out, indent=2)


def _facility_view(profile: FacilityProfile, sde: SDE | None) -> dict[str, Any]:
    """Profile as stored, plus the effective rig bonuses in its security class."""
    d = profile.model_dump()
    d["security_class"] = profile.security_class
    d["tax_rates_effective"] = {k: profile.tax_for(k) for k in TAX_KINDS}
    d["hull_bonuses"] = industry_calc._hull_bonuses(sde, profile.structure_type)
    d["rigs_effective"] = [industry_calc.describe_rig(sde, r, profile.security_class)
                           for r in profile.rigs]
    return d


@mcp.tool()
def list_industry_facilities() -> str:
    """List saved industry facility profiles with effective hull and rig bonuses."""
    try:
        sde: SDE | None = _get_sde()
    except SDEError:
        sde = None
    return json.dumps([_facility_view(p, sde) for p in _get_facility_store().list()], indent=2)


@mcp.tool()
def inspect_rig(name: str, security: str = "nullsec") -> str:
    """Show how a Standup rig (or structure hull) is interpreted: raw SDE dogma
    attributes, effective bonuses in a security class, activity and products.

    Args:
        name: Rig or structure name (exact) or type ID.
        security: highsec, lowsec or nullsec.
    """
    try:
        sde = _get_sde()
        type_id = _resolve_item(sde, name)
    except (SDEError, ValueError) as e:
        return json.dumps({"error": str(e)})
    type_name = sde.type_name(type_id)
    out: dict[str, Any] = {"type_id": type_id, "name": type_name,
                           "group": sde.group_name(type_id),
                           "dogma": sde.named_dogma(type_id)}
    if security not in ("highsec", "lowsec", "nullsec"):
        return json.dumps({"error": "security must be highsec, lowsec or nullsec"})
    if sde.categories.get(sde.category_id(type_id) or -1) == "Structure Module":
        rig = RigProfile(name=type_name, type_id=type_id, activity=rig_activity(type_name))
        out["effective"] = industry_calc.describe_rig(sde, rig, security)
    return json.dumps(out, indent=2)


@mcp.tool()
def delete_industry_facility(name: str) -> str:
    """Delete a saved industry facility profile by name."""
    return json.dumps({"deleted": _get_facility_store().delete(name)})


@mcp.tool()
def get_system_cost_index(solar_system: str) -> str:
    """Get the industry cost indices of a solar system (manufacturing, reaction, invention...).

    Args:
        solar_system: Solar system name or ID.
    """
    client = _get_public_client()
    try:
        system = _resolve_system(client, solar_system)
    except (ValueError, ESIError) as e:
        return json.dumps({"error": str(e)})
    systems = _cached("industry_systems", lambda: industry.get_industry_systems(client))
    indices = next((
        {ci["activity"]: ci["cost_index"] for ci in s.get("cost_indices", [])}
        for s in systems if s.get("solar_system_id") == system["id"]
    ), {})
    return json.dumps({"solar_system": system, "cost_indices": indices}, indent=2)


@mcp.tool()
def calculate_industry_job(
    item: str,
    runs: int = 1,
    me: int = 0,
    te: int = 0,
    facility: str | None = None,
    character_id: int | None = None,
    use_character_skills: bool = True,
    alpha_clone: bool = False,
    include_job_cost: bool = True,
    price_source: str = "none",
    region_id: int = 10000002,
) -> str:
    """Calculate materials, time, job installation cost and optional profit of a
    manufacturing or reaction job.

    Applies blueprint ME/TE, structure hull bonuses, rigs (with high/low/null-sec
    multiplier), Industry/Advanced Industry/Reactions skills, system cost index,
    facility tax, SCC surcharge (4%) and optional alpha clone tax (0.25%).

    Args:
        item: Product or blueprint name (or type ID), e.g. "Rifter".
        runs: Number of runs.
        me: Blueprint material efficiency (0-10).
        te: Blueprint time efficiency (0-20).
        facility: Saved facility profile name (see save_industry_facility).
            Without it, an NPC station with no bonuses and 0.25% tax is assumed,
            and no cost index is applied.
        character_id: Character whose skills are used (default: active character).
        use_character_skills: Read skills from ESI; if False assume all at level 5.
        alpha_clone: Add the alpha clone tax.
        include_job_cost: Fetch cost index and adjusted prices to compute job cost.
        price_source: "none", "sell" (lowest sell) or "buy" (highest buy) regional
            prices for materials and product, to compute total cost and profit.
        region_id: Region for price_source (default The Forge / Jita).
    """
    try:
        sde = _get_sde()
    except SDEError as e:
        return json.dumps({"error": str(e)})
    try:
        type_id = _resolve_item(sde, item)
        profile = None
        if facility:
            profile = _get_facility_store().get(facility)
            if profile is None:
                names = [p.name for p in _get_facility_store().list()]
                raise ValueError(f"Facility '{facility}' not found. Saved: {names}")
        bp = sde.get_blueprint(type_id)
        if bp is None or bp["activity"] is None:
            raise ValueError(f"No manufacturing/reaction blueprint for '{sde.type_name(type_id)}'")

        skills = None
        if use_character_skills:
            try:
                skills = industry_calc.Skills.from_esi(
                    skills_mod.get_skills(_get_client(character_id)))
            except (RuntimeError, ESIError):
                skills = None  # fall back to all-5

        client = _get_public_client()
        cost_index = adjusted = None
        if include_job_cost:
            adjusted = _cached("adjusted_prices", lambda: industry.get_adjusted_prices(client))
            cost_index = 0.0
            if profile is not None:
                systems = _cached("industry_systems", lambda: industry.get_industry_systems(client))
                for s in systems:
                    if s.get("solar_system_id") == profile.solar_system_id:
                        cost_index = next((float(ci["cost_index"]) for ci in s.get("cost_indices", [])
                                           if ci["activity"] == bp["activity"]), 0.0)
                        break

        material_prices = product_price = None
        if price_source in ("sell", "buy"):
            act = bp["activities"][bp["activity"]]
            mat_ids = [int(m["typeID"]) for m in act.get("materials", [])]
            prices = _best_prices(client, mat_ids + [bp["product_type_id"]], region_id, price_source)
            material_prices = {t: prices[t] for t in mat_ids if t in prices}
            product_price = prices.get(bp["product_type_id"])

        result = industry_calc.calculate_job(
            sde, type_id, runs=runs, me=me, te=te, facility=profile, skills=skills,
            cost_index=cost_index, adjusted_prices=adjusted, alpha_clone=alpha_clone,
            material_prices=material_prices, product_price=product_price,
        )
    except (ValueError, ESIError) as e:
        return json.dumps({"error": str(e)})
    if skills is None:
        result["modifiers"]["skills_note"] = "Character skills unavailable; assumed level 5."
    if price_source in ("sell", "buy"):
        result["price_source"] = {"side": price_source, "region_id": region_id}
    result["sde_release"] = sde.release
    return json.dumps(result, indent=2)


# ──────────────────────────────────────────────
# Entry Point
# ──────────────────────────────────────────────

def _register_http_routes(callback_path: str, login_key: str | None = None) -> None:
    """Routes served next to the MCP endpoint when running over HTTP.

    ``login_key`` protects the browser login page (/login); when None, the page
    starts the SSO login directly and the reverse proxy must protect it.
    """
    import hmac
    from urllib.parse import parse_qs
    from starlette.requests import Request
    from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse
    from eve_esi.login_page import render_error, render_login_form

    def _start_login() -> RedirectResponse | HTMLResponse:
        from eve_esi.auth import EVEAuth
        try:
            config = _get_config()
        except ValueError as e:
            return HTMLResponse(render_error(str(e), "EVE SSO is not configured on this server."),
                                status_code=500)
        return RedirectResponse(_pending_logins.start(EVEAuth(config)), status_code=303)

    # After the access key is entered once, a signed cookie lets the same
    # browser add more characters for a while without typing it again.
    import hashlib
    import time as _time
    remember_cookie, remember_seconds = "eve_mcp_login", 12 * 3600

    def _remember_value(expires: int) -> str:
        sig = hmac.new(login_key.encode(), f"login:{expires}".encode(), hashlib.sha256).hexdigest()
        return f"{expires}.{sig}"

    def _remembered(request: Request) -> bool:
        raw = request.cookies.get(remember_cookie, "")
        exp, _, _sig = raw.partition(".")
        if not login_key or not exp.isdigit() or int(exp) < _time.time():
            return False
        return hmac.compare_digest(raw, _remember_value(int(exp)))

    @mcp.custom_route("/login", methods=["GET", "POST"])
    async def login_page(request: Request) -> HTMLResponse | RedirectResponse:
        if login_key is None:
            return _start_login()
        remembered = _remembered(request)
        if request.method == "GET":
            return HTMLResponse(render_login_form(remembered=remembered))
        if not remembered:
            form = parse_qs((await request.body()).decode("utf-8", "replace"))
            key = form.get("key", [""])[0]
            if not hmac.compare_digest(key.encode(), login_key.encode()):
                import anyio
                await anyio.sleep(1)  # slow down guessing
                return HTMLResponse(render_login_form("Wrong access key."), status_code=401)
        response = _start_login()
        if isinstance(response, RedirectResponse):
            response.set_cookie(remember_cookie, _remember_value(int(_time.time()) + remember_seconds),
                                max_age=remember_seconds, path="/login", httponly=True,
                                secure=request.url.scheme == "https"
                                or request.headers.get("x-forwarded-proto") == "https",
                                samesite="lax")
        return response

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"status": "ok"})

    @mcp.custom_route(callback_path, methods=["GET"])
    async def sso_callback(request: Request) -> HTMLResponse:
        import anyio
        from eve_esi.auth import EVEAuth
        from eve_esi.login_page import fetch_identity, render_success

        params = request.query_params
        # Logins started by the web dashboard share this callback: their state
        # starts with "dash-". Hand code/state over to the dashboard, which holds
        # the PKCE verifier and exchanges the code itself.
        from eve_esi.remote import normalize_public_url
        dash_url = normalize_public_url(os.environ.get("EVE_DASHBOARD_PUBLIC_URL"))
        if dash_url and (params.get("state") or "").startswith("dash-"):
            dash_path = os.environ.get("EVE_DASHBOARD_CALLBACK_PATH", "/auth/callback")
            return RedirectResponse(f"{dash_url}{dash_path}?{request.url.query}",
                                    status_code=303)
        if "error" in params:
            msg = params.get("error_description", params["error"])
            return HTMLResponse(render_error(msg, retry_url="/login"), status_code=400)
        found, verifier = _pending_logins.pop(params.get("state"))
        if not found or "code" not in params:
            return HTMLResponse(render_error("Unknown or expired login link.", retry_url="/login"),
                                status_code=400)
        auth = EVEAuth(_get_config())
        try:
            token = await anyio.to_thread.run_sync(auth.complete_login, params["code"], verifier)
        except Exception as e:  # noqa: BLE001 - shown to the user
            return HTMLResponse(render_error(str(e), retry_url="/login"), status_code=400)
        _clients.pop(token.character_id, None)
        ident = await anyio.to_thread.run_sync(
            fetch_identity, _get_public_client(), token.character_id, token.character_name)
        return HTMLResponse(render_success(ident, add_url="/login", dashboard_url=dash_url))


def main():
    """Run the MCP server (stdio by default; see README "Remote access")."""
    from eve_esi.remote import BearerTokenMiddleware, RemoteSettings

    global _http_mode
    try:
        settings = RemoteSettings.from_env_and_args(sys.argv[1:])
        settings.check_auth_config()
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(2)

    try:
        _get_config()
    except ValueError:
        print(
            "WARNING: no config.yaml found (looked in the working directory, "
            f"{Path.cwd()}) and EVE_CLIENT_ID is not set. Public tools (industry "
            "calculations, prices, universe lookups) work; character tools and "
            "login need the EVE SSO config.",
            file=sys.stderr,
        )

    if settings.transport == "stdio":
        mcp.run(transport="stdio")
        return

    import uvicorn
    from urllib.parse import urlparse
    from mcp.server.transport_security import TransportSecuritySettings

    mcp.settings.host = settings.host
    mcp.settings.port = settings.port
    if settings.allowed_hosts:
        mcp.settings.transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=settings.allowed_hosts,
            allowed_origins=settings.allowed_origins,
        )
    elif settings.host not in ("127.0.0.1", "localhost", "::1"):
        # Behind a reverse proxy the Host header is the public domain.
        mcp.settings.transport_security = TransportSecuritySettings(
            enable_dns_rebinding_protection=False)

    # The SSO callback is served on the path of callback_url, unless the reverse
    # proxy rewrites paths (EVE_MCP_CALLBACK_PATH).
    callback_path = settings.callback_path
    if not callback_path:
        try:
            callback_path = urlparse(_get_config().eve_sso.callback_url).path or "/callback"
        except ValueError:
            callback_path = "/callback"  # no config yet; login tool will report it
    _register_http_routes(callback_path, settings.effective_login_key)
    _http_mode = True

    if settings.transport == "sse":
        mcp.settings.sse_path = settings.path
        app = mcp.sse_app()
    else:
        mcp.settings.streamable_http_path = settings.path
        app = mcp.streamable_http_app()
    if settings.auth_token:
        app = BearerTokenMiddleware(app, settings.auth_token, {"/health", "/login", callback_path})
    else:
        print("WARNING: the MCP endpoint is open (no EVE_MCP_AUTH_TOKEN): anyone who can "
              "reach it can use your characters' data.", file=sys.stderr)
    if not settings.effective_login_key:
        print("WARNING: /login has no access key (EVE_MCP_LOGIN_KEY): anyone who can reach "
              "it can link characters. Set the key or protect /login on your proxy.",
              file=sys.stderr)

    uvicorn.run(app, host=settings.host, port=settings.port,
                proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()

