"""Wind-to-water bridge: HAZUS damage state -> roof opening -> water -> interior -> contents.

Chain (docs/wind_water_bridge.md has citations and justification):

1. HAZUS gives P(damage state >= k | gust) for k = slight..total (exceedance curves).
2. Each Hazus damage state has a published roof-cover / roof-deck failure range
   (Hazus Hurricane Technical Manual 4.2.3, Table 5-44). A representative opening
   is taken from each range (``config/reference/hazus_damage_state_openings.csv``).
3. Water entering = opening area x an equivalent admitted rain depth (mm = L/m2).
   That single unobserved depth is calibrated so that this chain reproduces
   HAZUS's own contents-loss curve for the asphalt reference building (WSF1).
4. Existing thesis reservoirs (Abreu 2019) give interior damage; contents damage
   follows from water that overflows the ceiling/partitions (i.e. contents damage
   is driven by interior water, as in Hazus Sec. 8.1.4.2). Reservoir capacities
   are scaled so a uniform 0.25 in (6.35 mm) over the footprint is a full interior
   loss (Hazus Sec. 8.1.4.1 fenestration rule).
"""
import math

import numpy as np
import polars as pl

from .contents import contents_event_losses
from .contracts import ContractViolationError
from .hazard import DAMAGE_STATE_TYPES, MATERIAL_PROXY_IDS, hazus_curves
from .scenario import REFERENCE_DIR, WaterConfig
from .water import WaterParameters, interior_event_losses

SQFT_TO_M2 = 0.09290304
DECK_PANEL_SQFT = 32.0  # 4 ft x 8 ft sheathing panel
INTERIOR_COMPONENTS = ("ceiling", "partitions", "floor", "cabinets", "electrical")


def water_parameters(water: WaterConfig) -> WaterParameters:
    total = sum(water.capacity_proportions.values())
    caps = {k: water.total_capacity_mm * v / total for k, v in water.capacity_proportions.items()}
    return WaterParameters(
        parameter_set_id="hazus_0.25in_full_interior_loss_scaled_thesis_proportions",
        source_reference="Abreu 2019 pp39-42 reservoirs; capacities scaled to Hazus HTM 4.2.3 Sec. 8.1.4.1 (0.25 in)",
        covering_leakage_fraction=water.covering_leakage_fraction, entry_efficiency=1.0,
        **{f"{k}_capacity_l_per_m2": v for k, v in caps.items()})


def damage_state_openings(roof_area_sqft: float) -> pl.DataFrame:
    """Representative cover-loss and deck-breach fractions for Hazus damage states 0-4."""
    table = pl.read_csv(REFERENCE_DIR / "hazus_damage_state_openings.csv")
    rows = []
    for r in table.iter_rows(named=True):
        rule = r["deck_rule"]
        if rule == "none":
            deck = 0.0
        elif rule == "panels":
            deck = (r["deck_panels_lower"] + r["deck_panels_upper"]) / 2 * DECK_PANEL_SQFT / roof_area_sqft
        elif rule == "panels_to_fraction":
            deck = (r["deck_panels_lower"] * DECK_PANEL_SQFT / roof_area_sqft + r["deck_fraction_upper"]) / 2
        elif rule == "fraction":
            deck = (r["deck_fraction_lower"] + r["deck_fraction_upper"]) / 2
        else:
            raise ContractViolationError(f"Unknown deck rule {rule}")
        entry = str(r["water_entry"]).lower() == "true"
        rows.append(dict(damage_state=r["damage_state"], damage_state_name=r["damage_state_name"],
                         cover_loss_fraction=r["roof_cover_failure_representative"] if entry else 0.0,
                         deck_breach_fraction=min(deck, 1.0) if entry else 0.0))
    return pl.DataFrame(rows)


