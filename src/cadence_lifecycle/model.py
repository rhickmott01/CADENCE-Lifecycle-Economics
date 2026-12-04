"""Adjustable lifecycle model: any houses/localities in a scenario JSON.

Flow per asset and roof option (Portfolio scenario IDs, CADENCE conventions):

  scenario JSON -> roof state by year (age, material)
    -> CADENCE GEV gusts x CADENCE climate factors (read-only)
    -> CADENCE annual roof damage ratio  -> roof repair (installed roof cost x ratio)
                                         -> storm-repair debris disposal
    -> HAZUS damage states -> roof opening -> water -> interior -> contents
    -> HAZUS loss-of-use days x HUD county housing rate
    + installed cost, maintenance, replacement disposal
  -> existing NPV engine -> components, BCR, payback -> write-once Parquet run.
"""
import hashlib
from pathlib import Path

import polars as pl

from .analysis import ROOT, AnalysisConfig, evaluate_analysis, publish_analysis
from .cashflows import KEYS, STREAMS
from .consequences import monetize_consequences
from .contracts import ContractViolationError
from .disposal import build_disposal_events, read_source_mass
from .hazard import (GUST_COLUMNS, MATERIAL_PROXY_IDS, annual_hazard_nodes, hazus_curves,
                     interpolate_measures, nearest_wind_cells)
from .metrics import decision_metrics
from .prices import conversion_factor
from .reference import select_housing_rate
from .replacement import project_fixed_eul_events, terminal_residual
from .reporting import COMPONENTS
from .scenario import REFERENCE_DIR, ScenarioConfig
from .upstream import cadence_integrate_damage_matrix, price_disposal, resolve_climate_factors
from .wind_water import (INTERIOR_COMPONENTS, annual_expected, calibrate_admitted_rain,
                         conditional_state_losses, expected_node_losses, water_parameters)

EREF_SOURCE_YEAR = 2024
HAZUS_COST_YEAR = 2022


def price_factors(s: ScenarioConfig) -> dict[int, dict]:
    years = {HAZUS_COST_YEAR, EREF_SOURCE_YEAR, s.housing_source_year} | {o.cost_dollar_year for o in s.options}
    return {y: conversion_factor(y, s.financial.base_dollar_year) for y in sorted(years)}


def build_options(s: ScenarioConfig, factors: dict) -> pl.DataFrame:
    base = s.financial.base_dollar_year
    baseline = next(o for o in s.options if o.option_id == s.baseline_option_id)
    rows = []
    for a in s.assets:
        area = a.house.roof_area_sqft
        in_kind = baseline.installed_cost_per_sqft * area * factors[baseline.cost_dollar_year]["factor"]
        for o in s.options:
            keep = o.timing == "at_burnout"
            material = a.existing_material_id if o.material_id is None else o.material_id
            official = a.existing_official_material_id if o.official_material_id is None else o.official_material_id
            rows.append(dict(
                asset_id=a.asset_id, decision_year=s.financial.decision_year, option_id=o.option_id,
                scenario_id=o.option_id, material_id=material, official_material_id=official,
                existing_material_id=a.existing_material_id,
                existing_official_material_id=a.existing_official_material_id,
                initial_rul_years=(a.existing_eul_years - a.existing_roof_age_years) if keep else 0,
                new_eul_years=a.existing_eul_years if o.new_eul_years is None else o.new_eul_years,
                replacement_cost_real=o.installed_cost_per_sqft * area * factors[o.cost_dollar_year]["factor"],
                maintenance_real=o.maintenance_per_sqft_year * area * factors[o.cost_dollar_year]["factor"],
                roof_area_sqft=area, existing_roof_basis_real=in_kind,
                existing_eul_years=a.existing_eul_years, existing_roof_age_years=a.existing_roof_age_years,
                state_code=a.state_code, county_fips=a.county_fips, base_dollar_year=base,
                cost_source=o.cost_source, source_version=f"{s.scenario_id}:options"))
    return pl.DataFrame(rows)


