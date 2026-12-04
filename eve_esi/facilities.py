"""Saved industry facility profiles (structure type, system, rigs, tax).

ESI does not expose the rigs fitted to a structure nor its industry tax, so the
user saves them once as a profile and the calculators reuse it. Profiles are
stored as JSON in ``facilities.json`` (path configurable with
``EVE_FACILITIES_PATH``).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field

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
    "tatara": {"type_id": 35836, "me": 1.0, "te": 1.0, "cost": 1.0},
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


class FacilityProfile(BaseModel):
    """An industry facility saved by the user."""
    name: str
    structure_type: str = "npc_station"
    solar_system_id: int
    solar_system_name: Optional[str] = None
    security_status: float = 1.0
    tax_rate: float = Field(0.25, description="Facility tax in percent (NPC stations: 0.25)")
    rigs: list[RigProfile] = Field(default_factory=list)
    structure_id: Optional[int] = None
    notes: Optional[str] = None

    @property
    def security_class(self) -> str:
        return security_class(self.security_status, self.solar_system_id)


class FacilityStore:
    """JSON file storage for facility profiles, keyed by lower-case name."""

    def __init__(self, path: Path | str = DEFAULT_FACILITIES_PATH):
        self.path = Path(path)

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text())

    def _save(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2))

    def list(self) -> list[FacilityProfile]:
        return [FacilityProfile(**v) for v in self._load().values()]

    def get(self, name: str) -> Optional[FacilityProfile]:
        data = self._load().get(name.strip().lower())
        return FacilityProfile(**data) if data else None

    def save(self, profile: FacilityProfile) -> None:
        if profile.structure_type not in STRUCTURE_TYPES:
            raise ValueError(
                f"Unknown structure_type '{profile.structure_type}'. "
                f"Valid: {', '.join(STRUCTURE_TYPES)}"
            )
        data = self._load()
        data[profile.name.strip().lower()] = profile.model_dump()
        self._save(data)

    def delete(self, name: str) -> bool:
        data = self._load()
        if data.pop(name.strip().lower(), None) is None:
            return False
        self._save(data)
        return True


def guess_rig_bonuses(name: str) -> dict[str, float]:
    """Guess rig bonus percentages from a Standup rig name.

    Engineering rigs: material T1 2.0 / T2 2.4, time T1 20 / T2 24.
    """
    n = name.lower()
    tech2 = bool(re.search(r"\bii\s*$", n))
    out: dict[str, float] = {}
    if "material efficiency" in n:
        out["me_bonus"] = 2.4 if tech2 else 2.0
    if "time efficiency" in n:
        out["te_bonus"] = 24.0 if tech2 else 20.0
    return out


def rig_family(name: str) -> dict[str, Any]:
    """Derive which products a rig applies to from its name.

    Returns {"categories": set[str], "ship_sizes": set[str], "tech": "basic"|"advanced"|None,
             "groups": set[str]}. Best effort: unknown families return empty sets.
    """
    n = name.lower()
    fam: dict[str, Any] = {"categories": set(), "ship_sizes": set(), "tech": None, "groups": set()}
    if "advanced" in n:
        fam["tech"] = "advanced"
    elif "basic" in n:
        fam["tech"] = "basic"
    for size in ("small", "medium", "large"):
        if f"{size} ship" in n:
            fam["ship_sizes"].add(size)
    if "capital ship" in n:
        fam["ship_sizes"].add("capital")
    for key, cats in RIG_CATEGORY_FAMILIES.items():
        if key in n:
            fam["categories"] |= cats
    if "capital component" in n:
        fam["groups"] |= {"Capital Construction Components", "Advanced Capital Construction Components"}
        if fam["tech"] == "basic":
            fam["groups"] = {"Capital Construction Components"}
        elif fam["tech"] == "advanced":
            fam["groups"] = {"Advanced Capital Construction Components"}
    elif "advanced component" in n:
        fam["groups"] |= {"Construction Components", "Hybrid Tech Components"}
    return fam
