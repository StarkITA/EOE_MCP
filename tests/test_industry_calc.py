from __future__ import annotations

import pytest

from eve_esi.facilities import FacilityProfile, RigProfile
from eve_esi.industry_calc import Skills, calculate_job, material_quantity

ME_RIG = "Standup M-Set Basic Small Ship Manufacturing Material Efficiency I"
TE_RIG = "Standup M-Set Basic Small Ship Manufacturing Time Efficiency I"


@pytest.fixture
def raitaru_lowsec() -> FacilityProfile:
    return FacilityProfile(
        name="Raitaru", structure_type="raitaru", solar_system_id=30002053,
        security_status=0.3, tax_rate=1.0,
        rigs=[RigProfile(name=ME_RIG, type_id=43920), RigProfile(name=TE_RIG, type_id=43921)],
    )


def test_material_quantity_rounding_and_minimum():
    assert material_quantity(32000, 10, 0.857142) == 274286
    assert material_quantity(1, 10, 0.5) == 10   # at least one per run
    assert material_quantity(100, 1, 0.9) == 90
    # rounding to 2 decimals before ceil avoids float noise: 100 * 0.9 * 10 = 900.0000001
    assert material_quantity(100, 10, 0.9000000001) == 900
    assert material_quantity(0, 10, 0.9) == 0


def test_npc_station_no_bonuses(sde):
    r = calculate_job(sde, 587, runs=1, me=0, te=0, skills=Skills(0, 0, 0))
    assert [m["quantity"] for m in r["materials"]] == [32000, 6000, 1]
    assert r["time_seconds"] == 6000
    assert r["product"] == {"type_id": 587, "name": "Rifter", "quantity": 1}


def test_raitaru_lowsec_with_rigs(sde, raitaru_lowsec):
    r = calculate_job(sde, 691, runs=10, me=10, te=20, facility=raitaru_lowsec,
                      skills=Skills(5, 5, 5))
    # 0.9 * 0.99 * (1 - 0.02 * 1.9)
    assert r["modifiers"]["material_multiplier"] == pytest.approx(0.857142, abs=1e-6)
    assert [m["quantity"] for m in r["materials"]] == [274286, 51429, 10]
    # 6000 * 10 * 0.8 * 0.85 * (1 - 0.20 * 1.9) * 0.8 * 0.85
    assert r["time_seconds"] == 17201
    assert len(r["modifiers"]["rigs_applied"]) == 2
    assert r["security_class"] == "lowsec"


def test_rigs_without_dogma_use_name_guess(sde):
    fac = FacilityProfile(name="x", structure_type="raitaru", solar_system_id=30000142,
                          security_status=0.9, rigs=[RigProfile(name=ME_RIG)])
    r = calculate_job(sde, 587, runs=1, facility=fac)
    assert r["modifiers"]["material_multiplier"] == pytest.approx(0.99 * 0.98)


def test_basic_rig_does_not_apply_to_t2_or_drones(sde, raitaru_lowsec):
    wolf = calculate_job(sde, 11371, facility=raitaru_lowsec)
    drone = calculate_job(sde, 2185, facility=raitaru_lowsec)
    assert wolf["modifiers"]["rigs_applied"] == []
    assert drone["modifiers"]["rigs_applied"] == []
    assert wolf["modifiers"]["material_multiplier"] == pytest.approx(0.99)


def test_explicit_rig_applicability_overrides_name(sde):
    fac = FacilityProfile(name="x", structure_type="raitaru", solar_system_id=30000142,
                          rigs=[RigProfile(name="custom", me_bonus=2.0, categories=["Drone"])])
    assert calculate_job(sde, 2185, facility=fac)["modifiers"]["rigs_applied"]
    assert not calculate_job(sde, 587, facility=fac)["modifiers"]["rigs_applied"]


def test_job_cost(sde, raitaru_lowsec):
    prices = {34: 4.0, 35: 10.0, 36: 50.0}
    r = calculate_job(sde, 587, runs=10, me=10, te=20, facility=raitaru_lowsec,
                      cost_index=0.05, adjusted_prices=prices)
    c = r["job_cost"]
    assert c["estimated_item_value"] == 1_880_500.0
    assert c["gross_cost"] == pytest.approx(91204.25)
    assert c["facility_tax"] == pytest.approx(18805.0)
    assert c["scc_surcharge"] == pytest.approx(75220.0)
    assert c["alpha_clone_tax"] == 0
    assert c["total"] == pytest.approx(185229.25)

    alpha = calculate_job(sde, 587, runs=10, facility=raitaru_lowsec, cost_index=0.05,
                          adjusted_prices=prices, alpha_clone=True)
    assert alpha["job_cost"]["alpha_clone_tax"] == pytest.approx(4701.25)


def test_npc_station_tax_default(sde):
    r = calculate_job(sde, 587, cost_index=0.0, adjusted_prices={34: 4.0, 35: 10.0, 36: 50.0})
    assert r["job_cost"]["facility_tax"] == pytest.approx(188050 * 0.0025, abs=0.01)


def test_economics(sde):
    r = calculate_job(sde, 587, runs=1, material_prices={34: 5.0, 35: 10.0}, product_price=300_000.0)
    e = r["economics"]
    assert e["material_cost"] == 220_000.0
    assert e["missing_prices"] == ["Mexallon"]
    assert e["profit"] == pytest.approx(80_000.0)
    assert e["margin_pct"] == pytest.approx(26.67)


def test_invalid_inputs(sde):
    with pytest.raises(ValueError):
        calculate_job(sde, 34)
    with pytest.raises(ValueError):
        calculate_job(sde, 587, runs=0)


def test_skills_from_esi():
    s = Skills.from_esi({"skills": [{"skill_id": 3380, "active_skill_level": 4}]})
    assert (s.industry, s.advanced_industry, s.reactions) == (4, 0, 0)


def test_tax_kinds_and_per_kind_rates(sde):
    from eve_esi.facilities import tax_kind
    assert tax_kind("manufacturing", "Frigate") == "manufacturing"
    assert tax_kind("manufacturing", "Dreadnought") == "capital_manufacturing"
    assert tax_kind("manufacturing", "Freighter") == "capital_manufacturing"
    assert tax_kind("manufacturing", "Titan") == "supercapital_manufacturing"
    assert tax_kind("reaction", None) == "reaction"

    fac = FacilityProfile(name="x", structure_type="sotiyo", solar_system_id=30004345,
                          security_status=-0.3, tax_rate=1.0,
                          tax_rates={"manufacturing": 2.0, "supercapital_manufacturing": 5.0})
    assert fac.tax_for("manufacturing") == 2.0
    assert fac.tax_for("capital_manufacturing") == 1.0  # falls back to tax_rate
    assert fac.tax_for("reaction") == 1.0
    r = calculate_job(sde, 587, facility=fac, cost_index=0.0,
                      adjusted_prices={34: 4.0, 35: 10.0, 36: 50.0})
    assert r["job_cost"]["facility_tax_kind"] == "manufacturing"
    assert r["job_cost"]["facility_tax_rate_pct"] == 2.0


def test_old_profiles_without_tax_rates_still_load():
    fac = FacilityProfile(name="x", solar_system_id=30000142, tax_rate=0.5)
    assert fac.tax_rates == {} and fac.tax_for("capital_manufacturing") == 0.5
