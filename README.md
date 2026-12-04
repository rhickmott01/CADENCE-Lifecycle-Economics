# CADENCE-Lifecycle-Economics

**Status (December 4, 2026): adjustable standalone research model driven by real CADENCE hazard and HAZUS data, with interior and contents water damage calibrated to HAZUS. Installed and maintenance costs remain synthetic placeholders; production CADENCE integration is a proposal only.**

## Quick start: the adjustable model

```bash
python -m pip install -e '.[dev,report]'
python -m cadence_lifecycle.model config/scenarios/durham_example.json --output-root outputs/model
python -m cadence_lifecycle.model config/scenarios/nc_two_house_example.json --output-root outputs/model
pytest -q                               # fast suite
CADENCE_DATA_TESTS=1 pytest -q          # also reads GEV, climate and Box HAZUS data
```

A scenario JSON lists any number of **assets**. Each asset has its own coordinates,
five-digit county FIPS, state, IECC climate zone, terrain and existing roof, plus a
**house** (Hazus RES1 construction class, height class, basement, floor and roof area,
bedrooms). It also lists **roof options** (Portfolio IDs `BASELINE_CURRENT`, `NEW_ASPHALT`,
`NEW_METAL`, `NEW_TILE`) and the financial settings. Durham is only the example. Copy a
scenario file and change values to model other houses and localities; no code changes are
needed. Data paths (CADENCE GEV and climate files, Box HAZUS partitions, shared reference
data, CADENCE source) are also set in the file.

Each run writes a write-once Parquet run with component NPV contributions, BCR and
discounted payback (`decision_metrics`), and the intermediate tables: hazard nodes, water
calibration fit, conditional loss curves, exposure, price conversions and disposal.

Read first: [final decisions](docs/FINAL_DECISIONS.md), [wind-to-water bridge](docs/wind_water_bridge.md),
and [before/after flow](docs/architecture_flow.md). The sections below describe the earlier
pilot and exchange components, which the model reuses.

This package independently evaluates roofing lifecycle alternatives while preserving CADENCE's ownership of actual stock-flow state and decision rules. It does **not** modify the original CADENCE repository. An opt-in read-only subprocess bridge reuses selected CADENCE reference calculations without importing its engine into this package's process.

## Implemented in draft 0.1

- Polars-vectorized deterministic replacement schedules for a fixed-EUL **pilot**.
- Straight-line terminal service value (with separate existing-roof basis).
- Annual real-dollar cost-stream assembly and discounted net present cost (NPC).
- Incremental NPV versus a caller-supplied `baseline` alternative.
- Strict, explicit five-measure HAZUS consequence units and monetization.
- Integration of **precomputed approved discrete hazard probability masses**; no independent return-period interpolation.
- DuckDB source partition inspection and five-measure consequence extraction.
- Read-only integration stubs and fail-closed material mapping validation.
- Write-once versioned Parquet output and deterministic run manifest.
- Focused synthetic tests.

## Not implemented / deliberately blocked

- CADENCE's exact AEL probability integration: **requires current source-code audit**. Do not substitute the discrete-mass pilot as a scientific equivalence claim.
- CADENCE production RUL/degradation transitions: **requires actual source-code contract**.
- Unapproved material-to-HAZUS proxies (including metal/tile): blocked.
- Vulnerability extrapolation beyond age 30: blocked by integration contract; this package never manufactures extra curves.
- Maintenance, salvage and debris cleanup prices: no invented defaults; caller must supply values or disable stream.
- BCR and payback: deferred until incremental benefit/cost classification is approved.
- Full automatic five-measure curve matching by construction/terrain: requires approved attribute mapping.
- Any CADENCE production installation or adoption decisions.

## Install

```bash
python -m pip install -e '.[dev]'
pytest -q
```

## Source extraction

```bash
python scripts/inspect_sources.py /path/to/output/iecc2021/3A/age_01
python scripts/build_consequence_lookup.py /path/to/output/iecc2021/3A/age_01 /path/to/new/version/curves.parquet
```

The exporter writes a **single partition** and preserves all source curve columns and the 41 wind-speed points. The original `curve_attributes_hu.parquet` remains the authoritative source of terrain/construction metadata; join or pivot it with an approved attribute selection policy before using any curves in financial analysis. Do not treat raw HAZUS structural archetypes as roofing materials.

## Financial conventions

