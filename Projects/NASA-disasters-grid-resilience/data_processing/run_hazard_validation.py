"""Validation step 1 on real data: hazard episodes vs Eagle-I outage episodes, for each case below.

    cd Projects/NASA-disasters-grid-resilience
    python data_processing/run_hazard_validation.py                          # every case, weather grid
    python data_processing/run_hazard_validation.py gannon_2024              # one case
    python data_processing/run_hazard_validation.py --grid conus_50km_v1     # on the v1 grid

For every hazard definition in a case it writes outputs/validation/<grid>/<case>/<definition>/:
    sweep.csv               one row per threshold x merge-gap combination: hit and attribution rates, the
                            whole-day-shifted baseline (mean, 5-95 %), lift and empirical p-value
    join_sensitivity.csv    the base definition under other join windows (distance, lag)
    hazard_episodes.csv     base definition: every hazard episode, whether an outage followed, how soon, how big
    impact_episodes.csv     every outage episode and whether a hazard episode preceded it
    sweep_hit_rate.png, sweep_attribution.png
and outputs/validation/<grid>/<case>/summary.csv (all definitions' sweep rows together).

Descriptive only (see src/mh_hazards/validation.py): impact data is one evaluation source, not a sufficient
validation target, and these rates should not alone select a threshold.
"""

import sys
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT / "src"))

import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

from mh_hazards.catalog import load_catalog  # noqa: E402
from mh_hazards.episodes import build_episodes  # noqa: E402
from mh_hazards.loaders import load, region_mask, states_frame  # noqa: E402
from mh_hazards.registry import load_registry  # noqa: E402
from mh_hazards.validation import JoinSpec, Join, coverage_mask, evaluate, plot_sweep, validate_sweep  # noqa: E402

GRID = "conus_50km_weather"  # the hazard explorer's default grid; --grid picks another
IMPACT = {"dataset": "eaglei_2024", "opts": {"var": "customers_out"}, "definition": "power_outage_eaglei@v1"}
JOIN = JoinSpec(radius_km=50, lead_h=1, lag_h=6, min_coverage=0.5)
JOIN_SENSITIVITY = [JoinSpec(radius_km=r, lead_h=1, lag_h=l) for r in (0, 50, 100) for l in (3, 6, 12)]
N_SHIFTS = 50

CASES = {
    "june_2024": {
        "start": "2024-06-01 00:00", "end": "2024-06-30 23:00",
        "hazards": [
            {"dataset": "geoe_noaa_2024_jun", "opts": {"match_km": 75}, "definition": "geoelectric_noaa@v1",
             "thresholds": [100, 250, 500, 1000], "merge_gaps": ["0h", "3h"]},
            {"dataset": "fire_events", "opts": {}, "definition": "wildfire_event_area@v1",
             "thresholds": [1, 5, 20], "merge_gaps": ["0h"]},
            {"dataset": "weather_2024_jun", "opts": {"var": "MESH_Max_60min_00.50"}, "definition": "large_hail_mesh@v2",
             "thresholds": [19, 25.4, 38, 50.8], "merge_gaps": ["0h", "2h"]},
            {"dataset": "weather_2024_jun", "opts": {"var": "i10fg"}, "definition": "damaging_gust@v2",
             "thresholds": [20, 25, 30], "merge_gaps": ["0h", "2h"]},
            {"dataset": "weather_2024_jun", "opts": {"var": "MultiSensor_QPE_01H_Pass2_00.00"}, "definition": "heavy_rain_1h@v2",
             "thresholds": [25, 50, 75], "merge_gaps": ["0h", "2h"]},
            {"dataset": "weather_2024_jun", "opts": {"var": "RotationTrackML60min_00.50"}, "definition": "rotation_track@v2",
             "thresholds": [10, 20, 30], "merge_gaps": ["0h", "2h"]},
        ],
    },
    "gannon_2024": {
        "start": "2024-05-08 00:00", "end": "2024-05-15 23:00",
        "hazards": [
            {"dataset": "geoe_noaa_2024_may", "opts": {"match_km": 75}, "definition": "geoelectric_noaa@v1",
             "thresholds": [250, 500, 1000, 2000], "merge_gaps": ["0h", "3h"]},
            {"dataset": "swdi_2024_may_hail", "opts": {"field": "MAXSIZE", "stat": "max"}, "definition": "large_hail_radar@v1",
             "thresholds": [0.75, 1.0, 1.5, 2.0], "merge_gaps": ["0h", "2h"]},
            {"dataset": "swdi_2024_may_tvs", "opts": {"stat": "count"}, "definition": "tornado_signature@v1",
             "thresholds": [1, 2, 5], "merge_gaps": ["0h", "2h"]},
        ],
    },
}


