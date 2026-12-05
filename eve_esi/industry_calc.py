"""Industry calculations: materials, job time, job installation cost, profit.

Pure functions working on the SDE cache (``eve_esi.sde``) and a saved facility
profile (``eve_esi.facilities``); ESI data (cost indices, adjusted prices,
market prices, skills) is passed in by the caller.

Formulas (EVE University wiki "Manufacturing", Equinox-era taxes):
    material qty  = max(runs, ceil(round(base * runs * ME_mult, 2)))
    ME_mult       = (1 - BP_ME/100) * hull_ME * prod(1 - rig_ME% * sec_mult / 100)
    time          = base * runs * (1 - BP_TE/100) * hull_TE * prod(1 - rig_TE% * sec_mult / 100)
                    * skills
    EIV           = sum(base qty (ME0, no bonuses) * adjusted price) * runs
    job cost      = EIV * (cost_index * hull_cost * rig_cost + facility tax + SCC 4% [+ alpha 0.25%])
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Optional

from eve_esi.facilities import (
    DEFAULT_SECURITY_MULTIPLIERS,
    SHIP_GROUPS_BY_SIZE,
    STRUCTURE_TYPES,
    FacilityProfile,
    RigProfile,
    guess_rig_bonuses,
    rig_family,
    tax_kind,
)
from eve_esi.sde import SDE

SCC_SURCHARGE = 0.04
ALPHA_CLONE_TAX = 0.0025
NPC_STATION_TAX = 0.0025

SKILL_INDUSTRY = 3380
SKILL_ADVANCED_INDUSTRY = 3388
SKILL_REACTIONS = 45746

ATTR_SEC_MODIFIER = {"highsec": 2355, "lowsec": 2356, "nullsec": 2357}
SEC_MODIFIER_NAMES = {"highsec": "hiSecModifier", "lowsec": "lowSecModifier", "nullsec": "nullSecModifier"}
ATTR_RIG_TE, ATTR_RIG_ME, ATTR_RIG_COST = 2593, 2594, 2595
ATTR_HULL_ME, ATTR_HULL_COST, ATTR_HULL_TE = 2600, 2601, 2602

ADVANCED_META_GROUPS = {2, 14}  # Tech II, Tech III

# Reactor rigs have their own security scaling (they can't be fitted in high-sec).
REACTOR_SECURITY_MULTIPLIERS = {"highsec": 1.0, "lowsec": 1.0, "nullsec": 1.1}


@dataclass
class Skills:
    industry: int = 5
    advanced_industry: int = 5
    reactions: int = 5

    @classmethod
    def from_esi(cls, skills_response: dict[str, Any]) -> "Skills":
        levels = {
            s["skill_id"]: s.get("active_skill_level", s.get("trained_skill_level", 0))
            for s in skills_response.get("skills", [])
        }
        return cls(
            industry=levels.get(SKILL_INDUSTRY, 0),
            advanced_industry=levels.get(SKILL_ADVANCED_INDUSTRY, 0),
            reactions=levels.get(SKILL_REACTIONS, 0),
        )


@dataclass
class FacilityBonuses:
    """Resolved multipliers for one product in one facility."""
    me_multiplier: float = 1.0
    te_multiplier: float = 1.0
    cost_multiplier: float = 1.0
    security_class: str = "highsec"
    applied_rigs: list[dict[str, Any]] = field(default_factory=list)
    hull: dict[str, float] = field(default_factory=dict)


def material_quantity(base_per_run: int, runs: int, me_multiplier: float) -> int:
    """Quantity of one material for a whole job (rounding is per job)."""
    if base_per_run <= 0:
        return 0
    qty = math.ceil(round(base_per_run * runs * me_multiplier, 2))
    return max(runs, qty)


def _hull_bonuses(sde: Optional[SDE], structure_type: str) -> dict[str, float]:
    """Hull multipliers: manufacturing me/te/cost and reaction_te/reaction_cost."""
    spec = STRUCTURE_TYPES[structure_type]
    me, te, cost = spec["me"], spec["te"], spec["cost"]
    r_te, r_cost = spec.get("reaction_te", 1.0), spec.get("reaction_cost", 1.0)
    type_id = spec["type_id"]
    if sde is not None and type_id is not None:
        me = sde.dogma_by_name(type_id, "strEngMatBonus", ATTR_HULL_ME) or me
        te = sde.dogma_by_name(type_id, "strEngTimeBonus", ATTR_HULL_TE) or te
        cost = sde.dogma_by_name(type_id, "strEngCostBonus", ATTR_HULL_COST) or cost
        for attr, value in sde.named_dogma(type_id).items():
            a = attr.lower()
            if "reaction" in a and "time" in a and 0 < value < 1:
                r_te = value
            elif "reaction" in a and "cost" in a and 0 < value < 1:
                r_cost = value
    return {"me": me, "te": te, "cost": cost, "reaction_te": r_te, "reaction_cost": r_cost}


def _rig_bonuses(sde: Optional[SDE], rig: RigProfile, sec_class: str) -> dict[str, float]:
    """Return rig bonus percentages (already multiplied by security)."""
    guess = guess_rig_bonuses(rig.name)
    me, te, cost = rig.me_bonus, rig.te_bonus, rig.cost_bonus
    defaults = REACTOR_SECURITY_MULTIPLIERS if rig.activity == "reaction" else DEFAULT_SECURITY_MULTIPLIERS
    sec_mult = defaults[sec_class]
    if sde is not None and rig.type_id is not None:
        tid = rig.type_id
        d_me = sde.dogma_by_name(tid, "attributeEngRigMatBonus", ATTR_RIG_ME)
        d_te = sde.dogma_by_name(tid, "attributeEngRigTimeBonus", ATTR_RIG_TE)
        d_cost = sde.dogma_by_name(tid, "attributeEngRigCostBonus", ATTR_RIG_COST)
        me = abs(d_me) if me is None and d_me is not None else me
        te = abs(d_te) if te is None and d_te is not None else te
        cost = abs(d_cost) if cost is None and d_cost is not None else cost
        dogma_sec = sde.dogma_by_name(tid, SEC_MODIFIER_NAMES[sec_class], ATTR_SEC_MODIFIER[sec_class])
        if dogma_sec is not None:
            sec_mult = dogma_sec
    me = guess.get("me_bonus", 0.0) if me is None else me
    te = guess.get("te_bonus", 0.0) if te is None else te
    cost = guess.get("cost_bonus", 0.0) if cost is None else cost
    return {"me": me * sec_mult, "te": te * sec_mult, "cost": cost * sec_mult,
            "security_multiplier": sec_mult}


def describe_rig(sde: Optional[SDE], rig: RigProfile, sec_class: str) -> dict[str, Any]:
    """Effective bonuses of a rig in a security class, with where they came from."""
    rb = _rig_bonuses(sde, rig, sec_class)
    has_dogma = bool(sde is not None and rig.type_id is not None and sde.dogma.get(rig.type_id))
    fam = rig_family(rig.name)
    applies_to: Any
    if rig.categories or rig.groups:
        applies_to = {"categories": rig.categories, "groups": rig.groups}
    elif fam["all"]:
        applies_to = f"all {rig.activity} jobs"
    else:
        applies_to = {k: sorted(v) for k, v in fam.items() if isinstance(v, set) and v}
        if fam["tech"]:
            applies_to["tech"] = fam["tech"]
    return {
        "name": rig.name,
        "type_id": rig.type_id,
        "activity": rig.activity,
        "me_bonus_pct": round(rb["me"], 4),
        "te_bonus_pct": round(rb["te"], 4),
        "cost_bonus_pct": round(rb["cost"], 4),
        "security_multiplier": rb["security_multiplier"],
        "bonus_source": "manual" if any(v is not None for v in (rig.me_bonus, rig.te_bonus, rig.cost_bonus))
                        else "sde_dogma" if has_dogma else "rig_name",
        "applies_to": applies_to or "unknown: set categories/groups in the facility profile",
    }


def rig_applies(sde: SDE, rig: RigProfile, product_type_id: int, activity: str) -> bool:
    """Whether a rig affects a job producing ``product_type_id``."""
    if rig.activity != activity:
        return False
    category = sde.categories.get(sde.category_id(product_type_id) or -1)
    group = sde.group_name(product_type_id)
    if rig.categories or rig.groups:
        return category in rig.categories or group in rig.groups

    fam = rig_family(rig.name)
    if fam["all"]:
        return True
    t = sde.types.get(product_type_id)
    is_advanced = bool(t and t.meta_group_id in ADVANCED_META_GROUPS)
    if fam["tech"] == "advanced" and not is_advanced:
        tech_ok = False
    elif fam["tech"] == "basic" and is_advanced:
        tech_ok = False
    else:
        tech_ok = True

    if fam["ship_sizes"] and category == "Ship":
        groups = set().union(*(SHIP_GROUPS_BY_SIZE[s] for s in fam["ship_sizes"]))
        return tech_ok and group in groups
    if fam["categories"] and category in fam["categories"]:
        return True
    if fam["groups"] and group in fam["groups"]:
        return True
    return False


def resolve_facility_bonuses(
    sde: SDE, facility: Optional[FacilityProfile], product_type_id: int, activity: str
) -> FacilityBonuses:
    if facility is None:
        return FacilityBonuses(hull={"me": 1.0, "te": 1.0, "cost": 1.0})
    sec = facility.security_class
    hull = _hull_bonuses(sde, facility.structure_type)
    b = FacilityBonuses(security_class=sec, hull=hull)
    if activity == "manufacturing":
        b.me_multiplier, b.te_multiplier = hull["me"], hull["te"]
        b.cost_multiplier = hull["cost"]
    elif activity == "reaction":
        b.te_multiplier, b.cost_multiplier = hull["reaction_te"], hull["reaction_cost"]
    for rig in facility.rigs:
        if not rig_applies(sde, rig, product_type_id, activity):
            continue
        rb = _rig_bonuses(sde, rig, sec)
        b.me_multiplier *= 1 - rb["me"] / 100
        b.te_multiplier *= 1 - rb["te"] / 100
        b.cost_multiplier *= 1 - rb["cost"] / 100
        b.applied_rigs.append({"name": rig.name, "me_bonus_pct": round(rb["me"], 4),
                               "te_bonus_pct": round(rb["te"], 4),
                               "security_multiplier": rb["security_multiplier"]})
    return b


def facility_tax(
    sde: SDE, facility: Optional[FacilityProfile], product_type_id: int, activity: str
) -> tuple[str, float]:
    """(tax kind, rate as a fraction) for a job; NPC station tax without a facility."""
    kind = tax_kind(activity, sde.group_name(product_type_id))
    if facility is None:
        return kind, NPC_STATION_TAX
    return kind, facility.tax_for(kind) / 100


def _format_duration(seconds: float) -> str:
    s = int(round(seconds))
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{d}d {h:02d}:{m:02d}:{s:02d}" if d else f"{h:02d}:{m:02d}:{s:02d}"


def calculate_job(
    sde: SDE,
    type_id: int,
    runs: int = 1,
    me: int = 0,
    te: int = 0,
    facility: Optional[FacilityProfile] = None,
    skills: Optional[Skills] = None,
    cost_index: Optional[float] = None,
    adjusted_prices: Optional[dict[int, float]] = None,
    alpha_clone: bool = False,
    material_prices: Optional[dict[int, float]] = None,
    product_price: Optional[float] = None,
) -> dict[str, Any]:
    """Compute materials, time and (optionally) cost/profit of a job.

    ``type_id`` may be the blueprint or the product. Manufacturing and
    reactions are supported. Prices are per unit.
    """
    if runs < 1:
        raise ValueError("runs must be >= 1")
    bp = sde.get_blueprint(type_id)
    if bp is None or bp["activity"] is None:
        raise ValueError(f"No manufacturing/reaction blueprint found for type {type_id}")
    activity = bp["activity"]
    act = bp["activities"][activity]
    product_id = bp["product_type_id"]
    product_qty = int(act["products"][0]["quantity"])
    skills = skills or Skills()
    if activity == "reaction":
        me, te = 0, 0

    bonuses = resolve_facility_bonuses(sde, facility, product_id, activity)
    me_mult = (1 - me / 100) * bonuses.me_multiplier

    materials = []
    eiv = 0.0
    for m in act.get("materials", []):
        mid, base = int(m["typeID"]), int(m["quantity"])
        qty = material_quantity(base, runs, me_mult)
        row: dict[str, Any] = {
            "type_id": mid, "name": sde.type_name(mid),
            "base_per_run": base, "quantity": qty,
        }
        if adjusted_prices is not None:
            adj = adjusted_prices.get(mid, 0.0)
            eiv += base * runs * adj
        if material_prices is not None:
            unit = material_prices.get(mid)
            row["unit_price"] = unit
            row["total_price"] = None if unit is None else round(unit * qty, 2)
        materials.append(row)

    if activity == "manufacturing":
        skill_mult = (1 - 0.04 * skills.industry) * (1 - 0.03 * skills.advanced_industry)
    else:
        skill_mult = 1 - 0.04 * skills.reactions
    time_mult = (1 - te / 100) * bonuses.te_multiplier * skill_mult
    seconds = float(act.get("time", 0)) * runs * time_mult

    result: dict[str, Any] = {
        "activity": activity,
        "blueprint": {"type_id": bp["blueprint_type_id"], "name": sde.type_name(bp["blueprint_type_id"])},
        "product": {"type_id": product_id, "name": sde.type_name(product_id),
                    "quantity": product_qty * runs},
        "runs": runs, "me": me, "te": te,
        "facility": facility.name if facility else None,
        "security_class": bonuses.security_class if facility else None,
        "modifiers": {
            "material_multiplier": round(me_mult, 6),
            "time_multiplier": round(time_mult, 6),
            "hull": bonuses.hull,
            "rigs_applied": bonuses.applied_rigs,
            "skills": {"industry": skills.industry, "advanced_industry": skills.advanced_industry,
                       "reactions": skills.reactions},
        },
        "materials": materials,
        "time_seconds": round(seconds),
        "time": _format_duration(seconds),
    }

    kind, _ = facility_tax(sde, facility, product_id, activity)
    if kind == "supercapital_manufacturing" and not (facility and facility.supercapital_yard):
        result["warnings"] = [
            "Supercarriers and titans can only be built in a system with the supercapital "
            "construction upgrade: use a facility profile marked supercapital_yard."]

    if adjusted_prices is not None and cost_index is not None:
        kind, tax_rate = facility_tax(sde, facility, product_id, activity)
        gross = eiv * cost_index * bonuses.cost_multiplier
        tax = eiv * tax_rate
        scc = eiv * SCC_SURCHARGE
        alpha = eiv * ALPHA_CLONE_TAX if alpha_clone else 0.0
        result["job_cost"] = {
            "estimated_item_value": round(eiv, 2),
            "system_cost_index": cost_index,
            "structure_cost_multiplier": round(bonuses.cost_multiplier, 6),
            "gross_cost": round(gross, 2),
            "facility_tax": round(tax, 2),
            "facility_tax_rate_pct": round(tax_rate * 100, 6),
            "facility_tax_kind": kind,
            "scc_surcharge": round(scc, 2),
            "alpha_clone_tax": round(alpha, 2),
            "total": round(gross + tax + scc + alpha, 2),
        }

    if material_prices is not None:
        missing = [r["name"] for r in materials if r.get("unit_price") is None]
        mat_cost = sum(r["total_price"] or 0.0 for r in materials)
        summary: dict[str, Any] = {"material_cost": round(mat_cost, 2)}
        if missing:
            summary["missing_prices"] = missing
        job_cost = result.get("job_cost", {}).get("total", 0.0)
        summary["total_cost"] = round(mat_cost + job_cost, 2)
        units = product_qty * runs
        summary["cost_per_unit"] = round(summary["total_cost"] / units, 2)
        if product_price is not None:
            revenue = product_price * units
            profit = revenue - summary["total_cost"]
            summary.update({
                "product_unit_price": product_price,
                "revenue": round(revenue, 2),
                "profit": round(profit, 2),
                "margin_pct": round(profit / revenue * 100, 2) if revenue else None,
            })
        result["economics"] = summary

    return result
