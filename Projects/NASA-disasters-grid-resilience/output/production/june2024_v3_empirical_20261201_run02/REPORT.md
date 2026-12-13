# June 2024 V3 Multihazard Experiment

A completed 720-hour candidate production experiment, not a validated hazard catalogue. Raw inputs and the legacy production pipeline were not modified.

## Applied Definitions

- Precipitation: V3 cell-maximum hourly QPE >= max(25 mm, June wet-hour p95); wet >=0.1 mm, >=20 supported wet reference hours. One-hour bursts retained; threshold reference is in-sample, not a climatology.
- Gust: V3 cell maximum i10fg >=25.7 m/s, one-hour exceedances retained. Sustained >=17.5 m/s for >=6 consecutive analyses is a separate tag.
- Heat/cold: V3 cell-mean t2m > local June p99 / <p1 of June 2024+2025 mean RTMA, >=3 consecutive hours. Reference thresholds interpolated only inside the legacy grid; no extrapolation into southern V3-only cells. Two years is a short reference, not mature climatology.
- Heatwave/coldwave: daily maximum/minimum of cell-mean temperature beyond reference daily p95/p5 for >=3 days, all 24 daily hours required. Supplemental tags/events, not duplicate MH graph hazards.
- GeoE: interpolated native-minute Ex/Ey magnitude >=100 mV/km for >=5 consecutive minutes; hourly detection also requires >=54 valid minutes. No component-wise max-before-magnitude artifact and no amplitude clipping.
- GeoE support sensitivity: all interpolation vertices have reported observatory distance <=500 km, nobs >=80% of daily p90, no input-roster transition within +/-10 sampled minutes. These provisional gates may remove genuine hazards. Unknown legacy Quality codes are not interpreted as good/bad.
- Wildfire: inventory events >=5 km2 final area, actual positive polygon-cell intersection; source IDs retained. Daily dates/final footprints repeated hourly are not hourly spread observations.
- Weather objects: 8-neighbor hourly patches, one-to-one overlap tracking >=0.25 of smaller patch; branches recorded, no gap bridging, minimum one 50-km cell, no duration cap. Multi-day storm-system aggregation is not substituted for the burst catalogue.
- Compound pairs: actual concurrent same-cell exposure. Candidate cascades: actual same-cell evidence within 3 hours for wind/precip and cold/wind, 6 hours for wind->fire and heat->fire, event intervals non-overlapping. Lag is measured between hourly sample labels; no unlisted-pair fallback and no space-weather cascade assertion.

## Results

| Hazard | Events | Longest Span (h) | Active Cell-Hours |
| --- | ---: | ---: | ---: |
| space_weather | 202 | 8 | 1081 |
| wind | 1171 | 29 | 5217 |
| precipitation | 3600 | 22 | 13584 |
| heat | 883 | 12 | 21973 |
| cold | 500 | 13 | 16676 |
| wildfire | 14 | 360 | 2712 |

Compound event pairs: 331. Candidate directional pairs: 208.

| Link Policy (Same Objects) | Edges | Largest Component | Share |
| --- | ---: | ---: | ---: |
| strict_evidence | 539 | 21 | 0.33% |
| permissive_24_48h_cumulative_footprints | 4359 | 1433 | 22.50% |

No group-span cap was used. This is a controlled link-policy comparison, not a reproduction of the legacy full-period catalogue; threshold effects and object-tracking sensitivity are exported separately.

## Activity Sensitivity

| Hazard | Comparator Cell-Hours | Candidate Cell-Hours |
| --- | ---: | ---: |
| precipitation | 212139 | 13584 |
| wind | 62718 | 5217 |
| heat | 110259 | 21973 |
| cold | 110157 | 16676 |
| space_weather | 4097 | 1081 |

Weather comparators apply old-style percentiles to the same V3 June data with corrected persistence; GeoE comparator is the unscreened branch with the same 100 mV/km threshold.

## Coverage and Scientific Limitations

- V3 contains all 720 June hours on 68 x 110 cells; 3385 cells have positive CONUS overlap.
- Support-screened GeoE usable cell-hours: 442,457 / 2,437,200 (18.2%). Reduced detections partly reflect lost support, not improved physical accuracy.
- CONUS hourly peak GeoE is 1626.5 mV/km unscreened and 1626.5 mV/km screened. The largest value survives: these gates do not establish or solve the largest-pulse validity question.
- Native GeoE input has 1810 absent/invalid minute labels across June. Roster guards are evaluated within daily files; cross-midnight changes are not flagged. Persistence is also broken at midnight (up to four minutes affected).
- Seasonal temperature reference covers 3289/3385 domain cells. Southern cells without the old-grid reference remain unclassified, not non-extreme.
- Legacy GeoE EMTF 2022.12 is used uniformly. Cleaned EMTF 2024.07 exists for only June 28-29 and is compared in geoe_cleaned_comparison.csv, never stitched into the month.
- Observatory-distance metadata are a static proxy, not reconstructed time-varying magnetic support. Roster changes and distance do not establish that a pulse is spurious. The earlier July 8 source issue is outside this June run.
- Fire-directed cascade candidates have daily timestamp uncertainty larger than their six-hour lag. Do not interpret them as resolved causal sequences.
- Heat and cold are local relative anomalies, not automatically damaging heat/cold. No independent known-event truth is loaded, so no precision/recall or causal claims are made.
- Many single-cell/short objects remain; stricter thresholds can fragment events. Review the longest objects and split/merge records before deciding fewer/larger/smaller is better.
- Objects at June boundaries are explicitly censored. Compounding is hourly co-exposure, not necessarily native-time simultaneity; counts are lower bounds under incomplete support.

## Artifacts

- [Five-panel hazard movie](hazards_five_panel.mp4)
- [Two-panel compounding/cascade-indicator movie](multihazards_two_panel.mp4)
- [Interaction matrices](interaction_matrices.png)
- [Coverage and GeoE sensitivity](coverage_and_geoe_sensitivity.png)
- [Event and graph diagnostics](event_and_graph_diagnostics.png)
- snapshots/ contains fixed-date and hazard-peak maps; events.csv and longest_events.csv contain boundary-review candidates.

## Reproduce

```bash
python -m data_processing.june_hazard_experiment --output output/production/june2024_v3_empirical_20261201_new_run
python -m data_processing.plot_june_hazard_experiment --output output/production/june2024_v3_empirical_20261201_new_run
```

Definitions, source sizes/mtimes, code hash, temporal precision, reference limitations, masks, and labels are saved with the run. All numerical cutoffs are project sensitivity choices pending independent event validation.
