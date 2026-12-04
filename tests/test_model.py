"""Adjustable model: wind-to-water bridge, CADENCE hazard reuse, prices, metrics, scenarios.

Tests that read the large GEV/climate/Box datasets run only with CADENCE_DATA_TESTS=1.
"""
import json
import os
import random
from pathlib import Path

import numpy as np
import polars as pl
import pytest
from pydantic import ValidationError

from cadence_lifecycle.hazard import cadence_rp_nodes
from cadence_lifecycle.metrics import decision_metrics
from cadence_lifecycle.model import annual_roof_state, asset_exposure, build_options, price_factors
from cadence_lifecycle.prices import conversion_factor
from cadence_lifecycle.scenario import ROOT, ScenarioConfig, load_scenario
from cadence_lifecycle.wind_water import (conditional_state_losses, damage_state_openings,
                                          expected_node_losses, state_probabilities, water_parameters)

EXAMPLE = ROOT / "config/scenarios/durham_example.json"
CADENCE = ROOT.parent / "CADENCE"
DATA_TESTS = os.environ.get("CADENCE_DATA_TESTS") == "1"


def scenario(**changes):
    data = json.loads(EXAMPLE.read_text())
    data.update(changes)
    return ScenarioConfig.model_validate(data)


def exposure_row(**changes):
    row = dict(asset_id="a", roof_area_sqft=2000.0, footprint_sqft=1800.0, base_dollar_year=2026,
               ceiling_value_real=20000.0, partitions_value_real=30000.0, floor_value_real=20000.0,
               cabinets_value_real=10000.0, electrical_value_real=8000.0, contents_value_real=120000.0)
    return pl.DataFrame([row | changes])


def test_rp_node_masses_match_cadence_trapezoid_formula():
    nodes = cadence_rp_nodes()
    assert nodes["probability_mass"].sum() == pytest.approx(1.0, abs=1e-15)
    rng = random.Random(1)
    for _ in range(20):
        d = sorted(rng.random() for _ in range(6))
        aep = [1 / p for p in (10, 25, 50, 100, 200, 500)]
        expected = (1 - aep[0]) * d[0] / 2 + sum((aep[i] - aep[i + 1]) * (d[i] + d[i + 1]) / 2 for i in range(5)) \
            + aep[-1] * (d[-1] + 1) / 2
        values = [0.0, *d, 1.0]
        assert float(np.dot(nodes["probability_mass"].to_numpy(), values)) == pytest.approx(expected, abs=1e-15)


@pytest.mark.skipif(not (CADENCE / "src/cadence/vulnerability/expected_damage.py").is_file(), reason="CADENCE absent")
def test_rp_node_masses_equal_cadence_integrate_damage_matrix_via_bridge():
    from cadence_lifecycle.upstream import cadence_integrate_damage_matrix
    rng = np.random.default_rng(7)
    damages = np.sort(rng.random((10, 6)), axis=1)
    cadence = cadence_integrate_damage_matrix(CADENCE, damages.tolist())
    masses = cadence_rp_nodes()["probability_mass"].to_numpy()
    ours = [float(masses @ np.r_[0.0, row, 1.0]) for row in damages]
    assert ours == pytest.approx(cadence, abs=1e-14)


def test_damage_state_openings_follow_hazus_table():
    ds = damage_state_openings(2000.0).sort("damage_state")
    assert ds["cover_loss_fraction"].to_list() == [0.0, 0.085, 0.325, 0.75, 1.0]
    deck = ds["deck_breach_fraction"].to_list()
    assert deck[0] == deck[1] == 0.0
    assert deck[2] == pytest.approx(2 * 32 / 2000)                 # 2 of 1-3 panels
    assert deck[3] == pytest.approx((3 * 32 / 2000 + 0.25) / 2)    # 3 panels .. 25%
    assert deck[4] == pytest.approx(0.625)                         # >25%


def test_capacities_give_full_interior_loss_at_quarter_inch():
    params = water_parameters(scenario().water)
    total = sum(getattr(params, f"{c}_capacity_l_per_m2") for c in ("ceiling", "partitions", "contents", "floor"))
    assert total == pytest.approx(6.35)
    assert params.ceiling_capacity_l_per_m2 / params.partitions_capacity_l_per_m2 == pytest.approx(0.5 / 0.3)


