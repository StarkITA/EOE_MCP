"""Group wallet journal ``ref_type`` values into activities.

ESI has ~150 ref types; we only name the ones that matter for an income
overview and put the rest under "Altro". Edit the tables below to regroup.

Entries in NEUTRAL move ISK around without earning or spending it (buy-order
escrow, contract deposits and their refunds): they are kept in the database
but left out of income and expense totals. Transfers between your own
characters are left out too (see queries.py).
"""

from __future__ import annotations

from dashboard.i18n import N_

# Order = display order and fixed color slot (never re-ordered by rank).
CATEGORIES: list[str] = [
    N_("Ratting"), N_("Mercato"), N_("Missioni"), N_("Mining"), N_("Industria"),
    N_("Contratti"), N_("Trasferimenti"), N_("Altro"),
]

CATEGORY_COLORS: dict[str, str] = {
    # Dark-surface categorical palette, validated for CVD separation.
    "Ratting": "#eb6263",
    "Mercato": "#338ced",
    "Missioni": "#d28e05",
    "Mining": "#00a888",
    "Industria": "#e76624",
    "Contratti": "#9887ef",
    "Trasferimenti": "#e24d8b",
    "Altro": "#0aac23",
}

SERIES_COLORS: list[str] = [
    "#338ced", "#e76624", "#00a888", "#d28e05",
    "#e24d8b", "#0aac23", "#9887ef", "#eb6263",
]

_REF_TYPES: dict[str, set[str]] = {
    "Ratting": {
        "bounty_prizes", "bounty_prize", "ess_escrow_transfer",
        "corporate_reward_payout",  # guess: also used for some PvE payouts
    },
    "Mercato": {
        "market_transaction", "transaction_tax", "brokers_fee",
        "market_provider_tax", "market_fine_paid",
    },
    "Missioni": {
        "agent_mission_reward", "agent_mission_time_bonus_reward",
        "agent_mission_collateral_paid", "agent_mission_collateral_refunded",
        "agent_donation", "agent_location_services", "agent_miscellaneous",
        "agent_security_services",
    },
    "Industria": {
        "industry_job_tax", "manufacturing", "researching_time_productivity",
        "researching_material_productivity", "copying", "reverse_engineering",
        "reaction", "reprocessing_tax", "planetary_import_tax",
        "planetary_export_tax", "planetary_construction",
        "structure_gate_jump", "skyhook_claim_fee",
    },
    "Contratti": {
        "contract_price", "contract_price_payment_corp", "contract_reward",
        "contract_brokers_fee", "contract_brokers_fee_corp",
        "contract_sales_tax", "contract_auction_bid", "contract_auction_bid_refund",
        "contract_auction_sold", "contract_auction_bid_corp",
    },
    "Trasferimenti": {
        "player_donation", "player_trading", "corporation_account_withdrawal",
        "corporation_dividend_payment", "union_payment",
    },
}

NEUTRAL: set[str] = {
    "market_escrow",
    "contract_deposit", "contract_deposit_refund",
    "contract_collateral", "contract_collateral_refund",
    "contract_collateral_deposited_corp", "contract_collateral_payout",
    "contract_reward_deposited", "contract_reward_deposited_corp",
    "contract_reward_refund", "contract_deposit_sales_tax",
    "contract_deposit_corp",
}

_LOOKUP: dict[str, str] = {
    ref: cat for cat, refs in _REF_TYPES.items() for ref in refs
}


def categorize(ref_type: str) -> str:
    """Activity for a journal ref_type ("Neutro" for escrow/deposits)."""
    if ref_type in NEUTRAL:
        return N_("Neutro")
    return _LOOKUP.get(ref_type, "Altro")


def color_for(category: str) -> str:
    return CATEGORY_COLORS.get(category, "#9c9c9c")


def nice_ref_type(ref_type: str) -> str:
    return ref_type.replace("_", " ").capitalize()
