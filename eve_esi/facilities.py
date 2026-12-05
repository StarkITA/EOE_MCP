"""Saved industry facility profiles (structure type, system, rigs, tax).

ESI does not expose the rigs fitted to a structure nor its industry tax, so the
user saves them once as a profile and the calculators reuse it. Profiles are
stored per account in ``accounts.db`` (see ``eve_esi.accounts``); an old
``facilities.json`` (``EVE_FACILITIES_PATH``) is imported on first use.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

from eve_esi.accounts import DEFAULT_ACCOUNT_ID, AccountsDB, accounts_db_path

DEFAULT_FACILITIES_PATH = os.environ.get("EVE_FACILITIES_PATH", "facilities.json")

# Structure hull type IDs and their industry role bonuses, used when the SDE
# dogma data is not available. Multipliers: 0.99 = 1% less material, etc.
STRUCTURE_TYPES: dict[str, dict[str, Any]] = {
    "npc_station": {"type_id": None, "me": 1.0, "te": 1.0, "cost": 1.0},
    "astrahus": {"type_id": 35832, "me": 1.0, "te": 1.0, "cost": 1.0},
    "fortizar": {"type_id": 35833, "me": 1.0, "te": 1.0, "cost": 1.0},
    "keepstar": {"type_id": 35834, "me": 1.0, "te": 1.0, "cost": 1.0},
    "raitaru": {"type_id": 35825, "me": 0.99, "te": 0.85, "cost": 0.97},
    "azbel": {"type_id": 35826, "me": 0.99, "te": 0.80, "cost": 0.96},
    "sotiyo": {"type_id": 35827, "me": 0.99, "te": 0.70, "cost": 0.95},
    "athanor": {"type_id": 35835, "me": 1.0, "te": 1.0, "cost": 1.0},
    "tatara": {"type_id": 35836, "me": 1.0, "te": 1.0, "cost": 1.0, "reaction_te": 0.75},
}

# Rig bonus multiplier by security class, used when SDE dogma is unavailable.
DEFAULT_SECURITY_MULTIPLIERS = {"highsec": 1.0, "lowsec": 1.9, "nullsec": 2.1}

# Ship group names by hull size, for the "Small/Medium/Large Ship" rig families.
SHIP_GROUPS_BY_SIZE: dict[str, set[str]] = {
    "small": {
        "Frigate", "Destroyer", "Shuttle", "Corvette", "Assault Frigate", "Covert Ops",
        "Interceptor", "Stealth Bomber", "Electronic Attack Ship", "Logistics Frigate",
        "Expedition Frigate", "Interdictor", "Tactical Destroyer", "Command Destroyer",
        "Prototype Exploration Ship",
    },
    "medium": {
        "Cruiser", "Combat Battlecruiser", "Attack Battlecruiser", "Hauler", "Mining Barge",
        "Exhumer", "Heavy Assault Cruiser", "Logistics", "Force Recon Ship",
        "Combat Recon Ship", "Heavy Interdiction Cruiser", "Strategic Cruiser",
        "Command Ship", "Deep Space Transport", "Blockade Runner", "Flag Cruiser",
    },
    "large": {"Battleship", "Black Ops", "Marauder", "Industrial Command Ship"},
    "capital": {
        "Carrier", "Dreadnought", "Lancer Dreadnought", "Force Auxiliary", "Supercarrier",
        "Titan", "Capital Industrial Ship", "Freighter", "Jump Freighter",
    },
}

# Rig family (from the rig name) -> SDE category names it applies to.
RIG_CATEGORY_FAMILIES: dict[str, set[str]] = {
    "equipment": {"Module", "Implant", "Deployable", "Subsystem"},
    "ammunition": {"Charge"},
    "drone and fighter": {"Drone", "Fighter"},
    "structure": {"Structure", "Structure Module", "Starbase", "Sovereignty Structures"},
}


# Component groups for the XL-Set "Structure and Component" family.
COMPONENT_GROUPS = {
    "Construction Components", "Capital Construction Components",
    "Advanced Capital Construction Components", "Hybrid Tech Components",
    "Structure Components",
}


def security_class(security_status: float, system_id: Optional[int] = None) -> str:
    """Classify a system as highsec/lowsec/nullsec (wormholes count as nullsec)."""
    if system_id is not None and 31_000_000 <= system_id < 32_000_000:
        return "nullsec"
    rounded = round(security_status, 1)
    if rounded >= 0.5:
        return "highsec"
    if rounded > 0.0:
        return "lowsec"
    return "nullsec"


class RigProfile(BaseModel):
    """A rig fitted to a facility.

    Bonuses are percentages before the security multiplier (e.g. 2.0 for a
    T1 material rig). When omitted they are read from the SDE dogma of
    ``type_id`` or guessed from the rig name.
    """
    name: str
    type_id: Optional[int] = None
    me_bonus: Optional[float] = None
    te_bonus: Optional[float] = None
    cost_bonus: Optional[float] = None
    # Explicit applicability; when empty it is derived from the rig name.
    categories: list[str] = Field(default_factory=list)
    groups: list[str] = Field(default_factory=list)
    activity: str = "manufacturing"


# Kinds of facility tax a structure owner can set separately. Missing kinds
# fall back to ``FacilityProfile.tax_rate``.
TAX_KINDS = ("manufacturing", "capital_manufacturing", "supercapital_manufacturing", "reaction")

# Ship groups built under the capital / supercapital manufacturing tax
# (a split of SHIP_GROUPS_BY_SIZE["capital"]).
SUPERCAPITAL_SHIP_GROUPS = {"Supercarrier", "Titan"}
CAPITAL_SHIP_GROUPS = SHIP_GROUPS_BY_SIZE["capital"] - SUPERCAPITAL_SHIP_GROUPS


def tax_kind(activity: str, product_group: Optional[str]) -> str:
    """Which facility tax applies to a job (see TAX_KINDS)."""
    if activity == "reaction":
        return "reaction"
    if product_group in SUPERCAPITAL_SHIP_GROUPS:
        return "supercapital_manufacturing"
    if product_group in CAPITAL_SHIP_GROUPS:
        return "capital_manufacturing"
    return "manufacturing"


class FacilityProfile(BaseModel):
    """An industry facility saved by the user."""
    name: str
    structure_type: str = "npc_station"
    solar_system_id: int
    solar_system_name: Optional[str] = None
    security_status: float = 1.0
    tax_rate: float = Field(0.25, description="Facility tax in percent (NPC stations: 0.25)")
    # Per-kind taxes in percent (keys from TAX_KINDS); missing kinds use tax_rate.
    tax_rates: dict[str, float] = Field(default_factory=dict)
    rigs: list[RigProfile] = Field(default_factory=list)
    structure_id: Optional[int] = None
    notes: Optional[str] = None
    # Supercarriers and titans can only be built in a system with the
    # supercapital construction upgrade: mark the structure(s) there.
    supercapital_yard: bool = False

    @property
    def security_class(self) -> str:
        return security_class(self.security_status, self.solar_system_id)

    def tax_for(self, kind: str) -> float:
        """Facility tax in percent for a tax kind (falls back to tax_rate)."""
        value = self.tax_rates.get(kind)
        return self.tax_rate if value is None else value


class FacilityStore:
    """Facility profiles of one account in accounts.db, keyed by lower-case name.

    ``path`` is the legacy facilities.json (``EVE_FACILITIES_PATH``): if it
    exists it is imported once, and accounts.db is created next to it unless
    ``EVE_ACCOUNTS_DB`` says otherwise.
    """

    def __init__(self, path: Path | str = DEFAULT_FACILITIES_PATH,
                 account_id: int = DEFAULT_ACCOUNT_ID):
        self.path = Path(path)
        self.account_id = account_id
        self.db = AccountsDB(accounts_db_path(self.path))
        if self.path.exists():
            self.db.import_legacy_facilities(self.path, account_id)

    def list(self) -> list[FacilityProfile]:
        return [FacilityProfile(**v) for v in self.db.facilities(self.account_id)]

    def get(self, name: str) -> Optional[FacilityProfile]:
        data = self.db.facility(self.account_id, name.strip().lower())
        return FacilityProfile(**data) if data else None

    def save(self, profile: FacilityProfile) -> None:
        if profile.structure_type not in STRUCTURE_TYPES:
            raise ValueError(
                f"Unknown structure_type '{profile.structure_type}'. "
                f"Valid: {', '.join(STRUCTURE_TYPES)}"
            )
        self.db.save_facility(self.account_id, profile.name.strip().lower(), profile.model_dump())

    def delete(self, name: str) -> bool:
        return self.db.delete_facility(self.account_id, name.strip().lower())


def rig_activity(name: str) -> str:
    """Industry activity a Standup rig affects, from its name.

    manufacturing | reaction | research (ME/TE research, copying, invention) |
    reprocessing | other
    """
    n = name.lower()
    if "reactor" in n or "reaction" in n:
        return "reaction"
    if any(k in n for k in ("laboratory", "invention", "research", "blueprint copy", "copy ")):
        return "research"
    if any(k in n for k in ("reprocessing", "refining", "monitor")):
        return "reprocessing"
    if "manufacturing" in n or "efficiency" in n:
        return "manufacturing"
    return "other"


def guess_rig_bonuses(name: str) -> dict[str, float]:
    """Guess rig bonus percentages (before the security multiplier) from a rig name.

    Used only when the SDE has no dogma for the rig.
      - "... Material Efficiency" M-Set rigs: ME 2.0 / 2.4 (T1 / T2)
      - "... Time Efficiency" M-Set rigs:     TE 20 / 24
      - combined "... Efficiency" L/XL-Set rigs (manufacturing, reactor): both
      - "Laboratory Optimization": TE 20 / 24 and cost 10 / 12
    """
    n = name.lower()
    tech2 = bool(re.search(r"\bii\s*$", n))
    me, te, cost = (2.4, 24.0, 12.0) if tech2 else (2.0, 20.0, 10.0)
    if "material efficiency" in n:
        return {"me_bonus": me}
    if "time efficiency" in n:
        return {"te_bonus": te}
    if "laboratory optimization" in n:
        return {"te_bonus": te, "cost_bonus": cost}
    if "efficiency" in n and rig_activity(name) in ("manufacturing", "reaction"):
        return {"me_bonus": me, "te_bonus": te}
    return {}


def rig_family(name: str) -> dict[str, Any]:
    """Derive which products a rig applies to from its name.

    Returns {"categories": set[str], "ship_sizes": set[str], "tech": "basic"|"advanced"|None,
             "groups": set[str], "all": bool}. ``all`` means every product of the
    rig's activity (e.g. "Reactor Efficiency"). Unknown families return empty sets.
    """
    n = name.lower()
    fam: dict[str, Any] = {"categories": set(), "ship_sizes": set(), "tech": None,
                           "groups": set(), "all": False}
    if "advanced" in n:
        fam["tech"] = "advanced"
    elif "basic" in n:
        fam["tech"] = "basic"

    if rig_activity(name) == "reaction":
        if "composite" in n:
            fam["groups"] |= {"Composite", "Intermediate Materials"}
        elif "hybrid" in n:
            fam["groups"] |= {"Hybrid Polymers"}
        elif "biochemical" in n:
            fam["groups"] |= {"Biochemical Material"}
        else:
            fam["all"] = True
        return fam

    # XL-Set combined families
    if "ship manufacturing" in n and not any(f"{z} ship" in n for z in ("small", "medium", "large", "capital")):
        fam["ship_sizes"] |= set(SHIP_GROUPS_BY_SIZE)
    if "structure and component" in n:
        fam["categories"] |= RIG_CATEGORY_FAMILIES["structure"]
        fam["groups"] |= COMPONENT_GROUPS
    if "equipment and consumable" in n:
        for key in ("equipment", "ammunition", "drone and fighter"):
            fam["categories"] |= RIG_CATEGORY_FAMILIES[key]

    for size in ("small", "medium", "large"):
        if f"{size} ship" in n:
            fam["ship_sizes"].add(size)
    if "capital ship" in n:
        fam["ship_sizes"].add("capital")
    if "structure and component" not in n and "equipment and consumable" not in n:
        for key, cats in RIG_CATEGORY_FAMILIES.items():
            if key in n:
                fam["categories"] |= cats
    if "capital component" in n:
        fam["groups"] |= {"Capital Construction Components"} if fam["tech"] == "basic" else \
            {"Advanced Capital Construction Components"} if fam["tech"] == "advanced" else \
            {"Capital Construction Components", "Advanced Capital Construction Components"}
    elif "advanced component" in n:
        fam["groups"] |= {"Construction Components", "Hybrid Tech Components"}
    return fam
