from __future__ import annotations

import pytest

from eve_esi.facilities import (
    FacilityProfile,
    FacilityStore,
    RigProfile,
    guess_rig_bonuses,
    rig_family,
    security_class,
)


@pytest.mark.parametrize("sec,expected", [
    (1.0, "highsec"), (0.45, "highsec"), (0.44, "lowsec"), (0.1, "lowsec"),
    (0.04, "nullsec"), (-0.5, "nullsec"),
])
def test_security_class(sec, expected):
    assert security_class(sec) == expected


def test_wormhole_is_nullsec():
    assert security_class(-1.0, 31000005) == "nullsec"
    assert security_class(0.9, 31000005) == "nullsec"


def test_guess_rig_bonuses():
    assert guess_rig_bonuses("Standup M-Set Equipment Manufacturing Material Efficiency I") == {"me_bonus": 2.0}
    assert guess_rig_bonuses("Standup M-Set Equipment Manufacturing Material Efficiency II") == {"me_bonus": 2.4}
    assert guess_rig_bonuses("Standup L-Set Basic Large Ship Manufacturing Efficiency I") == {}
    assert guess_rig_bonuses("Standup M-Set Ammunition Manufacturing Time Efficiency II") == {"te_bonus": 24.0}


def test_rig_family():
    fam = rig_family("Standup M-Set Advanced Medium Ship Manufacturing Material Efficiency I")
    assert fam["tech"] == "advanced" and fam["ship_sizes"] == {"medium"}
    assert "Drone" in rig_family("Standup M-Set Drone and Fighter Manufacturing Material Efficiency I")["categories"]


def test_store_roundtrip(tmp_path):
    store = FacilityStore(tmp_path / "facilities.json")
    profile = FacilityProfile(
        name="Home Raitaru", structure_type="raitaru", solar_system_id=30002053,
        security_status=0.3, tax_rate=1.0,
        rigs=[RigProfile(name="Standup M-Set Basic Small Ship Manufacturing Material Efficiency I")],
    )
    store.save(profile)
    loaded = store.get("home raitaru")
    assert loaded == profile
    assert loaded.security_class == "lowsec"
    assert [p.name for p in store.list()] == ["Home Raitaru"]
    assert store.delete("Home Raitaru") is True
    assert store.get("Home Raitaru") is None


def test_store_rejects_unknown_structure(tmp_path):
    store = FacilityStore(tmp_path / "f.json")
    with pytest.raises(ValueError):
        store.save(FacilityProfile(name="x", structure_type="palace", solar_system_id=1))
