"""Endpoints used by the dashboard's background sync.

Each function returns a :class:`Fetched` with the data and the time ESI says
the response stays cached (``Expires`` header), so the caller can avoid asking
again before new data can exist.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Mapping, Optional

from eve_esi.client import ESIClient


@dataclass
class Fetched:
    data: Any
    expires: Optional[datetime]


def parse_expires(headers: Mapping[str, str]) -> Optional[datetime]:
    value = headers.get("Expires") if headers else None
    if not value:
        return None
    try:
        dt = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _get(client: ESIClient, path: str, authenticated: bool = True,
         params: dict | None = None) -> Fetched:
    data, headers = client.get_with_headers(path, authenticated, params)
    return Fetched(data, parse_expires(headers))


def _get_all(client: ESIClient, path: str, authenticated: bool = True) -> Fetched:
    data, headers = client.get_paginated_with_headers(path, authenticated)
    return Fetched(data, parse_expires(headers))


def wallet_balance(client: ESIClient) -> Fetched:
    """ISK balance. Scope: esi-wallet.read_character_wallet.v1"""
    return _get(client, f"/characters/{client.character_id}/wallet/")


def wallet_journal(client: ESIClient) -> Fetched:
    """Wallet journal, all pages (ESI keeps about 30 days).

    Scope: esi-wallet.read_character_wallet.v1
    """
    return _get_all(client, f"/characters/{client.character_id}/wallet/journal/")


def wallet_transactions(client: ESIClient, from_id: int | None = None) -> Fetched:
    """Up to 2500 market transactions older than or equal to ``from_id`` (newest first).

    Scope: esi-wallet.read_character_wallet.v1
    """
    params = {"from_id": from_id} if from_id else None
    return _get(client, f"/characters/{client.character_id}/wallet/transactions/", params=params)


def assets(client: ESIClient) -> Fetched:
    """All assets, all pages. Scope: esi-assets.read_assets.v1"""
    return _get_all(client, f"/characters/{client.character_id}/assets/")


def market_orders(client: ESIClient) -> Fetched:
    """Open market orders. Scope: esi-markets.read_character_orders.v1"""
    return _get(client, f"/characters/{client.character_id}/orders/")


def mining_ledger(client: ESIClient) -> Fetched:
    """Personal mining ledger (last 30 days, per day/system/ore).

    Scope: esi-industry.read_character_mining.v1
    """
    return _get_all(client, f"/characters/{client.character_id}/mining/")


def solar_systems(client: ESIClient) -> Fetched:
    """IDs of every solar system (public)."""
    return _get(client, "/universe/systems/", authenticated=False)


def market_prices(client: ESIClient) -> Fetched:
    """CCP average/adjusted prices for every type (public)."""
    return _get(client, "/markets/prices/", authenticated=False)


def character_public(client: ESIClient, character_id: int) -> Fetched:
    """Public character info (corporation_id, alliance_id, ...)."""
    return _get(client, f"/characters/{character_id}/", authenticated=False)


def structure(client: ESIClient, structure_id: int) -> Fetched:
    """Player structure name/system. Needs docking access.

    Scope: esi-universe.read_structures.v1
    """
    return _get(client, f"/universe/structures/{structure_id}/")


def contracts(client: ESIClient) -> Fetched:
    """Contracts issued by or to the character (last ~30 days), all pages.

    Scope: esi-contracts.read_character_contracts.v1
    """
    return _get_all(client, f"/characters/{client.character_id}/contracts/")


def contract_items(client: ESIClient, contract_id: int) -> Fetched:
    """Items of an item exchange or auction contract.

    Scope: esi-contracts.read_character_contracts.v1
    """
    return _get(client, f"/characters/{client.character_id}/contracts/{contract_id}/items/")


def blueprints(client: ESIClient) -> Fetched:
    """Blueprints owned by the character, all pages.

    quantity -1 = original (BPO), -2 = copy (BPC), >0 = stack of originals;
    runs -1 for originals. Scope: esi-characters.read_blueprints.v1
    """
    return _get_all(client, f"/characters/{client.character_id}/blueprints/")


def industry_jobs(client: ESIClient) -> Fetched:
    """Personal industry jobs, completed ones included (ESI keeps them about 90 days).

    Scope: esi-industry.read_character_jobs.v1
    """
    return _get(client, f"/characters/{client.character_id}/industry/jobs/",
                params={"include_completed": "true"})


def skills(client: ESIClient) -> Fetched:
    """Trained skills: {"skills": [{"skill_id", "active_skill_level",
    "trained_skill_level", ...}], "total_sp"}. Scope: esi-skills.read_skills.v1
    """
    return _get(client, f"/characters/{client.character_id}/skills/")


def industry_systems(client: ESIClient) -> Fetched:
    """Industry cost indices of every solar system (public)."""
    return _get(client, "/industry/systems/", authenticated=False)