def conditional_state_losses(exposure: pl.DataFrame, params: WaterParameters,
                             admitted_rain_mm: list[float] | float) -> pl.DataFrame:
    """Interior and contents loss for each asset, damage state and admitted depth.

    exposure: asset_id, roof_area_sqft, footprint_sqft, base_dollar_year and
    <component>_value_real for interior components plus contents_value_real.
    """
    depths = [admitted_rain_mm] if isinstance(admitted_rain_mm, (int, float)) else list(admitted_rain_mm)
    frames = []
    for row in exposure.iter_rows(named=True):
        ds = damage_state_openings(row["roof_area_sqft"])
        frames.append(ds.join(pl.DataFrame({"admitted_rain_mm": depths}), how="cross").with_columns(
            pl.lit(row["asset_id"]).alias("asset_id"),
            pl.lit(row["roof_area_sqft"] * SQFT_TO_M2).alias("roof_area_m2"),
            pl.lit(row["footprint_sqft"] * SQFT_TO_M2).alias("wetted_area_m2"),
            *[pl.lit(float(row[f"{c}_value_real"])).alias(f"{c}_value_real") for c in INTERIOR_COMPONENTS],
            pl.lit(float(row["contents_value_real"])).alias("contents_value_real"),
            pl.lit(int(row["base_dollar_year"])).alias("base_dollar_year")))
    events = pl.concat(frames).with_columns(
        pl.lit(0).alias("decision_year"), pl.lit("conditional").alias("option_id"), pl.lit(0).alias("offset"),
        (pl.lit("DS") + pl.col("damage_state").cast(pl.String) + pl.lit("_")
         + pl.col("admitted_rain_mm").cast(pl.String)).alias("event_id"),
        pl.col("admitted_rain_mm").alias("effective_rain_mm"),
        pl.lit("hazus_damage_state_representative_opening_v1").alias("source_version"))
    result = contents_event_losses(interior_event_losses(events, params))
    interior_value = sum(result[f"{c}_value_real"] for c in INTERIOR_COMPONENTS)
    return result.with_columns(
        (pl.col("interior_loss_real") / interior_value).alias("interior_loss_ratio")
    ).select("asset_id", "damage_state", "damage_state_name", "admitted_rain_mm",
             "cover_loss_fraction", "deck_breach_fraction", "water_entry_l",
             "interior_loss_real", "interior_loss_ratio", "contents_loss_real", "contents_damage_ratio")


def state_probabilities(frame: pl.DataFrame) -> pl.DataFrame:
    """P(DS = k) from Hazus exceedance probabilities; small averaging inversions are clipped."""
    p = [pl.lit(1.0)] + [pl.col(c) for c in DAMAGE_STATE_TYPES] + [pl.lit(0.0)]
    return frame.with_columns(*[(p[k] - p[k + 1]).clip(lower_bound=0.0).alias(f"p_ds{k}") for k in range(5)])


