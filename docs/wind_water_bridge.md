# Wind-to-water bridge: interior and contents damage from wind damage

Status: implemented and calibrated to HAZUS (December 4, 2026). Research model; see
the limitations below. Code: `src/cadence_lifecycle/wind_water.py`, `hazard.py`, `model.py`.

## Why

CADENCE values wind damage as *installed roof cost × HAZUS building-loss ratio*.
The large costs that follow a roof breach, such as wet ceilings, walls, floors and cabinets,
ruined contents, and months away from home, were not in the lifecycle comparison.
HAZUS and the Florida Public Hurricane Loss Model both treat these costs as driven by
**water entering through the damaged roof**. They model contents loss as following
interior loss.

## The chain

```
gust (CADENCE GEV x climate factor)
  -> P(damage state | gust, roof material proxy, roof age)        HAZUS damage_slight..total curves
  -> roof opening per damage state (cover loss, deck loss)        Hazus Table 5-44
  -> water in = opening area x equivalent admitted rain depth     one parameter, calibrated
  -> ceiling -> partitions -> contents -> floor reservoirs        Abreu (2019) thesis, existing water.py
  -> interior loss (eq. 2), contents loss from overflow (eq. 3)   existing water.py / contents.py
  -> expectation over damage states, then over CADENCE's return-period masses
```

### 1. Damage states → roof openings

Hazus defines its residential damage states by how much roof cover and roof deck
(sheathing) has failed. The source is the Hazus Hurricane Technical Manual 4.2.3,
Table 5-44, pp. 5-174 to 5-175. We use a representative value from each range;
the table lives in `config/reference/hazus_damage_state_openings.csv`.

| State | Hazus roof cover failure | Hazus roof deck failure | Representative cover / deck used |
| --- | --- | --- | --- |
| 0 None/very minor | ≤ 2% | none | no water entry ("no or very limited water penetration") |
| 1 Minor | 2–15% | none | 8.5% / 0 |
| 2 Moderate | 15–50% | 1–3 panels | 32.5% / 2 panels (4×8 ft) |
| 3 Severe | > 50% | 3 panels – 25% | 75% / midpoint of 3 panels and 25% |
| 4 Destruction | > 50% | > 25% | 100% / 62.5% |

The opening area is `roof area × [deck + (1 − deck) × cover × leakage]`, the existing
`water.py` relationship. Leakage (0.05) is the share of exposed underlayment that admits
water. This mirrors Hazus's `f2` term: small cover losses admit no water because the
underlayment stays intact.

### 2. Interior capacity: 0.25 inch means a full interior loss

For window and door breaches, Hazus states that 0.25 in of water spread uniformly over
the floor area produces a 100% interior loss (HTM 4.2.3 §8.1.4.1). We keep the thesis's
relative reservoir sizes (ceiling 0.5 : partitions 0.3 : contents 1.0 : floor 0.2) and
scale them so their total equals **6.35 mm (0.25 in) over the wetted footprint**.
The wetted footprint is the top-story footprint, i.e. floor area divided by stories.

### 3. Equivalent admitted rain depth: calibrated to HAZUS contents loss

Water volume = opening area × depth (mm = L/m²). The depth bundles rainfall, wind-driven
rain and runoff, none of which are observed here. It is the one free parameter.

Hazus models contents damage as a function of the water that enters (HTM §8.1.4.2):
"damage to contents is highly correlated with damage to the interior… losses are
associated with water entering the building". So we choose the depth at which the chain
reproduces HAZUS's **own contents-loss curve** for the reference asphalt-shingle building
(WSF1). Hazus's residential damage states were developed for asphalt-shingle roofs.
The fit uses the asset's climate zone and terrain, roof ages 1/5/10/15/20/25/30, and
60–200 mph.

The calibration is redone automatically for each house and locality:

| Example asset | Fitted depth | RMSE (contents ratio) | R² |
| --- | ---: | ---: | ---: |
| Durham, Average one-story 1,800 ft² | 26.9 mm | 0.021 | 0.997 |
| Wilmington, Custom two-story 2,600 ft² | 24.8 mm | 0.021 | 0.997 |

The emergent behaviour matches Hazus's qualitative rules. There is no contents damage until
the ceiling and partitions overflow (Hazus: "no contents are damaged until a threshold of 20%
roof cover loss"). Interior loss is complete in the Destruction state (Hazus: interior
replaced at 25% sheathing loss).

