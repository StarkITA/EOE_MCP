"""Rig bonuses checked against the values of a reference industry tool for the
5LJ-MD structures (null-sec). Dogma rows in the fixtures mirror the SDE layout."""
from __future__ import annotations

import pytest

from eve_esi.facilities import FacilityProfile, RigProfile, rig_activity
from eve_esi.industry_calc import calculate_job, describe_rig

NULL = "nullsec"


def rig(sde, type_id):
    name = sde.type_name(type_id)
    return RigProfile(name=name, type_id=type_id, activity=rig_activity(name))


@pytest.mark.parametrize("type_id,me,te,cost", [
    (37183, 0.0, 42.0, 21.0),    # XL-Set Laboratory Optimization I
    (37180, 4.2, 42.0, 0.0),     # XL-Set Ship Manufacturing Efficiency I
    (43704, 4.2, 42.0, 0.0),     # XL-Set Structure and Component Manufacturing Efficiency I
    (46497, 2.64, 26.4, 0.0),    # L-Set Reactor Efficiency II (null-sec multiplier 1.1)
])
def test_nullsec_rig_values(sde, type_id, me, te, cost):
    d = describe_rig(sde, rig(sde, type_id), NULL)
    assert (d["me_bonus_pct"], d["te_bonus_pct"], d["cost_bonus_pct"]) == pytest.approx((me, te, cost))
    assert d["bonus_source"] == "sde_dogma"


def test_reprocessing_rig_has_no_industry_effect(sde):
    d = describe_rig(sde, rig(sde, 46639), NULL)
    assert d["activity"] == "reprocessing"
    assert (d["me_bonus_pct"], d["te_bonus_pct"]) == (0.0, 0.0)


@pytest.fixture
def sotiyo(sde):
    return FacilityProfile(name="5LJ Sotiyo", structure_type="sotiyo", solar_system_id=30004345,
                           security_status=-0.2, tax_rate=1.0,
                           rigs=[rig(sde, 37183), rig(sde, 37180), rig(sde, 43704)])


def test_sotiyo_ship_job_uses_only_ship_rig(sde, sotiyo):
    r = calculate_job(sde, 587, facility=sotiyo)
    applied = [x["name"] for x in r["modifiers"]["rigs_applied"]]
    assert applied == ["Standup XL-Set Ship Manufacturing Efficiency I"]
    assert r["modifiers"]["material_multiplier"] == pytest.approx(0.99 * (1 - 0.042))


def test_sotiyo_component_job_uses_component_rig(sde, sotiyo):
    r = calculate_job(sde, 11399, facility=sotiyo)
    applied = [x["name"] for x in r["modifiers"]["rigs_applied"]]
    assert applied == ["Standup XL-Set Structure and Component Manufacturing Efficiency I"]


def test_tatara_reaction(sde):
    tatara = FacilityProfile(name="5LJ Tatara", structure_type="tatara", solar_system_id=30004345,
                             security_status=-0.2, rigs=[rig(sde, 46497), rig(sde, 46639)])
    r = calculate_job(sde, 16679, runs=1, facility=tatara, skills=None)
    assert [x["name"] for x in r["modifiers"]["rigs_applied"]] == ["Standup L-Set Reactor Efficiency II"]
    assert r["modifiers"]["material_multiplier"] == pytest.approx(1 - 0.0264)
    # hull 25% x rig 26.4% (skills at 5: Reactions -20%)
    assert r["modifiers"]["time_multiplier"] == pytest.approx(0.75 * (1 - 0.264) * 0.8)


def test_values_without_dogma_fall_back_to_name(sde):
    for type_id, expected in [(37180, (4.2, 42.0, 0.0)), (46497, (2.64, 26.4, 0.0)),
                              (37183, (0.0, 42.0, 21.0))]:
        name = sde.type_name(type_id)
        d = describe_rig(None, RigProfile(name=name, activity=rig_activity(name)), NULL)
        assert (d["me_bonus_pct"], d["te_bonus_pct"], d["cost_bonus_pct"]) == pytest.approx(expected)
        assert d["bonus_source"] == "rig_name"
