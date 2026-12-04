"""CADENCE-consistent hazard inputs for any locality, read-only.

* Wind grid: nearest CONUS404 GEV cell on the unit sphere, gusts m/s -> mph
  (the same rule as CADENCE ``attach_nearest_wind_grid``, whose module needs
  geopandas/scipy; tests pin this rule).
* Return periods: CADENCE's RP10-RP500 trapezoidal AEP integral with its
  provisional endpoints (AEP 1, 0) and (AEP 0, total) is rewritten as exact
  discrete node masses, so any measure can be integrated the same way.
* HAZUS curves: averaged across unresolved variants within terrain, exactly as
  CADENCE ``load_terrain_averaged_curve``, for additional damage types.
"""
from functools import lru_cache
from pathlib import Path

import duckdb
import numpy as np
import polars as pl

from .contracts import ContractViolationError

RETURN_PERIODS = (10, 25, 50, 100, 200, 500)
GUST_COLUMNS = tuple(f"rp_{p}_3sec_gust" for p in RETURN_PERIODS)
MPS_TO_MPH = 2.2369362920544
GRID_ID_MULTIPLIER = 65_536
EARTH_RADIUS_KM = 6371.0088
MATERIAL_PROXY_IDS = {"OFFICIAL_ASPHALT": "WSF1", "OFFICIAL_METAL": "SERBL", "OFFICIAL_TILE": "MSF1"}
FRAGILITY_MAPPING_VERSION = "CADENCE v1.0.0"
DAMAGE_STATE_TYPES = ("damage_slight", "damage_moderate", "damage_severe", "damage_total")
HAZUS_MEASURES = DAMAGE_STATE_TYPES + ("building_loss", "content_loss", "loss_of_use")
# Hazus Hurricane Technical Manual 4.2.3 Sec. 8.1.4.3: building loss ratio 1 -> 720 days x 1.
LOSS_OF_USE_AT_TOTAL_DAYS = 720.0


def cadence_rp_nodes() -> pl.DataFrame:
    """Discrete masses equivalent to CADENCE ``integrate_damage_matrix``.

    E = (1-a1)/2*(0 + D1) + sum (a_i - a_{i+1})/2*(D_i + D_{i+1}) + a6/2*(D6 + 1).
    """
    aep = [1.0 / p for p in RETURN_PERIODS]
    masses = [(1 - aep[0]) / 2]
    for i in range(len(aep)):
        left = (1 - aep[0]) / 2 if i == 0 else (aep[i - 1] - aep[i]) / 2
        right = aep[-1] / 2 if i == len(aep) - 1 else (aep[i] - aep[i + 1]) / 2
        masses.append(left + right)
    masses.append(aep[-1] / 2)
    nodes = ["aep_1_no_damage"] + [f"rp_{p}" for p in RETURN_PERIODS] + ["aep_0_total_damage"]
    return pl.DataFrame({"node": nodes, "node_order": list(range(len(nodes))),
                         "return_period": [None, *RETURN_PERIODS, None],
                         "probability_mass": masses},
                        schema_overrides={"return_period": pl.Int64})


def _xyz(lat, lon):
    lat, lon = np.radians(np.asarray(lat, float)), np.radians(np.asarray(lon, float))
    return np.c_[np.cos(lat) * np.cos(lon), np.cos(lat) * np.sin(lon), np.sin(lat)]


def nearest_wind_cells(gev_csv: Path, assets: pl.DataFrame, window_deg: float = 0.5) -> pl.DataFrame:
    """Attach the nearest GEV cell and six gust levels (mph) to each asset."""
    columns = ["lat_idx", "lon_idx", "latitude", "longitude", *GUST_COLUMNS, "converged"]
    rows = []
    for asset in assets.select("asset_id", "latitude", "longitude").iter_rows(named=True):
        lat, lon = asset["latitude"], asset["longitude"]
        cells = (pl.scan_csv(gev_csv).select(columns)
                 .filter(pl.col("latitude").is_between(lat - window_deg, lat + window_deg)
                         & pl.col("longitude").is_between(lon - window_deg, lon + window_deg))
                 .collect())
        if cells.is_empty():
            raise ContractViolationError(f"No wind grid cell near {asset['asset_id']}")
        chord = np.linalg.norm(_xyz(cells["latitude"], cells["longitude"]) - _xyz([lat], [lon]), axis=1)
        i = int(np.argmin(chord))
        distance = 2 * EARTH_RADIUS_KM * np.arcsin(min(chord[i] / 2, 1.0))
        # A nearer cell could only lie outside the window if the window were too small.
        if distance >= window_deg * 111.0 * np.cos(np.radians(abs(lat) + window_deg)):
            raise ContractViolationError("Wind-grid search window too small for a guaranteed nearest cell")
        cell = cells.row(i, named=True)
        gusts = [cell[c] * MPS_TO_MPH for c in GUST_COLUMNS]
        if not np.all(np.isfinite(gusts)):
            raise ContractViolationError("Non-finite gust return levels")
        rows.append(dict(asset_id=asset["asset_id"],
                         wind_grid_id=int(cell["lat_idx"]) * GRID_ID_MULTIPLIER + int(cell["lon_idx"]),
                         wind_grid_latitude=cell["latitude"], wind_grid_longitude=cell["longitude"],
                         wind_grid_distance_km=float(distance), gev_converged=int(cell["converged"]),
                         **dict(zip(GUST_COLUMNS, gusts))))
    return pl.DataFrame(rows).with_columns(pl.col("wind_grid_id").cast(pl.UInt64))


