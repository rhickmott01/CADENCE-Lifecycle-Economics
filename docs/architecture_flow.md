# 30,000 ft view: CADENCE economics before and after Lifecycle Economics

## Before (main CADENCE)

```mermaid
flowchart LR
  A[Asset: location, roof material, age] --> H[Wind hazard: GEV gusts x climate factor]
  H --> V[HAZUS building-loss ratio by material and age]
  V --> R[Roof repair = roof cost x ratio]
  A --> I[Installed roof cost]
  A --> D[Disposal at replacement: tipping fee x roof mass]
  A --> L[Loss of use: days x housing rate, disconnected]
  R --> N[Annual cost and NPV by scenario]
  I --> N
  D --> N
```

Missing: interior water damage, contents damage, connected loss of use, storm debris,
component attribution, BCR and payback.

## After (with Lifecycle Economics)

```mermaid
flowchart LR
  S[Scenario file: any houses, localities, roof options] --> A[Roof state by year: material, age]
  A --> H[CADENCE GEV gusts x climate factor]
  H --> V[HAZUS curves: building loss, damage states, loss-of-use days]
  V --> R[Roof repair: CADENCE method]
  V --> W[Damage state to roof opening to water]
  W --> IN[Interior damage]
  IN --> C[Contents damage]
  V --> L[Loss of use: HAZUS days x county housing rate]
  V --> SD[Storm debris disposal]
  A --> RD[Replacement disposal + installed cost + maintenance]
  R --> N[Lifecycle NPV engine]
  IN --> N
  C --> N
  L --> N
  SD --> N
  RD --> N
  N --> O[Component NPV, BCR, payback, Parquet for CADENCE dashboard]
```

Plain text:

```
BEFORE                                   AFTER
asset -> wind -> roof damage ratio       scenario (any houses/localities)
      -> roof repair  ----+                -> roof state by year
      -> install cost ----+--> NPV         -> wind (CADENCE) -> HAZUS curves
      -> disposal ---------+                    -> roof repair (CADENCE)
                                                -> water -> interior -> contents   [NEW]
                                                -> loss of use (days x rate)        [CONNECTED]
                                                -> storm debris disposal            [NEW]
                                           -> install + maintenance + replacement disposal
                                           -> NPV by component + BCR + payback      [NEW]
```
