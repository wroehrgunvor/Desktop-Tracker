# Local TSP shadow trial: 200-7 × 100-16

This trial asks whether a curve drawn through **measured thermal TSP** results predicts a blind ratio better than the mass-weighted neat-stock baseline. It is not a new Studio model or evidence that the final cargo meets a contract. The scripts read local files; they do not read or update Scylla, place lab orders, or change recipes.

## What to collect
1. Identify the two **retained stock lots**, their source COAs, and the actual preparation basis. For a volume trial record measured stock densities (kg/m³) at the same reference temperature as the volumes. A change of tank contents is a new lot, even with the same tank number.
2. For the proposed series, keep results for the neat stocks (0 and 100% 100-16) and hand blends at 10 and 25% 100-16 as calibration. Hold out 18% and an **independently prepared** repeat at 18%. Use the lab's actual fractions. Don't put either 18% result in calibration. The shape may bend above or below the straight line.
3. Use the same named thermal TSP assay/procedure for every point. Record the certificate, preparation/sample ID, release time and revision. TSA is not a faster substitute for TSP. The supplied HB #2 v5 had **TSA 0.11 wt%, TSP pending**; neither the TSA nor the earlier unspecified 0.17 estimate belongs in the TSP calibration file.
4. Score a representative mixed-tank final composite separately from hand blends. An upper/middle/lower sample while a tank is stratified is not a final composite. If the quantity, procedure, source lots, or number of streams changed, record what happened; do not score it as the frozen binary recipe.

## Freeze, then score
Work on copies of [plan.json](plan.json) and [readings.csv](readings.csv). Fill in the plan's study ID, lot IDs, lab procedure, and measured density information. Use `"basis": "mass"` if the lab weighed the stocks; densities are unnecessary in that case. `target_pct` is the blind percentage of **100-16** on that basis. Set the actual contract limit (default 0.10 wt%). `sample_type` is `hand_blend` or `final_composite`. Use one plan per pair and sample type.

Make `calibration.csv` and `actuals.csv` with the supplied CSV header. On each row enter:
- Both lot IDs (from the trial plan, including on neat-stock rows); actual `stream_count` (1 at the endpoints, 2 in a binary blend); actual percentage and `mass` or `volume` basis.
- `sample_type`: `retained_stock` for endpoints; `hand_blend`, `final_composite` or `level_sample` for other samples as appropriate.
- `sample_id`: stable preparation ID, distinct for independently prepared repeats. Use the same ID for a repeat measurement of the same preparation or a revised COA, not another independent point. `report_ref`: traceable lab certificate/sample reference. `revision`: 1, 2, … within the sample. Retain the earlier rows.
- `reported_at`: when the result was actually available (e.g. `2026-12-05T16:30:00-06:00`), not when it was entered. `assay`: exactly `TSP` for thermal potential sediment. `procedure`: lab designation matching the plan. `value_wt_pct`: reported wt% (e.g., `0.11`, not `0.0011`); pending, ND and numerical bounds are not point observations.

From the project directory, with paths to your working copies:

```powershell
.\.venv\Scripts\python.exe tools\tsp_shadow.py freeze plan.json calibration.csv frozen-lot1.json
.\.venv\Scripts\python.exe tools\tsp_shadow.py score actuals.csv frozen-lot1.json
```

Freeze **before either blind TSP result is known**, using the supplied, already-released calibration results. The command creates a new timestamped prediction file and refuses to overwrite it. Keep it with the original input files. Fill the actuals after the lab releases them. A revision after freeze does not retrospectively change an anchor or turn a previously disclosed result into a blind one. A new measured chemistry panel or new calibration data requires a new prospective study, not editing the freeze file.

## Reading the result
- `linear_mass` mixes the two neat measured TSP values on a mass basis. `local_curve` interpolates piecewise linearly in mass fraction between same-lot calibration knots (including at least one measured interior ratio). Neither extrapolates. No anchors for a new lot means no local prediction for it.
- The result lists predictions, actual range and contributing certificate revisions for each held-out ratio. Bias is **prediction minus measured mean**; bias and MAE are **wt%-points**. Two preparations at 18% are one ratio group for scoring. If even one repeat exceeds the limit against a predicted pass, the group is a false pass; the reverse is a false failure. Equality passes a maximum. Inspect the individual results and their spread.
- Check the number of source-lot pairs, quantified groups, and prediction coverage. Compare **`paired_baseline_vs_curve`** on identical available cases, not just the MAE of the best-covered model. `null` error or coverage means no evidence, not zero error. An optional `error_band_wt_points` is a half-width fixed **before** observing outcomes; the output reports how often it contains all repeats. It is not a calibrated prediction interval.
- For a later-lot evaluation, make a new freeze **before** testing the new lots, using only those lots' already measured anchors. Include both earlier and later freeze files and their results, for example: `score actuals.csv earlier.json later.json --holdout-after 2027-01-01T00:00:00Z`. Read `by_cohort.later_distinct_lots` separately from later groups sharing any earlier source lot. The cutoff should be chosen in advance. A local curve does **not** transfer to unseen stock; a later lot can validate the *procedure* with local anchors, not a universal curve. An anchorless plan documents abstention. Inspect `excluded_by_study` before interpreting metrics.
- Optional `published_grid`: for a blind target only, add a `chemistry` entry containing `pct_100_16`, measured `n_paraffins_wt_pct` and `asphaltenes_wt_pct`, `n_paraffins_method`, `asphaltenes_method`, `source_ref`, `available_at`, `"evidence":"measured"`, `"comparable_to_table3":true` and a `comparability_note` documenting why the stocks and analytical methods are comparable. It uses bilinear interpolation of [Energies, Table 3](https://doi.org/10.3390/en14248422), **only at 55–70 wt% n-paraffins and 0.5–3.5 wt% asphaltenes**. Do not substitute total saturates or assume C5 and C7 asphaltenes are equivalent; if comparability cannot be established, leave chemistry empty. This comparator is not a calibrated local model.

## Viscosity cross-check
For HB #2's 36,900 bbl of 200-7 (10.0 °API, 389.1 cSt at 50°C) and 8,100 bbl of 100-16 (19.2 °API, 51.17 cSt at 50°C), Studio and Platts now give **253.7 cSt** using volume Refutas (+0.8), and **259.0 cSt** using mass ASTM D7152-style (+0.7). The 50°C hand-blend measurement was **251.0 cSt** (+2.7 and +8.0 cSt prediction errors). One sample does not establish a universally better method. For new comparisons retain the temperature and whether a Walther estimate was used. No density or shrinkage correction is part of this pilot.