### 4. Values exposed

All values come from Hazus tables in `config/reference/` and are converted to 2026 dollars
with CPI-U.

* Building value = floor area × Hazus 6 RES1 replacement cost per ft² for the configured
  construction class, height class and basement (Hazus Inventory Technical Manual Table 6-3,
  2022 $). Example: Average one-story, no basement = $128.20/ft².
* Interior components are shares of building value from the Hazus default one-story cost
  ratios (HTM Table 8-7): Interiors 32% (split ceiling:partitions:floor 15:25:15, an
  assumption), Specialties/cabinets 4%, Electrical 3%.
* Contents = 50% of building value (Hazus Inventory Table 6-10; HTM §8.3.1).
* A county location factor is configurable but not applied (national average) until a
  sourced factor is supplied.

### 5. Hazard integration (unchanged CADENCE policy)

CADENCE integrates return-period damage over annual exceedance probability with
trapezoids and provisional endpoints (AEP 1 → 0 damage; AEP 0 → total damage).
`hazard.cadence_rp_nodes()` rewrites that exactly as eight discrete masses, so every
measure uses the same rule. Tests check it against CADENCE's `integrate_damage_matrix`
(the bridge call) to 1e-14. The total-damage endpoint means certain destruction: full
interior and contents loss, and 720 loss-of-use days, which is the Hazus value at a building
loss ratio of 1 (HTM §8.1.4.3).

## Loss of use

HAZUS `loss_of_use` curves are **days** (HTM §8.1.4.3): recovery times of 0/5/120/360/720
days × displacement multipliers 0/0/0.5/1/1 at building-loss ratios of 0/2/10/50/100%.
Expected days per year are multiplied by the configured county's HUD-derived temporary
housing rate for the configured bedroom count, converted to 2026 dollars.

## What the numbers look like

These are per-storm conditional losses for the Durham example house (2026 $), from the run
table `conditional_loss_curves`.

| Roof | Age | Gust | Roof repair ratio | Interior | Contents | Loss-of-use days |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Asphalt (WSF1) | 15 | 110 mph | 0.22 | $19.7k | $17.3k | 121 |
| Asphalt (WSF1) | 15 | 130 mph | 0.51 | $52.6k | $55.4k | 292 |
| Asphalt (WSF1) | 30 | 130 mph | 0.78 | $82.4k | $97.2k | 456 |
| Metal (SERBL) | 15 | 130 mph | 0.19 | $36.7k | $26.3k | 130 |

Roof repair on a $12k asphalt roof at a ratio of 0.51 is about $6k, so these water-driven
costs are an order of magnitude larger, as intended.

## Limitations to keep visible

* **The local hazard decides everything.** The Durham example's CADENCE GEV gusts are
  37.7–47.6 mph (RP10–RP500), below HAZUS's 50 mph curve support, and its climate factors
  shrink them by a further 7–14%. Expected annual losses are therefore set almost entirely
  by the provisional total-damage endpoint, which is the same for every roof. The upgrade
  benefits are small (see `FINAL_DECISIONS.md`). Coastal Wilmington is similar (RP500 = 75 mph).
* Metal uses CADENCE's SERBL proxy, which is a different building type and not just a
  different roof. Part of any metal–asphalt difference reflects that.
* A single-story water balance applies to the top story. There are no window or door water
  paths, no drying, and no multi-story propagation.
* The admitted depth is calibrated to HAZUS contents, not to observed claims. Interior loss is
  a model prediction and has not been separately validated.
* Synthetic installed and maintenance costs remain labelled in the scenario file.

## Sources

* FEMA, *Hazus Hurricane Model Technical Manual*, Hazus 4.2 SP3 (4.2.3): Table 5-44;
  §8.1.4.1–8.1.4.3; Table 8-7; §8.3.1.
* FEMA, *Hazus Inventory Technical Manual*, Hazus 6.0: Table 6-3; Table 6-10.
* Abreu (2019) thesis, pp. 39–42, eqs. 2–3 (SHA-256 in `assumptions_register.md`).
* Vickery et al. (2006), *HAZUS-MH Hurricane Model Methodology II*, Natural Hazards Review 7(2).
* Pita et al. (2012), interior damage in the Florida Public Hurricane Loss Model, JWEIA.
* BLS CPI-U CUUR0000SA0, retrieved 2026-12-04 (`config/reference/cpi_u_CUUR0000SA0.csv`).