def test_conditional_losses_monotonic_and_contents_follow_interior():
    params = water_parameters(scenario().water)
    losses = conditional_state_losses(exposure_row(), params, [5.0, 25.0, 200.0]).sort("admitted_rain_mm", "damage_state")
    for _, group in losses.group_by("admitted_rain_mm"):
        g = group.sort("damage_state")
        assert g["interior_loss_real"][0] == g["contents_loss_real"][0] == 0.0
        assert all(np.diff(g["interior_loss_real"].to_numpy()) >= 0)
        assert all(np.diff(g["contents_loss_real"].to_numpy()) >= 0)
        # Contents are wetted only after interior reservoirs overflow.
        assert all(r["interior_loss_ratio"] > 0 for r in g.iter_rows(named=True) if r["contents_loss_real"] > 0)
    big = losses.filter((pl.col("admitted_rain_mm") == 200.0) & (pl.col("damage_state") == 4)).row(0, named=True)
    assert big["interior_loss_ratio"] == pytest.approx(1.0)
    assert big["contents_damage_ratio"] == pytest.approx(1.0)


def test_state_probabilities_and_expected_node_losses():
    nodes = pl.DataFrame({"asset_id": ["a", "a"], "damage_slight": [0.0, 0.9], "damage_moderate": [0.0, 0.5],
                          "damage_severe": [0.0, 0.2], "damage_total": [0.0, 0.1]})
    p = state_probabilities(nodes)
    assert p.select(pl.sum_horizontal(*[f"p_ds{k}" for k in range(5)])).to_series().to_list() == pytest.approx([1, 1])
    states = pl.DataFrame({"asset_id": ["a"] * 5, "damage_state": list(range(5)),
                           "interior_loss_real": [0.0, 10.0, 20.0, 30.0, 40.0], "contents_loss_real": [0.0, 0.0, 0.0, 5.0, 50.0]})
    out = expected_node_losses(nodes, states)
    assert out["interior_loss_real"].to_list() == pytest.approx([0, .4 * 10 + .3 * 20 + .1 * 30 + .1 * 40])
    assert out["contents_loss_real"].to_list() == pytest.approx([0, .1 * 5 + .1 * 50])


def test_cpi_conversion_uses_published_bls_values():
    f = conversion_factor(2024, 2026)
    months = pl.read_csv(ROOT / "config/reference/cpi_u_CUUR0000SA0.csv").filter(
        (pl.col("year") == 2026) & (pl.col("period") != "M13"))["index_value"].mean()
    assert f["factor"] == pytest.approx(months / 313.689)
    assert "partial year" in f["method"]
    assert conversion_factor(2026, 2026)["factor"] == 1.0


def test_options_state_and_exposure_follow_portfolio_conventions():
    s = scenario()
    factors = price_factors(s)
    options = build_options(s, factors)
    assert set(options["option_id"]) == {"BASELINE_CURRENT", "NEW_ASPHALT", "NEW_METAL", "NEW_TILE"}
    base = options.filter(pl.col("option_id") == "BASELINE_CURRENT").row(0, named=True)
    assert base["initial_rul_years"] == 28 - 12 and base["material_id"] == "Architectural Asphalt Shingles"
    state = annual_roof_state(options, 25)
    b = state.filter(pl.col("option_id") == "BASELINE_CURRENT").sort("offset")
    assert b["chronological_age"][0] == 12 and b["lookup_roof_age"][0] == 13
    assert b["chronological_age"][16] == 0 and b["lookup_roof_age"][16] == 1   # in-kind burnout at start of 2042
    m = state.filter(pl.col("option_id") == "NEW_METAL").sort("offset")
    assert m["current_official_material_id"].unique().to_list() == ["OFFICIAL_METAL"]
    assert m["lookup_roof_age"].to_list() == list(range(1, 26))
    e = asset_exposure(s, factors).row(0, named=True)
    assert e["building_value_real"] == pytest.approx(1800 * 128.20 * factors[2022]["factor"])
    assert e["contents_value_real"] == pytest.approx(0.5 * e["building_value_real"])
    assert e["ceiling_value_real"] + e["partitions_value_real"] + e["floor_value_real"] == pytest.approx(
        0.32 * e["building_value_real"])