def annual_roof_state(options: pl.DataFrame, horizon: int) -> pl.DataFrame:
    """Roof on the asset each year; Portfolio rule: lookup age = min(max(age + 1, 1), 30)."""
    events = project_fixed_eul_events(options, horizon).select(KEYS + [pl.col("offset").alias("event_offset")])
    years = options.join(pl.DataFrame({"offset": range(horizon)}), how="cross")
    last = (years.select(KEYS + ["offset"]).join(events, on=KEYS, how="left")
            .filter(pl.col("event_offset").is_not_null() & (pl.col("event_offset") <= pl.col("offset")))
            .group_by(KEYS + ["offset"]).agg(pl.col("event_offset").max()))
    state = years.join(last, on=KEYS + ["offset"], how="left").with_columns(
        (pl.col("decision_year") + pl.col("offset")).alias("year"),
        pl.when(pl.col("event_offset").is_null()).then(pl.col("existing_roof_age_years") + pl.col("offset"))
        .otherwise(pl.col("offset") - pl.col("event_offset")).alias("chronological_age"),
        pl.when(pl.col("event_offset").is_null()).then(pl.col("existing_official_material_id"))
        .otherwise(pl.col("official_material_id")).alias("current_official_material_id"),
        pl.when(pl.col("event_offset").is_null()).then(pl.col("existing_material_id"))
        .otherwise(pl.col("material_id")).alias("current_material_id"),
        pl.when(pl.col("event_offset").is_null()).then(pl.col("existing_roof_basis_real"))
        .otherwise(pl.col("replacement_cost_real")).alias("current_roof_installed_cost_real"),
    ).with_columns(
        (pl.col("chronological_age") + 1).clip(1, 30).alias("lookup_roof_age"),
        (pl.col("chronological_age") + 1 > 30).alias("age_capped"))
    return state.select(KEYS + ["offset", "year", "chronological_age", "lookup_roof_age", "age_capped",
                                "current_official_material_id", "current_material_id",
                                "current_roof_installed_cost_real", "roof_area_sqft", "state_code"])


def asset_exposure(s: ScenarioConfig, factors: dict) -> pl.DataFrame:
    costs = pl.read_csv(REFERENCE_DIR / "hazus_res1_replacement_cost_2022.csv")
    shares = dict(pl.read_csv(REFERENCE_DIR / "hazus_interior_cost_ratios.csv")
                  .select("component", "share_of_building_value").iter_rows())
    column = {"none": "cost_per_sqft_no_basement", "finished": "cost_per_sqft_finished_basement",
              "unfinished": "cost_per_sqft_unfinished_basement"}
    rows = []
    for a in s.assets:
        h = a.house
        hit = costs.filter((pl.col("construction_class") == h.construction_class)
                           & (pl.col("height_class") == h.height_class))
        if hit.height != 1:
            raise ContractViolationError(f"No unique Hazus RES1 cost for {h.house_type_id}")
        per_sqft = float(hit[column[h.basement]][0])
        value = h.floor_area_sqft * per_sqft * h.location_cost_factor * factors[HAZUS_COST_YEAR]["factor"]
        rows.append(dict(asset_id=a.asset_id, house_type_id=h.house_type_id, floor_area_sqft=h.floor_area_sqft,
                         footprint_sqft=h.footprint_sqft, roof_area_sqft=h.roof_area_sqft,
                         hazus_cost_per_sqft_2022=per_sqft, location_cost_factor=h.location_cost_factor,
                         building_value_real=value, base_dollar_year=s.financial.base_dollar_year,
                         **{f"{c}_value_real": value * shares[c] for c in INTERIOR_COMPONENTS},
                         contents_value_real=value * shares["contents"]))
    return pl.DataFrame(rows)