def run_case(name, case, catalog, registry, grid, conus, grid_key):
    hours = pd.date_range(case["start"], case["end"], freq="h")
    out = PROJECT / "outputs" / "validation" / grid_key / name
    out.mkdir(parents=True, exist_ok=True)
    print(f"\n== {name} on {grid_key}: {hours[0]} → {hours[-1]} ({len(hours)} h)")

    impact_def = registry.get(IMPACT["definition"], allow_draft=True)
    impact_values, note = load(catalog.dataset(IMPACT["dataset"]), hours, grid, **IMPACT["opts"])
    coverage = coverage_mask(impact_values, JOIN.min_coverage) & conus.ravel()
    impact_eps = build_episodes(impact_values, hours, impact_def, conus, grid)
    print(f"   impact: {impact_def.ref}: {len(impact_eps):,} outage episodes in {impact_eps['cell_id'].nunique():,} cells; "
          f"{int(coverage.sum()):,} covered cells | {note}")
    impact_eps.to_csv(out / "impact_episodes_all.csv", index=False)

    summaries = []
    for hz in case["hazards"]:
        hdef = registry.get(hz["definition"], allow_draft=True)
        d_out = out / hdef.id
        d_out.mkdir(exist_ok=True)
        values, note = load(catalog.dataset(hz["dataset"]), hours, grid, **hz["opts"])
        t0 = time.time()
        sweep = validate_sweep(values, hours, hdef, impact_eps, impact_def, grid, coverage, JOIN, conus,
                               thresholds=hz["thresholds"], merge_gaps=hz["merge_gaps"], n_shifts=N_SHIFTS)
        sweep.to_csv(d_out / "sweep.csv", index=False)
        summaries.append(sweep)

        hazard_eps = build_episodes(values, hours, hdef, conus, grid)
        sens = []
        for spec in JOIN_SENSITIVITY:
            sens.append(evaluate(Join(hazard_eps, impact_eps, grid, hours, spec, coverage), hdef, impact_def, N_SHIFTS))
        pd.DataFrame(sens).to_csv(d_out / "join_sensitivity.csv", index=False)

        h_tab, i_tab = Join(hazard_eps, impact_eps, grid, hours, JOIN, coverage).tables()
        prov = {f"impact_{k}": v for k, v in impact_def.provenance_columns().items() if k.startswith("definition")}
        h_tab.assign(**prov, join_radius_km=JOIN.radius_km, join_lead_h=JOIN.lead_h, join_lag_h=JOIN.lag_h).to_csv(
            d_out / "hazard_episodes.csv", index=False)
        i_tab.assign(**{f"hazard_{k}": v for k, v in hdef.provenance_columns().items() if k.startswith("definition")}).to_csv(
            d_out / "impact_episodes.csv", index=False)

        for rate, fname in (("hazard_hit_rate", "sweep_hit_rate.png"), ("impact_attribution_rate", "sweep_attribution.png")):
            fig, ax = plt.subplots(figsize=(6.4, 4))
            plot_sweep(sweep, rate=rate, ax=ax, title=f"{hdef.ref} vs {impact_def.ref} · {name}\n"
                       f"within {JOIN.radius_km:g} km, outage starting {JOIN.lead_h:g} h before to {JOIN.lag_h:g} h after")
            fig.tight_layout()
            fig.savefig(d_out / fname, dpi=130)
            plt.close(fig)

        base = sweep[(sweep["hazard_threshold_value"] == hdef.threshold.get("value")) & (sweep["hazard_merge_gap_h"] == hdef.merge_gap_h)]
        b = base.iloc[0] if len(base) else sweep.iloc[0]
        print(f"   {hdef.ref:26s} {len(sweep)} combos in {time.time() - t0:.1f}s | at {hdef.ref.split("@")[1]}: {int(b['n_evaluable'])}/{int(b['n_hazard_episodes'])} evaluable, "
              f"hit {b['hazard_hit_rate']:.2f} vs baseline {b['hazard_hit_rate_baseline_mean']:.2f} "
              f"[{b['hazard_hit_rate_baseline_p05']:.2f}-{b['hazard_hit_rate_baseline_p95']:.2f}], "
              f"lift {b['hazard_hit_rate_lift']:.2f}, p {b['hazard_hit_rate_p_value']:.2f} ({int(b['n_baseline_shifts'])} shifts)")
    pd.concat(summaries, ignore_index=True).to_csv(out / "summary.csv", index=False)
    print(f"   wrote {out.relative_to(PROJECT)}/")


if __name__ == "__main__":
    args = sys.argv[1:]
    grid_key = GRID
    if "--grid" in args:
        i = args.index("--grid")
        grid_key = args[i + 1]
        del args[i:i + 2]
    targets = args or list(CASES)
    unknown = [t for t in targets if t not in CASES]
    if unknown:
        sys.exit(f"unknown case(s) {unknown}; choose from {list(CASES)}")
    catalog, registry = load_catalog(), load_registry()
    errors, _ = registry.check()
    if errors:
        sys.exit("hazard definition registry has errors:\n  " + "\n  ".join(errors))
    grid = catalog.grid(grid_key)
    conus = region_mask("CONUS", grid, states_frame(catalog))
    for t in targets:
        run_case(t, CASES[t], catalog, registry, grid, conus, grid_key)
