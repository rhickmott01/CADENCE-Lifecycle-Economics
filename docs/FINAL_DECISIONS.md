# Final decisions — December 4, 2026

The user answered these in session. They supersede earlier scope wording in
`PROJECT_CONTEXT.md` and `assumptions_register.md` wherever the two conflict.
Standing rule: **when in doubt, align with CADENCE_Portfolio_Mapping and keep the model simple.**

| # | Topic | Decision | Implemented as |
| --- | --- | --- | --- |
| 1 | End state | Standalone research tool in this repo, driven by real CADENCE/HAZUS inputs; integration proposal only. CADENCE stays read-only. | `model.py`, scenario JSON, write-once v1 exchange |
| 2 | Financial conventions | Match CADENCE exactly: 2026–2050 (25 periods), 2% real, **no terminal credit**, start-of-period (offset t) | `financial` block; `terminal_policy="none"` (switchable) |
| 3 | Dollar basis | 2026 $, BLS CPI-U all items (CUUR0000SA0); 2026 = mean of published months until the annual average exists | `prices.py`, `config/reference/cpi_u_CUUR0000SA0.csv` |
| 4 | Roof repair vs water | Keep CADENCE roof repair (installed roof cost × HAZUS building-loss ratio); add interior and contents as separate streams from the wind-to-water bridge | `model.py`; `docs/wind_water_bridge.md` |
| 5 | Material proxies | CADENCE v1.0.0: asphalt→WSF1, metal→SERBL, tile→MSF1, flagged low confidence | `hazard.MATERIAL_PROXY_IDS` |
| 6 | Exposure | Hazus RES1 $/ft² by construction/height/basement class; interior shares from Hazus Table 8-7; contents 50% | `config/reference/hazus_*.csv` |
| 7 | Loss of use | HAZUS loss-of-use days × HUD county/bedroom housing rate | `model.py` |
| 8 | Disposal | Add storm-repair roof debris (expected damage × roof mass × EREF fee, CADENCE helper) | `disposal` component |
| 9 | Hazard | **CADENCE GEV only** (`gev_return_periods.csv`) with CADENCE annual climate factors (`wind_climate_scaling.parquet`) | `hazard.py`; `climate_scaling` switch |
| 10 | Tail | CADENCE provisional endpoints only | `hazard.cadence_rp_nodes()` |
| 11 | Metrics | Add BCR and discounted payback beside NPV | `metrics.py`, `decision_metrics` table |
| 12 | Git | Commit and push reviewed milestones to `feature/cost-driver-analysis`; never main, never force | — |
| 13 | Exclusions | Casualty, insurance, carbon, tear-off labor stay excluded and reported as disabled | component metadata |
| 14 | Adjustability | Any number of houses and localities via a scenario file; Durham is only the example | `scenario.py`, `config/scenarios/*.json` |

Portfolio conventions adopted: scenario IDs `BASELINE_CURRENT`, `NEW_ASPHALT`,
`NEW_METAL`, `NEW_TILE`; in-kind replacement at the start of the year when chronological
age reaches EUL; fragility lookup age = `min(max(age + 1, 1), 30)` with `age_capped`;
`asset_id`, five-digit `county_fips`, state. EULs come from the shared `roofing_lbs.csv`
typical service lives (asphalt 28, metal 55, concrete tile 45). The Box
`roof_eul_rul_defaults.csv` gives WSF1 10 years, which is a fragility-dataset rule, not a
roof life.

## Durham example result (central, 2026 $)

Run: `python -m cadence_lifecycle.model config/scenarios/durham_example.json`.

| Option | NPC | Incremental NPV | BCR |
| --- | ---: | ---: | ---: |
| BASELINE_CURRENT | 17,519 | 0 | — |
| NEW_ASPHALT | 20,639 | −3,120 | 0.05 |
| NEW_METAL | 32,831 | −15,311 | 0.01 |
| NEW_TILE | 38,398 | −20,879 | 0.001 |

The new streams are now material in the lifecycle total. Baseline 25-year PV: interior
$2,293, contents $2,719, loss of use $983, against CADENCE roof repair of $315. They barely
differ between roofs, though, because Durham's CADENCE gusts (RP500 = 47.6 mph, scaled
down 7–14% by climate factors) sit below HAZUS's 50 mph support. Expected loss is then
dominated by CADENCE's provisional total-damage endpoint, which is identical for every
option.

## Findings to raise with CADENCE owners (CADENCE not modified)

1. **Hazard magnitude.** The CONUS404 GEV gives Durham RP10–RP500 3-s gusts of 37.7–47.6 mph
   and Wilmington RP500 of 75 mph, far below ASCE 7 design gusts (~90–140 mph). With these
   inputs, wind-driven roof, interior and contents benefits of any upgrade are close to zero
   everywhere, and the tail assumption drives annual loss.
2. **Fragility loader bug.** `reference_data/fragility.load_terrain_averaged_curve` uses
   `CAST(value AS INTEGER)` in its terrain filter. DuckDB 1.5.6 may evaluate the cast before
   the `key='terrain_id'` predicate and then fails on text attributes ("Yes", "Hawaii").
   This happened for 4A partitions other than age 12. Lifecycle uses the identical averaging
   with `TRY_CAST`, and a test proves equality wherever CADENCE's loader runs.
3. Portfolio holds baseline hazard constant through 2050, while main CADENCE's
   `build_annual_scenario_damage` applies annual climate factors. Lifecycle follows main
   CADENCE by default (`climate_scaling`).

## Remaining blocked or illustrative items

* Installed and maintenance costs are synthetic placeholders. Supply Portfolio
  `installed_cost_overrides`; tile has no observed price.
* Water-model geometry and the calibration target are HAZUS-internal; there is no claims
  validation.
* Production state (RUL/burnout precedence) remains CADENCE-owned; the fixed EUL is in-kind.