@lru_cache(maxsize=4096)
def _curves(fragility_root: str, climate_zone: str, age: int, building_type: str,
            terrain_id: int) -> pl.DataFrame:
    partition = Path(fragility_root) / climate_zone / f"age_{age:02d}"
    paths = {n: str((partition / f"{n}.parquet").resolve()).replace("'", "''")
             for n in ("curves_hu", "curve_points_hu", "curve_attributes_hu")}
    for p in paths.values():
        if not Path(p).is_file():
            raise FileNotFoundError(p)
    types = ", ".join(f"'{t}'" for t in HAZUS_MEASURES)
    query = f"""
        WITH terrain AS (
            SELECT curve_id FROM read_parquet('{paths["curve_attributes_hu"]}')
            WHERE key = 'terrain_id' AND TRY_CAST(value AS INTEGER) = {int(terrain_id)})
        SELECT c.damage_type, p.x AS wind_speed_mph, AVG(p.y) AS value,
               COUNT(DISTINCT c.curve_id) AS source_curve_count
        FROM read_parquet('{paths["curves_hu"]}') c
        JOIN terrain t ON c.curve_id = t.curve_id
        JOIN read_parquet('{paths["curve_points_hu"]}') p ON c.curve_id = p.curve_id
        WHERE c.damage_type IN ({types}) AND c.building_type = '{building_type}'
        GROUP BY c.damage_type, p.x ORDER BY c.damage_type, p.x"""
    curve = duckdb.sql(query).pl()
    missing = set(HAZUS_MEASURES) - set(curve["damage_type"].unique())
    if missing:
        raise ContractViolationError(f"Missing HAZUS measures {sorted(missing)} for "
                                     f"{climate_zone}/age {age}/{building_type}/terrain {terrain_id}")
    if curve.filter(~pl.col("value").is_finite() | (pl.col("value") < 0)).height:
        raise ContractViolationError("Invalid HAZUS curve values")
    return curve


def hazus_curves(fragility_root: Path, climate_zone: str, age: int, building_type: str,
                 terrain_id: int) -> pl.DataFrame:
    if not 1 <= age <= 30:
        raise ContractViolationError("HAZUS lookup age must be between 1 and 30")
    return _curves(str(Path(fragility_root).resolve()), climate_zone, int(age), building_type, int(terrain_id))


def interpolate_measures(curve: pl.DataFrame, gust_mph: float) -> dict:
    """np.interp with end clamping, as CADENCE ``interpolate_return_period_damage``."""
    out = {}
    for (measure,), group in curve.group_by("damage_type"):
        x, y = group["wind_speed_mph"].to_numpy(), group["value"].to_numpy()
        out[measure] = float(np.interp(gust_mph, x, y))
        out["lower_clamped"] = bool(gust_mph < x[0])
        out["upper_clamped"] = bool(gust_mph > x[-1])
    return out


def annual_hazard_nodes(state: pl.DataFrame, asset_hazard: pl.DataFrame, climate: pl.DataFrame,
                        fragility_root: Path) -> pl.DataFrame:
    """One row per asset/year/option/node with HAZUS measures at climate-scaled gusts.

    state: asset_id, year, option_id, official_material_id, lookup_roof_age.
    asset_hazard: asset_id, wind_grid_id, climate_zone, terrain_id, six gust columns (mph).
    climate: wind_grid_id, year, climate_scale_factor.
    """
    nodes = cadence_rp_nodes()
    frame = (state.join(asset_hazard, on="asset_id", how="left", validate="m:1")
             .join(climate.select("wind_grid_id", "year", "climate_scale_factor"),
                   on=["wind_grid_id", "year"], how="left", validate="m:1"))
    if frame.filter(pl.col("wind_grid_id").is_null() | pl.col("climate_scale_factor").is_null()).height:
        raise ContractViolationError("Missing wind hazard or climate factor support")
    keys = frame.select("climate_zone", "terrain_id", "official_material_id", "lookup_roof_age",
                        "climate_scale_factor", *GUST_COLUMNS).unique()
    rows = []
    for key in keys.iter_rows(named=True):
        curve = hazus_curves(fragility_root, key["climate_zone"], key["lookup_roof_age"],
                             MATERIAL_PROXY_IDS[key["official_material_id"]], key["terrain_id"])
        for node in nodes.iter_rows(named=True):
            base = {k: key[k] for k in keys.columns}
            if node["return_period"] is None:
                level = 0.0 if node["node"] == "aep_1_no_damage" else 1.0
                measures = {m: level for m in DAMAGE_STATE_TYPES + ("building_loss", "content_loss")}
                measures["loss_of_use"] = level * LOSS_OF_USE_AT_TOTAL_DAYS
                measures.update(lower_clamped=False, upper_clamped=False)
                gust = None
            else:
                gust = key[f"rp_{node['return_period']}_3sec_gust"] * key["climate_scale_factor"]
                measures = interpolate_measures(curve, gust)
            rows.append({**base, "node": node["node"], "scaled_gust_mph": gust, **measures})
    lookup = pl.DataFrame(rows, schema_overrides={"scaled_gust_mph": pl.Float64})
    join_keys = keys.columns
    result = (frame.join(lookup, on=join_keys, how="left", validate="m:m")
              .join(nodes, on="node", how="left", validate="m:1"))
    expected = frame.height * nodes.height
    if result.height != expected:
        raise ContractViolationError("Hazard node expansion is incomplete")
    return result.with_columns(
        pl.lit(FRAGILITY_MAPPING_VERSION).alias("fragility_mapping_version"),
        pl.col("official_material_id").replace_strict(MATERIAL_PROXY_IDS).alias("hazus_building_type"),
    ).sort("asset_id", "option_id", "year", "node_order")