def test_scenario_validation_rejects_ambiguous_configs():
    data = json.loads(EXAMPLE.read_text())
    bad_zone = json.loads(EXAMPLE.read_text())
    bad_zone["assets"][0]["climate_zone"] = "9Z"
    with pytest.raises(ValidationError):
        ScenarioConfig.model_validate(bad_zone)
    dup = json.loads(EXAMPLE.read_text())
    dup["assets"].append(dup["assets"][0])
    with pytest.raises(ValidationError):
        ScenarioConfig.model_validate(dup)
    fips = json.loads(EXAMPLE.read_text())
    fips["assets"][0]["county_fips"] = "3763"
    with pytest.raises(ValidationError):
        ScenarioConfig.model_validate(fips)
    data["baseline_option_id"] = "NEW_METAL"
    with pytest.raises(ValidationError):
        ScenarioConfig.model_validate(data)


def test_bcr_and_payback():
    keys = dict(asset_id="a", decision_year=2026)
    contributions = pl.DataFrame([
        {**keys, "option_id": "B", "component": "replacement", "npv_contribution_real": 0.0},
        {**keys, "option_id": "B", "component": "interior_loss", "npv_contribution_real": 0.0},
        {**keys, "option_id": "U", "component": "replacement", "npv_contribution_real": -100.0},
        {**keys, "option_id": "U", "component": "interior_loss", "npv_contribution_real": 150.0}])
    cash = pl.DataFrame([{**keys, "option_id": o, "offset": t, "discounted_real": v}
                         for o, values in {"B": [0, 60, 60, 60], "U": [100, 10, 10, 10]}.items()
                         for t, v in enumerate(values)])
    m = decision_metrics(contributions, cash, "B").filter(pl.col("option_id") == "U").row(0, named=True)
    assert m["benefit_cost_ratio"] == pytest.approx(1.5)
    assert m["discounted_payback_year"] == 2028      # cumulative -100, -50, 0 -> pays back in offset 2


@pytest.mark.skipif(not DATA_TESTS, reason="set CADENCE_DATA_TESTS=1 to read GEV/climate/Box data")
def test_durham_example_end_to_end_reconciles():
    from cadence_lifecycle.analysis import validate_exchange_tables
    from cadence_lifecycle.model import run_model
    tables, _, _ = run_model(load_scenario(EXAMPLE))
    validate_exchange_tables(tables)
    fit = tables["water_calibration"]
    assert fit["r_squared"][0] > 0.95
    c = tables["npv_contributions"]
    for component in ("interior_loss", "contents_loss", "downtime", "disposal", "building_loss"):
        assert c.filter((pl.col("component") == component) & (pl.col("option_id") == "BASELINE_CURRENT"))[
            "option_pv_real"][0] > 0


@pytest.mark.skipif(not (DATA_TESTS and (CADENCE / "src/cadence/reference_data/fragility.py").is_file()),
                    reason="set CADENCE_DATA_TESTS=1 to read Box fragility data")
def test_curve_reader_matches_cadence_loader_where_cadence_runs():
    import importlib.util, sys, types
    from cadence_lifecycle.hazard import hazus_curves
    root = load_scenario(EXAMPLE).data_paths.resolved()["fragility_root"]
    for package in ("cadence", "cadence.reference_data"):
        module = types.ModuleType(package)
        module.__path__ = [str(CADENCE / "src" / package.replace(".", "/"))]
        sys.modules.setdefault(package, module)
    spec = importlib.util.spec_from_file_location("cadence.reference_data.fragility",
                                                  CADENCE / "src/cadence/reference_data/fragility.py")
    fragility = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fragility)
    cadence = fragility.load_terrain_averaged_curve(root, "4A", 12, "OFFICIAL_ASPHALT", 3)
    ours = hazus_curves(root, "4A", 12, "WSF1", 3).filter(pl.col("damage_type") == "building_loss")
    assert ours["wind_speed_mph"].to_list() == cadence["wind_speed_mph"].to_list()
    assert ours["value"].to_list() == pytest.approx(cadence["building_loss_ratio"].to_list(), abs=1e-15)
