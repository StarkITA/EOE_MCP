"""Blueprint ME research: time, cost and material savings level by level.

Formulas (EVE University wiki, "Research"):
- Duration to reach level n from 0 = LEVEL_DURATION[n] x rank. The SDE's
  research_material time is the level-1 duration, so rank = time / 105 and a
  single step n-1 -> n takes (LEVEL_DURATION[n] - LEVEL_DURATION[n-1]) x rank.
- Skills: Metallurgy -5%/level (ME research), Advanced Industry -3%/level.
- Engineering complexes apply their hull time/cost bonus to science jobs;
  research rigs (Laboratory Optimization, ME Research ...) add theirs.
- Job cost of one step = process value x (cost index x structure/rig cost
  bonus + facility tax + SCC 4%), with process value =
  step duration units x 0.02 / 105 x EIV (sum of materials x adjusted price).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from eve_esi.facilities import STRUCTURE_TYPES, FacilityProfile
from eve_esi.industry_calc import SCC_SURCHARGE, _rig_bonuses, material_quantity
from eve_esi.sde import SDE

from dashboard.i18n import t

LEVEL_DURATION = [0, 105, 250, 595, 1414, 3360, 8000, 19000, 45255, 107700, 256000]
MAX_ME = 10
SCIENCE_HULLS = {"raitaru", "azbel", "sotiyo"}

DEFAULT_RUNS = 100
DEFAULT_MIN_ISK_HOUR = 1_000_000.0


@dataclass
class ResearchSettings:
    expected_runs: int = DEFAULT_RUNS          # runs you expect to build in total
    batch_runs: int = 0                        # runs per job (0 = all expected runs in one job)
    min_isk_per_hour: float = DEFAULT_MIN_ISK_HOUR
    metallurgy: int = 5
    advanced_industry: int = 5


@dataclass
class Level:
    level: int
    seconds: float
    cost: float
    savings_per_run: float
    savings_total: float
    net: float
    payback_runs: Optional[float]
    isk_per_hour: float
    worth: bool
    cumulative_seconds: float = 0.0
    cumulative_net: float = 0.0


@dataclass
class Analysis:
    blueprint_type_id: int
    product_type_id: int
    current_me: int
    rank: float
    eiv: float
    levels: list[Level] = field(default_factory=list)
    recommended: int = 0
    reason: str = ""
    research_facility: Optional[str] = None
    manufacturing_facility: Optional[str] = None
    time_multiplier: float = 1.0
    cost_multiplier: float = 1.0
    error: Optional[str] = None


def _research_rig_applies(name: str) -> bool:
    n = name.lower()
    return "laboratory" in n or ("me research" in n) or ("material efficiency research" in n)


def _guess_research_rig(name: str) -> dict[str, float]:
    n = name.lower()
    t2 = bool(re.search(r"\bii\s*$", n))
    te, cost = (24.0, 12.0) if t2 else (20.0, 10.0)
    if "laboratory optimization" in n:
        return {"te": te, "cost": cost}
    if "accelerator" in n:
        return {"te": te}
    if "cost optimization" in n:
        return {"cost": cost}
    return {}


def research_multipliers(sde: Optional[SDE], facility: Optional[FacilityProfile],
                         settings: ResearchSettings) -> tuple[float, float]:
    """(time multiplier, job cost multiplier) for ME research in a facility."""
    time_mult = (1 - 0.05 * settings.metallurgy) * (1 - 0.03 * settings.advanced_industry)
    cost_mult = 1.0
    if facility is None:
        return time_mult, cost_mult
    if facility.structure_type in SCIENCE_HULLS:
        spec = STRUCTURE_TYPES[facility.structure_type]
        time_mult *= spec["te"]
        cost_mult *= spec["cost"]
    for rig in facility.rigs:
        if rig.activity != "research" or not _research_rig_applies(rig.name):
            continue
        rb = _rig_bonuses(sde, rig, facility.security_class)
        te, cost = rb["te"], rb["cost"]
        if not te and not cost:  # no dogma and the generic guess missed it
            g = _guess_research_rig(rig.name)
            te = g.get("te", 0.0) * rb["security_multiplier"]
            cost = g.get("cost", 0.0) * rb["security_multiplier"]
        time_mult *= 1 - te / 100
        cost_mult *= 1 - cost / 100
    return time_mult, cost_mult


def _facility_me(facility: Optional[FacilityProfile]) -> float:
    if facility is None:
        return 1.0
    return STRUCTURE_TYPES[facility.structure_type]["me"]


def analyse_me(sde: SDE, blueprint_type_id: int, current_me: int, *,
               prices: dict[int, float], adjusted: dict[int, float],
               research_facility: Optional[FacilityProfile] = None,
               research_cost_index: float = 0.0,
               manufacturing_facility: Optional[FacilityProfile] = None,
               settings: Optional[ResearchSettings] = None) -> Analysis:
    """Level-by-level value of researching ME from current_me up to 10.

    Savings use the manufacturing facility's hull ME only (rig ME bonuses
    multiply every level alike and are ignored for simplicity), with the
    per-job rounding of the batch size. A level is worth it when its savings
    over the expected runs exceed its job cost and its net gain per hour of
    research reaches the minimum.
    """
    settings = settings or ResearchSettings()
    bp = sde.get_blueprint(blueprint_type_id)
    if bp is None or bp["activity"] != "manufacturing":
        a = Analysis(blueprint_type_id, 0, current_me, 0, 0)
        a.error = t("Non è un blueprint di manufacture.")
        return a
    acts = bp["activities"]
    materials = acts["manufacturing"].get("materials", [])
    base_time = float(acts.get("research_material", {}).get("time") or 0)
    if not base_time:
        # Rank fallback: research time is about the manufacturing time.
        base_time = float(acts["manufacturing"].get("time") or 0) or 105.0
    rank = base_time / 105
    eiv = sum(adjusted.get(int(m["typeID"]), 0.0) * int(m["quantity"]) for m in materials)
    time_mult, cost_mult = research_multipliers(sde, research_facility, settings)
    tax = research_facility.tax_for("manufacturing") / 100 if research_facility else 0.0
    fme = _facility_me(manufacturing_facility)

    runs = max(1, settings.expected_runs)
    batch = settings.batch_runs if 0 < settings.batch_runs <= runs else runs
    jobs, rest = divmod(runs, batch)

    def material_cost(me: int) -> float:
        mult = (1 - me / 100) * fme
        total = 0.0
        for m in materials:
            q = int(m["quantity"])
            qty = jobs * material_quantity(q, batch, mult)
            if rest:
                qty += material_quantity(q, rest, mult)
            total += qty * prices.get(int(m["typeID"]), 0.0)
        return total

    a = Analysis(blueprint_type_id, bp["product_type_id"], current_me, rank, eiv,
                 research_facility=research_facility.name if research_facility else None,
                 manufacturing_facility=manufacturing_facility.name if manufacturing_facility else None,
                 time_multiplier=time_mult, cost_multiplier=cost_mult)
    a.recommended = current_me
    prev_cost = material_cost(current_me)
    cum_s = cum_net = 0.0
    still_worth = True
    for lvl in range(current_me + 1, MAX_ME + 1):
        units = LEVEL_DURATION[lvl] - LEVEL_DURATION[lvl - 1]
        seconds = units * rank * time_mult
        process_value = units * 0.02 / 105 * eiv
        cost = process_value * (research_cost_index * cost_mult + tax + SCC_SURCHARGE)
        mc = material_cost(lvl)
        saved = prev_cost - mc
        prev_cost = mc
        net = saved - cost
        hours = seconds / 3600
        per_run = saved / runs
        level = Level(
            level=lvl, seconds=seconds, cost=cost, savings_per_run=per_run,
            savings_total=saved, net=net,
            payback_runs=(cost / per_run) if per_run > 0 else None,
            isk_per_hour=net / hours if hours else 0.0,
            worth=net > 0 and (net / hours if hours else 0.0) >= settings.min_isk_per_hour)
        cum_s += seconds
        cum_net += net
        level.cumulative_seconds, level.cumulative_net = cum_s, cum_net
        a.levels.append(level)
        if still_worth and level.worth:
            a.recommended = lvl
        else:
            still_worth = False

    if current_me >= MAX_ME:
        a.recommended, a.reason = MAX_ME, t("Già al massimo.")
    elif a.recommended == current_me:
        first = a.levels[0]
        a.reason = (t("Già alla ME conveniente: il prossimo livello non si ripaga su {runs} run",
                      runs=runs) if first.net <= 0 else
                    t("Già alla ME conveniente: il prossimo livello rende meno del minimo ISK/ora"))
    else:
        a.reason = t("Conviene arrivare a ME {me}", me=a.recommended)
    return a
