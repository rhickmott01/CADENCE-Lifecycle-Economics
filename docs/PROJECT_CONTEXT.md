# CADENCE lifecycle economics project context

## Research objective and ownership

Develop a dynamic lifecycle economic model explaining which costs and benefits influence residential roofing upgrades under changing climate hazards. Approved functionality ultimately belongs in [main CADENCE](https://github.com/Ajjme/CADENCE).

This repository is an independent development environment, not a replacement for CADENCE's economics or stock-flow engines. CADENCE owns production state transitions and adoption decisions. The Economic Externalities Research Database supplies source-data research; reuse its products rather than duplicating extraction pipelines. Installation Cost Research supplies installation-cost research context. All sibling repositories and shared datasets remain read-only. Only this repository may be modified; commits and pushes require user approval.

## Scientific priorities

1. **Property damage beyond the roof and contents losses:** identify supported asset-level consequence measures and exposure values, reusing existing CADENCE/HAZUS calculations wherever appropriate. Establish which losses a roof upgrade can change, and separate non-roof damage from already counted roof repair/replacement costs. FEMA property-risk estimates may inform research, but community aggregates must not be assigned directly as avoided losses for an individual roof upgrade.
2. **Loss of use:** reuse CADENCE monetization, HAZUS downtime curves, and HUD-derived county relocation costs. Preserve downtime units and the distinction between missing expected days and a disabled stream.
3. **Roof disposal:** reuse CADENCE material-mass mappings and EREF tipping fees; charge the material actually removed at each replacement event.
4. **Lifecycle dynamics:** represent replacement timing, remaining useful life, maintenance, terminal residual value, and lifetime costs under changing hazards.
5. **Decision explanation:** produce an auditable component-level incremental NPV breakdown showing which factors favor or discourage an upgrade.

Direction updated November 2, 2026: the user clarified that property damage and loss of use are the next priorities, rather than casualty risk. The earlier [casualty research specification](casualty_research_plan.md) is retained as deferred background. No casualty attribution method or factor is approved.

## Local repository audit

Audit recorded November 1, 2026. Local HEAD references: lifecycle `b6182e0de08015c6208a88f1c1123ee99e6924cc`; CADENCE `33eeae6a5eae5d9758c59c97948ba5516714ba3a`. Lifecycle already had uncommitted changes and untracked pilots/outputs; its HEAD alone does not identify the full inspected working tree. These are local findings, not verification of the current GitHub branch.

### Lifecycle implementation

- `src/cadence_lifecycle/replacement.py`: vectorized fixed-EUL pilot events and straight-line terminal service value, with a separate existing-roof basis. Replacements at the terminal boundary are excluded.
- `src/cadence_lifecycle/cashflows.py`: annual stream assembly, discounted net present cost (NPC), and baseline comparisons. A 30-year run has offsets 0–29 and terminal credit at 30. Implementation discounts operating and replacement costs at offset `t`; its “year-end” docstring conflicts with this convention.
- `src/cadence_lifecycle/consequences.py`: supplied discrete hazard-mass integration and monetization of building loss, contents loss, downtime, and two debris measures. This is not verified equivalent to CADENCE hazard integration.
- `src/cadence_lifecycle/adapter.py`: blocked AEL/RUL adapters and fail-closed mapping checks. `io.py` provides write-once Parquet runs and manifests; `hazus.py` inspects/exports consequence partitions.
- Eight tests in `tests/test_{replacement,cashflows,consequences,adapter}.py` passed during the audit with bytecode/cache writes disabled. They cover basic scheduling/residuals, zero-discount NPC, consequence integration, and blocked mappings/adapters. They do not establish production equivalence or component-report coverage.
- `scripts/run_lifecycle_pilot.py` and `scripts/run_disposal_npv_pilot.py` have working CSV outputs. Lifecycle installation prices are **synthetic constant-2026-dollar inputs**, not observed roofing prices. The disposal pilot uses hard-coded illustrative events rather than joining generated events. `run_reference_cost_pilot.py` reads shared rates and rejects conflicting county rates.

### CADENCE functionality to reuse

Paths below are relative to sibling `../CADENCE/`:

| Code | Existing responsibility |
| --- | --- |
| `src/cadence/economics/alternative_analysis.py` | Scenario aging, replacement events, removed materials, annual cost comparison, cumulative discounted NPV |
| `src/cadence/economics/externalities.py` | Removal-event disposal/carbon; state → region → national tipping-fee fallback; expected downtime days × county daily relocation cost |
| `src/cadence/economics/materials.py`, `labor.py`, `costs.py` | Mapped mass/service lives, material and labor calculations, installed costs and provenance |
| `src/cadence/economics/alternative_pipeline.py`, `reporting.py` | Alternative-analysis orchestration and report outputs |
| `src/cadence/vulnerability/annual_damage.py`, `expected_damage.py` | Annual climate-scaled, age-specific damage and existing return-period/AEP integration |

Relevant upstream tests include `test_economics_externalities.py`, `test_economics_materials.py`, `test_economics_costs.py`, `test_alternative_analysis.py`, and `test_alternative_pipeline.py`. These were identified but not executed in the audit. Reuse interfaces and validated calculations rather than creating a second stock-flow engine. Current architecture uses explicit data boundaries without runtime imports from CADENCE.

## Shared references and pilot anchors

Paths below are relative to `../cadence_shared_data/reference_data/`:

| File | Audited contents |
| --- | --- |
| `disposal/EREF_2024_Tipping_Fees_Parsed.csv` | 51 geographic fee rows; EREF 2024; North Carolina **$39.71 per short ton** |
| `loss_of_use/temporary_housing_relocation_costs.csv` | 4,764 observations, source year 2025; Durham County FIPS **37063**, two-bedroom relocation **$62.40/day** |
| `material_mass/roofing_lbs.csv` | Seven classes; pounds per roofing square/per square foot, typical service life, source references |

Keep source years distinct from the financial dollar base; labeling an input “2026 real” does not establish an inflation conversion. Preserve source geography, bedroom assumptions, mapping approvals, and units (100 square feet per roofing square; 2,000 pounds per short ton).

Housing has 3,228 county identifiers: 66 have multiple observations and 18 have differing daily rates. CADENCE currently uses `.unique("county_fips")`; an explicit deterministic selection or approved aggregation policy is needed. Reject unresolved ambiguity rather than selecting an arbitrary row. CADENCE's configured disposal/housing `Data/` paths are absent in the inspected checkout; expose read-only source paths instead of copying data into siblings.

## Overlap and unresolved modeling differences

- **Overlap:** discounting, baseline subtraction, replacement schedules, disposal arithmetic, and downtime monetization exist in both development paths. Reuse CADENCE contracts and the lifecycle cash-flow machinery instead of adding parallel implementations.
- **Financial reconciliation:** lifecycle includes terminal service credit; CADENCE alternative analysis does not currently use the same convention. Align horizon endpoints, operating/event timing, eligible terminal basis, and dollar years before comparing totals.
- **Hazard integration:** lifecycle accepts probability masses summing to one. CADENCE integrates RP10–RP500 damage ratios with trapezoidal AEP segments and provisional endpoints `(1, 0)` and `(0, 1)`. Its ratio-bounded routine cannot simply be applied to downtime days or debris mass. Reuse audited annual consequences or a verified measure-specific adapter.
- **Repair valuation:** CADENCE uses installed roofing cost × expected damage ratio; lifecycle accepts building/contents exposure values. Resolve what each curve represents before selecting a cost basis.
- **State and mapping:** fixed-EUL schedules remain illustrative. Verify production RUL/degradation and burnout/upgrade precedence. CADENCE flags/caps vulnerability lookup ages at 30; the lifecycle contract prohibits unsupported extrapolation, but its production age-validation adapter remains unimplemented. Existing upstream proxies are not automatically approved for every lifecycle consequence measure.
- **Cost scope:** separate routine roof removal from hazard debris cleanup and check installation/repair coverage of disposal and displacement. Maintenance, salvage, and casualty effects require explicit sourced inputs or disabled status. Preserve combined installed-cost overrides where a defensible material/labor split is unavailable.
- **Documentation status:** the older `architecture.md` statement that CADENCE was inaccessible is superseded by this local audit. Compatibility, attribution, and policy approval remain unresolved; source inspection is not regression validation.

## Prioritized integration roadmap

1. **Approve property-damage and loss-of-use scope.** Resolve timing, terminal convention, repair basis, geographic selection, and stream boundaries. Identify supported non-roof building/contents consequences and exposure values through the existing research layer. Verify how a roof upgrade changes those losses and prevent overlap with roof repair/replacement. Keep community-level FEMA property-risk estimates separate from attributable asset-level benefits until a defensible method is established.
2. **Adapt existing inputs.** Define CADENCE-shaped event/state/cost interfaces and configurable read-only source paths. Preserve mapping versions, source hashes, financial conventions, and completeness. Keep CADENCE responsible for production state.
3. **Connect disposal and loss of use.** Replace hard-coded pilot events with generated removal events, track removed material across replacements, and reuse mass/fee logic. Monetize supported HAZUS expected downtime with deterministically selected housing rates; do not invent a new hazard-integration policy.
4. **Build the contribution report.** For each asset, decision year, option, and component, report baseline PV, option PV, contribution, source, and completeness. Use `contribution = baseline_component_PV - option_component_PV`; positive favors the upgrade. Represent terminal value as a signed cost credit so all contributions sum to `baseline_NPC - option_NPC`. Keep unsupported casualty attribution outside the decision total. Export an auditable table before visualization.
5. **Validate and prepare integration.** Test nonzero discounting, horizon boundaries, remaining-life/maintenance inputs, changed removed materials, geography ambiguity, missing versus disabled streams, and double-counting boundaries. Reconcile component sums to total NPV and compare equivalent inputs against CADENCE with explicit terminal-policy adjustments. Preserve uncertainty and sensitivity results. Propose production integration only after reconciliation and approval.

## Approved implementation progress

Following user approval, the component-reporting and generated-disposal-event implementation is authorized on `feature/cost-driver-analysis`. It retains lifecycle discounting, baseline comparisons, and terminal credits, and delegates disposal pricing to unmodified CADENCE source through an opt-in read-only subprocess bridge. See [report contracts and reproduction](cost_driver_report.md).

The mapping CSVs required for CADENCE official-class consolidation are absent from the current workspace. The pilot therefore uses exact shared-source material subtypes; the approved-mapping adapter fails closed when its files are missing. No mapping or physical service-life policy is invented. Existing financial/EUL pilot assumptions remain explicitly illustrative.

The next modeling priorities are property damage beyond the roof, contents damage, and loss of use. [Casualty-risk research](casualty_research_plan.md) is deferred. Community baseline risk stays outside attributable upgrade benefits until the evidence and method are approved. The user has authorized committing and pushing this repository's reviewed changes on `feature/cost-driver-analysis`; sibling repositories remain read-only.

## Loss-of-use implementation assumptions

On November 3, 2026 the user confirmed configurable geography/housing size with a Durham/two-bedroom demonstration; storm-related temporary housing before insurance; validated HAZUS-derived annual expected displacement days; and documented conversion of the shared 2025 housing rate to a 2026 dollar base with constant real rates afterward. The detailed scope and remaining source-validation requirements are recorded in [assumptions_register.md](assumptions_register.md#loss-of-use-scope-confirmed-november-3-2026).

The user holds the large HAZUS dataset in Duke Box. The supplied `iecc2021/1A/age_01` partition is accessible and has been inspected read-only. It contains 7,160 loss-of-use curves, 293,560 selected response points, wind support 50–250 mph, and raw responses 0–720. Source metadata identifies Hazus 6.1, `HazusWindDamFunctions_Hazus61.xlsx` / `huDamLossFun`, and transformation `recursive-horizontal-v1`. Occupancy is null on the loss-of-use curve rows and no explicit response-unit field is present. Source definitions and applicability therefore remain prerequisites to scientific interpretation; 1A/age 1 is a source sample rather than a confirmed Durham scenario.

The user subsequently clarified that upstream repositories will provide the required inputs and retain their calculations. The consumer-side adapter now accepts validated annual displacement days for optional housing valuation, or already-valued annual housing costs for direct attachment. It reuses the existing consequence monetization and NPV machinery; it does not implement hazard integration or recreate climate/state pipelines. See [loss_of_use_integration.md](loss_of_use_integration.md) for the proposed versioned Parquet and provenance contracts.

The housing conversion factor and the validated annual input export are still pending. Unit tests use explicitly synthetic fixtures; no HAZUS-derived loss-of-use NPV or replacement chart has been published. Source inspection output is recorded locally under `outputs/loss_of_use_inspection/`.

## Autonomous full-component extension — November 4, 2026

The user's new written assignment explicitly authorizes interior/contents damage
research and implementation, all-component lifecycle integration, Parquet exchange,
sensitivity analysis, and incremental commits/pushes on the existing development
branch. It supersedes the earlier narrow implementation scope and per-commit
approval wording above; all sibling repositories remain read-only.

The Portfolio Mapping repository was inspected at tree
`0392d17dbacc9076174850dc2cdcbc0f0bc049d5`; see
[verified compatibility findings](portfolio_compatibility.md). The thesis website
returned 403, after which the user supplied the original PDF. Its propagation
relationships and printed p42 damage equations are now used in a bounded,
explicitly provisional single-story model. This is not a complete replication or
calibration of FPHLM.

`analysis.py` extends the existing financial engine with a separate optional
interior stream, complete source-aware v1 exports, and upstream event/terminal
inputs. `cadence_exchange.py` translates inspected CADENCE annual-analysis fields
without rebuilding physical state. `demo.py` generates all five pathways using
actual shared disposal/housing anchors and conspicuously synthetic remaining
inputs. `sensitivity.py` provides endpoint and seeded joint assumption cases.
See [reproduction and interfaces](lifecycle_exchange_v1.md).

The existing 2026 housing conversion and validated annual HAZUS input dependencies
remain unresolved. The new demonstration uses 2024 real dollars and explicitly
labels its equal-dollar 2025 housing proxy. It does not replace the earlier
consumer adapter's requirement for documented production conversion and approved
annual days. Remaining production blockers are calibrated rain/breach/capacity
and exposure inputs, approved material/scenario mappings, nonoverlapping upstream
loss channels, and horizon/repair/terminal reconciliation. No production dashboard,
stock-flow state or adoption logic was changed.

## Final decisions and adjustable model — December 4, 2026

The user answered the outstanding questions in session; see [FINAL_DECISIONS.md](FINAL_DECISIONS.md),
which supersedes conflicting scope above. In short: match CADENCE financial conventions
(2026–2050, 2% real, no terminal credit), use 2026 dollars via CPI-U, keep CADENCE roof
repair, and add interior and contents damage through a HAZUS-calibrated
[wind-to-water bridge](wind_water_bridge.md). Loss of use uses HAZUS days × HUD rates,
storm-repair debris disposal is added, and the hazard is CADENCE's GEV with its tail.
The model is configured by scenario files for any houses and localities (`scenario.py`,
`model.py`); Durham is the example. When in doubt, align with CADENCE_Portfolio_Mapping and
keep it simple. Findings for CADENCE owners (GEV gust magnitude, fragility loader cast bug)
are recorded in the decisions file.