def conditional_loss_curves(s: ScenarioConfig, state_losses: pl.DataFrame, fragility_root: Path,
                            ages=(1, 15, 30), winds=tuple(range(60, 210, 10))) -> pl.DataFrame:
    """Per-event losses given a gust, independent of local hazard frequency (diagnostic)."""
    materials = {a.existing_official_material_id for a in s.assets} | {
        o.official_material_id for o in s.options if o.official_material_id}
    rows = []
    for a in s.assets:
        for material in sorted(materials):
            for age in ages:
                curve = hazus_curves(fragility_root, a.climate_zone, age, MATERIAL_PROXY_IDS[material], a.terrain_id)
                for w in winds:
                    rows.append(dict(asset_id=a.asset_id, official_material_id=material, lookup_roof_age=age,
                                     gust_mph=float(w), **interpolate_measures(curve, float(w))))
    frame = expected_node_losses(pl.DataFrame(rows), state_losses)
    return frame.select("asset_id", "official_material_id", "lookup_roof_age", "gust_mph",
                        *[f"p_ds{k}" for k in range(5)], "building_loss", "content_loss", "loss_of_use",
                        "interior_loss_real", "contents_loss_real")


def _hash(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 22), b""):
            digest.update(block)
    return digest.hexdigest()


def run_model(s: ScenarioConfig, *, assumption_set_id: str = "central") -> tuple[dict, AnalysisConfig, dict]:
    paths = s.data_paths.resolved()
    f = s.financial
    factors = price_factors(s)
    options = build_options(s, factors)
    state = annual_roof_state(options, f.horizon_years)
    assets = pl.DataFrame([a.model_dump(exclude={"house"}) for a in s.assets])

    # Hazard: CADENCE GEV cell, CADENCE climate factors, CADENCE annual roof damage.
    cells = nearest_wind_cells(paths["gev_return_periods_csv"], assets)
    hazard = cells.join(assets.select("asset_id", "climate_zone", "terrain_id"), on="asset_id", validate="1:1")
    keys = state.select("asset_id", "year").unique().join(cells.select("asset_id", "wind_grid_id"), on="asset_id")
    if f.climate_scaling == "cadence_annual_factors":
        climate = resolve_climate_factors(paths["cadence_root"], paths["wind_climate_scaling_parquet"],
                                          keys.select("wind_grid_id", "year").unique())
    else:
        climate = keys.select("wind_grid_id", "year").unique().with_columns(
            pl.lit(1.0).alias("climate_scale_factor"), pl.lit("none").alias("climate_scale_rule"))
    climate = climate.with_columns(pl.col("wind_grid_id").cast(pl.UInt64), pl.col("year").cast(pl.Int64))
    nodes = annual_hazard_nodes(
        state.select("asset_id", "year", "option_id", pl.col("current_official_material_id").alias("official_material_id"),
                     "lookup_roof_age"),
        hazard, climate, paths["fragility_root"])
    # CADENCE roof damage: its RP10-RP500 building-loss ratios integrated by CADENCE's own
    # integrate_damage_matrix (read-only bridge). CADENCE's curve loader is not called because
    # its CAST(value AS INTEGER) terrain filter fails on partitions holding text attributes;
    # hazard.hazus_curves applies the identical variant averaging with TRY_CAST.
    rp = (nodes.filter(pl.col("return_period").is_not_null())
          .pivot(on="return_period", index=["asset_id", "year", "option_id"], values="building_loss")
          .sort("asset_id", "year", "option_id"))
    rp_columns = [str(p) for p in (10, 25, 50, 100, 200, 500)]
    rp = rp.with_columns(pl.Series("expected_damage_ratio", cadence_integrate_damage_matrix(
        paths["cadence_root"], rp.select(rp_columns).to_numpy().tolist())))
    clamps = nodes.filter(pl.col("return_period").is_not_null()).group_by("asset_id", "year", "option_id").agg(
        pl.col("lower_clamped").sum().alias("lower_clamp_count"), pl.col("upper_clamped").sum().alias("upper_clamp_count"))
    roof = (state.join(rp.select("asset_id", "year", "option_id", "expected_damage_ratio",
                                 *[pl.col(c).alias(f"rp_{c}_damage_ratio") for c in rp_columns]),
                       on=["asset_id", "year", "option_id"], how="left", validate="1:1")
            .join(clamps, on=["asset_id", "year", "option_id"], how="left", validate="1:1"))
    if roof.filter(pl.col("expected_damage_ratio").is_null()).height:
        raise ContractViolationError("CADENCE annual damage is incomplete")
    check = annual_expected(nodes, ["building_loss"]).join(
        roof.select("asset_id", "year", "option_id", "expected_damage_ratio"), on=["asset_id", "year", "option_id"])
    if check.filter((pl.col("expected_building_loss") - pl.col("expected_damage_ratio")).abs() > 1e-9).height:
        raise ContractViolationError("Lifecycle node masses do not reproduce CADENCE integrate_damage_matrix")

    # Water bridge: calibrate the admitted depth per house/locality, then expected losses.
    exposure = asset_exposure(s, factors)
    params = water_parameters(s.water)
    depths, fits = {}, []
    for a in s.assets:
        row = exposure.filter(pl.col("asset_id") == a.asset_id).row(0, named=True)
        if s.water.admitted_rain_mm_override is not None:
            depths[a.asset_id] = s.water.admitted_rain_mm_override
        else:
            depths[a.asset_id], fit = calibrate_admitted_rain(row, a.climate_zone, a.terrain_id,
                                                              paths["fragility_root"], s.water)
            fits.append(fit)
    state_losses = pl.concat([conditional_state_losses(exposure.filter(pl.col("asset_id") == k), params, d)
                              for k, d in depths.items()])
    curves = conditional_loss_curves(s, state_losses, paths["fragility_root"])
    node_losses = expected_node_losses(nodes, state_losses)
    expected = annual_expected(node_losses, ["interior_loss_real", "contents_loss_real", "loss_of_use",
                                             "content_loss", "building_loss"])

    # Loss of use: HAZUS days x HUD county/bedroom rate converted to the base dollar year.
    housing = pl.concat([select_housing_rate(paths["shared_reference_root"] / "loss_of_use/temporary_housing_relocation_costs.csv",
                                             a.county_fips, s.housing_source_year, a.house.bedrooms)
                         .with_columns(pl.lit(a.asset_id).alias("asset_id")) for a in s.assets])
    hf = factors[s.housing_source_year]
    housing = housing.with_columns((pl.col("relocation_cost_per_day") * hf["factor"]).alias("daily_relocation_real"),
                                   pl.lit(hf["method"]).alias("conversion_method"))
    downtime = monetize_consequences(
        expected.select("asset_id", "year", "option_id", pl.lit("loss_of_use").alias("damage_type"),
                        pl.col("expected_loss_of_use").alias("expected_response")),
        expected.select("asset_id", "year", "option_id").join(housing.select("asset_id", "daily_relocation_real"),
                                                              on="asset_id", validate="m:1"),
    ).select("asset_id", "year", "option_id", pl.col("cost_real").alias("downtime_real"))

    # Disposal: replacement tear-offs plus storm-repair roof debris, priced by CADENCE's helper.
    mass = read_source_mass(paths["shared_reference_root"] / "material_mass/roofing_lbs.csv")
    fees = paths["shared_reference_root"] / "disposal/EREF_2024_Tipping_Fees_Parsed.csv"
    ef = factors[EREF_SOURCE_YEAR]["factor"]
    removals = build_disposal_events(options, mass, fees, paths["cadence_root"], f.horizon_years).with_columns(
        (pl.col("disposal_real") * ef).alias("disposal_real"))
    storm = roof.join(mass.select(pl.col("material_id").alias("current_material_id"), "weight_per_sqft_lbs"),
                      on="current_material_id", how="left", validate="m:1")
    if storm.filter(pl.col("weight_per_sqft_lbs").is_null()).height:
        raise ContractViolationError("Missing roof mass for storm-repair debris")
    storm = storm.with_columns((pl.col("expected_damage_ratio") * pl.col("roof_area_sqft")
                                * pl.col("weight_per_sqft_lbs")).alias("removed_roof_mass_lbs"))
    storm = price_disposal(paths["cadence_root"], storm.select(KEYS + ["offset", "state_code", "removed_roof_mass_lbs"]),
                           fees).with_columns((pl.col("disposal_cost_usd") * ef).alias("storm_debris_disposal_real"))

    annual = (state.select(KEYS + ["offset", "year", "current_roof_installed_cost_real"])
              .join(roof.select(KEYS + ["offset", "expected_damage_ratio"]), on=KEYS + ["offset"], validate="1:1")
              .join(expected.rename({"expected_interior_loss_real": "interior_loss_real",
                                     "expected_contents_loss_real": "contents_loss_real"})
                    .select("asset_id", "year", "option_id", "interior_loss_real", "contents_loss_real"),
                    on=["asset_id", "year", "option_id"], validate="1:1")
              .join(downtime, on=["asset_id", "year", "option_id"], validate="1:1")
              .join(storm.select(KEYS + ["offset", "storm_debris_disposal_real"]), on=KEYS + ["offset"], validate="1:1")
              .join(removals.select(KEYS + ["offset", pl.col("disposal_real").alias("replacement_disposal_real")]),
                    on=KEYS + ["offset"], how="left", validate="1:1")
              .join(options.select(KEYS + ["maintenance_real"]), on=KEYS, validate="m:1")
              .with_columns(
                  (pl.col("expected_damage_ratio") * pl.col("current_roof_installed_cost_real")).alias("building_loss_real"),
                  (pl.col("replacement_disposal_real").fill_null(0.0) + pl.col("storm_debris_disposal_real")).alias("disposal_real"),
                  pl.lit(0.0).alias("debris_brick_wood_real"), pl.lit(0.0).alias("debris_concrete_steel_real"),
                  pl.lit(0.0).alias("salvage_credit_real"), pl.lit(f.base_dollar_year).alias("base_dollar_year"),
                  pl.lit(f"{s.scenario_id}:annual").alias("source_version")))
    annual_costs = annual.select(KEYS + ["offset", *STREAMS, "interior_loss_real", "base_dollar_year", "source_version"])

    events = project_fixed_eul_events(options, f.horizon_years).join(
        removals.select(KEYS + ["offset", "removed_material_id"]), on=KEYS + ["offset"], validate="1:1").with_columns(
        pl.lit(f.base_dollar_year).alias("base_dollar_year"), pl.lit(f"{s.scenario_id}:fixed_eul_in_kind").alias("source_version"))
    if f.terminal_policy == "none":
        terminal = options.select(*KEYS, pl.lit(0.0).alias("terminal_value_real"))
    else:
        terminal = terminal_residual(options, f.horizon_years)
    terminal = terminal.with_columns(pl.lit(f.base_dollar_year).alias("base_dollar_year"),
                                     pl.lit(f"terminal_policy={f.terminal_policy}").alias("source_version"))

    sources = {
        "replacement": ("scenario option installed_cost_per_sqft (SYNTHETIC unless replaced)", None),
        "maintenance": ("scenario option maintenance_per_sqft_year (SYNTHETIC unless replaced)", None),
        "building_loss": ("CADENCE build_annual_scenario_damage x current installed roof cost", None),
        "interior_loss": ("HAZUS damage states -> water bridge -> Abreu 2019 eq2; Hazus RES1 value", HAZUS_COST_YEAR),
        "contents_loss": ("water bridge -> Abreu 2019 eq3; Hazus contents 50% of building value", HAZUS_COST_YEAR),
        "downtime": ("HAZUS loss_of_use days x HUD county housing rate", s.housing_source_year),
        "disposal": ("EREF tipping fee x removed mass (replacements + storm repair), CADENCE helper", EREF_SOURCE_YEAR),
        "terminal_service_value": (f"terminal_policy={f.terminal_policy}", None),
    }
    rows = []
    for key in options.select(KEYS).iter_rows(named=True):
        for component in list(COMPONENTS) + ["interior_loss"]:
            enabled = component in sources and not (component == "terminal_service_value" and f.terminal_policy == "none")
            src, year = sources.get(component, ("explicitly_disabled", None))
            rows.append(dict(**key, component=component, enabled=enabled,
                             source=src if enabled else f"disabled: {src}", source_year=year,
                             valuation_method=f"constant {f.base_dollar_year} real USD; CPI-U converted" if enabled else "disabled"))
    metadata = pl.DataFrame(rows, schema_overrides={"source_year": pl.Int64})

    config = AnalysisConfig(
        horizon_years=f.horizon_years, real_discount_rate=f.real_discount_rate, base_dollar_year=f.base_dollar_year,
        baseline_option_id=s.baseline_option_id, assumption_set_id=assumption_set_id, data_status=s.data_status,
        source_version=s.scenario_id, roof_loss_scope="roof_exterior_only", water_loss_scope="separate_nonoverlapping",
        contents_loss_scope="separate_water_only", replacement_cost_scope="installed_excludes_disposal_and_damage",
        loss_of_use_scope="temporary_housing_before_insurance", event_policy="upstream_events_and_terminal",
        overlap_method_id="CADENCE roof repair = installed roof cost x HAZUS building-loss ratio; interior and contents from separate water bridge")
    tables = evaluate_analysis(options.drop("maintenance_real"), annual_costs, metadata, config,
                               replacement_events=events, terminal_values=terminal)
    tables["decision_metrics"] = decision_metrics(tables["npv_contributions"], tables["annual_cashflows"],
                                                  s.baseline_option_id)
    tables.update(
        wind_hazard=hazard, climate_factors=climate, annual_roof_state=roof,
        hazard_nodes=node_losses, annual_expected_consequences=expected,
        water_state_losses=state_losses, asset_exposure=exposure, housing_reference=housing,
        removal_event_costs=removals, storm_debris_disposal=storm,
        price_conversions=pl.DataFrame(list(factors.values())), conditional_loss_curves=curves)
    if fits:
        tables["water_calibration"] = pl.concat(fits)
    identities = {str(p): _hash(p) for p in (
        paths["gev_return_periods_csv"], paths["wind_climate_scaling_parquet"], fees,
        paths["shared_reference_root"] / "material_mass/roofing_lbs.csv",
        paths["shared_reference_root"] / "loss_of_use/temporary_housing_relocation_costs.csv",
        paths["fragility_root"] / "build_manifest.csv", *sorted(REFERENCE_DIR.glob("*.csv")),
        *[paths["cadence_root"] / "src/cadence" / r for r in (
            "economics/externalities.py", "reference_data/fragility.py", "reference_data/climate_delta.py",
            "vulnerability/expected_damage.py")])}
    identities["scenario"] = hashlib.sha256(s.model_dump_json().encode()).hexdigest()
    return tables, config, identities


def main():
    import argparse
    from .scenario import load_scenario
    parser = argparse.ArgumentParser(description="Run the adjustable lifecycle model for a scenario JSON")
    parser.add_argument("scenario", type=Path, nargs="?", default=ROOT / "config/scenarios/durham_example.json")
    parser.add_argument("--output-root", type=Path, default=ROOT / "outputs/model")
    parser.add_argument("--no-chart", action="store_true")
    args = parser.parse_args()
    scenario = load_scenario(args.scenario)
    tables, config, identities = run_model(scenario)
    path = publish_analysis(args.output_root, tables, config, identities, chart=not args.no_chart)
    tables["decision_metrics"].write_csv(path / "decision_metrics.csv")
    print(path)
    with pl.Config(tbl_cols=12, tbl_width_chars=200):
        print(tables["lifecycle_summary"].select("asset_id", "option_id", "npc_real", "incremental_npv_real", "investment_rank"))
        print(tables["decision_metrics"].select("asset_id", "option_id", "pv_avoided_losses_real",
                                                "pv_net_added_ownership_cost_real", "benefit_cost_ratio", "discounted_payback_year"))


if __name__ == "__main__":
    main()