- A 30-year horizon means 30 annual periods (offset 0 through 29), plus terminal valuation at offset 30.
- Operating flows are currently assigned to offset `t` (beginning-of-period convention for the pilot); future CADENCE adapter must confirm cash-flow timing.
- Replacement at terminal boundary is excluded; terminal service value is measured at that boundary.
- Costs are supplied in **constant real dollars**; no nominal escalation is applied here.
- Real discount rate is explicit; NPC is sum of discounted costs net of terminal credit.
- `incremental_npv_real = baseline_npc_real - option_npc_real`.
- If no replacement occurs before horizon, terminal value uses **existing_roof_basis_real**, not the candidate replacement price.
- Disabled annual streams are represented as explicit zeros by the upstream contract; missing rows/values are errors.
- Existing-roof remaining value is **not** separately charged as an early-retirement penalty.

## Core API

```python
from cadence_lifecycle import project_fixed_eul_events, build_cashflows, compare_options
```

See `docs/architecture.md`, `docs/data_contracts.md`, `docs/assumptions_register.md`, and `docs/validation_plan.md`.

## Cost-driver analysis

The component report reuses lifecycle discounting/baseline comparisons and CADENCE's disposal pricing helper. Disposal events now come from generated replacement schedules, tracking the actual removed roof material. CSV/Parquet contributions reconcile to total NPV; standalone SVG/PNG charts and source/artifact manifests accompany write-once runs.

```bash
python -m pip install -e '.[dev,report]'
PYTHONDONTWRITEBYTECODE=1 python -B scripts/run_cost_driver_analysis.py
```

The example uses synthetic installation costs and fixed-EUL assumptions. Hazard and casualty benefits are excluded; the shared HUD rate is exported as a reference, with downtime costs disabled until supported expected days are supplied. See [report contracts and reproduction](docs/cost_driver_report.md) and [the integration roadmap](docs/PROJECT_CONTEXT.md#prioritized-integration-roadmap). The next priorities are property damage beyond the roof, contents damage, and loss of use; casualty-risk research is deferred.

The [loss-of-use input adapter](docs/loss_of_use_integration.md) accepts validated annual displacement days or already-valued housing costs from upstream repositories. It provides configurable county/bedroom housing lookup, explicit dollar-basis conversion, complete annual support checks, and attachment to the existing NPV engine. Raw hazard/climate/state calculations remain upstream. The current example chart continues to exclude loss of use until validated annual inputs and a documented price basis are supplied.

## Development boundaries

One climate trajectory, geometry-free simulation, versioned immutable reference data, source-aware canonical mappings, no insurance rules engine, no per-asset Python loops, and no modification of main CADENCE. CADENCE's burnout/voluntary-upgrade precedence remains unresolved and is not decided here.


## Full lifecycle analysis

All five requested pathways now run together: installed/replacement/maintenance
costs, temporary housing, removal-event landfill tipping, interior water damage,
and separate contents damage. The new water model uses propagation and damage
relationships reviewed in Abreu (2019), with explicit assumed capacities and
exposed values. It is a provisional single-story adaptation, not a calibrated
predictive model. The existing lifecycle financial engine handles discounting,
terminal value, baseline comparisons and reconciled component contributions.

```sh
./.venv/bin/python -B scripts/run_full_lifecycle.py
./.venv/bin/python -B scripts/run_full_lifecycle.py --sensitivity --samples 8 --seed 20261104 --output-root outputs/full_lifecycle_final
./.venv/bin/python -m pytest -q
```

The three illustrative assumption sets compare an existing asphalt roof,
immediate asphalt replacement, and a metal upgrade. Synthetic installed prices,
physical consequences, inventory values and downtime are explicitly labeled;
actual shared tipping/mass/housing sources retain their years and hashes.
Parquet, CSV, schema manifests and SVG/PNG contribution charts are published as
immutable local runs. Repeating an identical run requires a new output root.

Use `--input-dir` to consume prepared source-aware annual inputs and upstream
replacement/terminal tables. No new hazard annualization, climate/fragility
pipeline, material proxy, or stock-flow decision engine is introduced. The new
exchange is a documented integration proposal, not a drop-in dashboard schema.
See [the complete contract and commands](docs/lifecycle_exchange_v1.md),
[water/contents methodology](docs/water_damage_methodology.md),
[verified architecture audit](docs/portfolio_compatibility.md), and
[implementation report](docs/full_implementation_report.md).