def calibrate_admitted_rain(exposure_row: dict, climate_zone: str, terrain_id: int,
                            fragility_root, water: WaterConfig) -> tuple[float, pl.DataFrame]:
    """Fit the equivalent admitted rain depth so this chain reproduces HAZUS contents loss.

    Uses the reference building type (default WSF1: Hazus residential damage
    states were developed for asphalt-shingle roofs) at the configured ages and
    the curve wind speeds within the configured range. Returns depth and a fit table.
    """
    params = water_parameters(water)
    grid = list(np.geomspace(1.0, 5000.0, 241))
    targets = []
    for age in water.calibration_ages:
        curve = hazus_curves(fragility_root, climate_zone, age, water.calibration_building_type, terrain_id)
        wide = curve.pivot(on="damage_type", index="wind_speed_mph", values="value").filter(
            pl.col("wind_speed_mph").is_between(water.calibration_wind_min_mph, water.calibration_wind_max_mph))
        targets.append(state_probabilities(wide).with_columns(pl.lit(age).alias("roof_age")))
    target = pl.concat(targets)
    probs = target.select([f"p_ds{k}" for k in range(5)]).to_numpy()
    observed = target["content_loss"].to_numpy()

    def ratios(depths):
        losses = conditional_state_losses(pl.DataFrame([exposure_row]), params, depths)
        return {d: losses.filter(pl.col("admitted_rain_mm") == d).sort("damage_state")["contents_damage_ratio"].to_numpy()
                for d in depths}

    def sse(cr):
        return float(np.sum((probs @ cr - observed) ** 2))

    coarse = ratios(grid)
    errors = [sse(coarse[d]) for d in grid]
    best = int(np.argmin(errors))
    lo, hi = grid[max(best - 1, 0)], grid[min(best + 1, len(grid) - 1)]
    for _ in range(40):  # golden-section refinement in log space
        a, b = math.log(lo), math.log(hi)
        m1, m2 = math.exp(b - 0.618 * (b - a)), math.exp(a + 0.618 * (b - a))
        r = ratios([m1, m2])
        if sse(r[m1]) <= sse(r[m2]):
            hi = m2
        else:
            lo = m1
    depth = (lo + hi) / 2
    cr = ratios([depth])[depth]
    predicted = probs @ cr
    residual = predicted - observed
    fit = target.select("roof_age", "wind_speed_mph", "content_loss").with_columns(
        pl.Series("chain_contents_ratio", predicted), pl.Series("residual", residual),
        pl.lit(depth).alias("admitted_rain_mm"),
        pl.lit(float(np.sqrt(np.mean(residual ** 2)))).alias("rmse"),
        pl.lit(float(1 - np.sum(residual ** 2) / np.sum((observed - observed.mean()) ** 2))).alias("r_squared"),
        pl.lit(exposure_row["asset_id"]).alias("asset_id"),
        pl.lit(water.calibration_building_type).alias("calibration_building_type"))
    return depth, fit


def expected_node_losses(nodes: pl.DataFrame, state_losses: pl.DataFrame) -> pl.DataFrame:
    """Probability-weight conditional damage-state losses at each hazard node."""
    wide = state_losses.pivot(on="damage_state", index="asset_id",
                              values=["interior_loss_real", "contents_loss_real"])
    rename = {c: c.replace("interior_loss_real_", "interior_ds").replace("contents_loss_real_", "contents_ds")
              for c in wide.columns if c != "asset_id"}
    frame = state_probabilities(nodes).join(wide.rename(rename), on="asset_id", how="left", validate="m:1")
    if frame.filter(pl.col("interior_ds4").is_null()).height:
        raise ContractViolationError("Missing conditional water losses for an asset")
    return frame.with_columns(
        pl.sum_horizontal(*[pl.col(f"p_ds{k}") * pl.col(f"interior_ds{k}") for k in range(5)]).alias("interior_loss_real"),
        pl.sum_horizontal(*[pl.col(f"p_ds{k}") * pl.col(f"contents_ds{k}") for k in range(5)]).alias("contents_loss_real"),
    )


def annual_expected(node_losses: pl.DataFrame, columns: list[str]) -> pl.DataFrame:
    """Annual expectation over CADENCE node masses (masses sum to one per row group)."""
    keys = ["asset_id", "year", "option_id"]
    totals = node_losses.group_by(keys).agg(pl.col("probability_mass").sum().alias("mass"))
    if totals.filter((pl.col("mass") - 1).abs() > 1e-9).height:
        raise ContractViolationError("Hazard node masses must sum to one")
    return node_losses.group_by(keys).agg(
        *[(pl.col(c) * pl.col("probability_mass")).sum().alias(f"expected_{c}") for c in columns]
    ).sort(keys)


__all__ = ["MATERIAL_PROXY_IDS", "water_parameters", "damage_state_openings", "conditional_state_losses",
           "state_probabilities", "calibrate_admitted_rain", "expected_node_losses", "annual_expected"]
