"""Validation join: distance and timing windows, coverage, shifted baseline, provenance."""
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mh_hazards.episodes import build_episodes  # noqa: E402
from mh_hazards.registry import HazardDefinition  # noqa: E402
from mh_hazards.validation import Join, JoinSpec, evaluate, neighbour_offsets, shift_days  # noqa: E402

T = 24 * 10
TIMES = pd.date_range("2024-06-01", periods=T, freq="h")


class FakeGrid:
    nx, ny, dx = 4, 3, 50_000.0


def definition(id_, value=1.0, merge="0h"):
    return HazardDefinition({
        "id": id_, "version": 1, "status": "provisional", "label": id_, "family": "terrestrial",
        "variable": {"name": "x", "units": "u"}, "cell_aggregation": "max",
        "time_window": {"length": "1h", "statistic": "max"},
        "threshold": {"type": "absolute", "op": ">=", "value": value},
        "merge_gap": merge, "min_duration": "1h", "region": "CONUS",
    })


HAZ, IMP = definition("hazard_x"), definition("impact_y", merge="1h")


def cube():
    return np.zeros((T, FakeGrid.ny * FakeGrid.nx))


def run(h, i, spec=JoinSpec(), coverage=None):
    he = build_episodes(h, TIMES, HAZ)
    ie = build_episodes(i, TIMES, IMP)
    cov = np.ones(FakeGrid.ny * FakeGrid.nx, bool) if coverage is None else coverage
    return Join(he, ie, FakeGrid(), TIMES, spec, cov)


class JoinTests(unittest.TestCase):
    def test_lag_window(self):
        h, i = cube(), cube()
        h[100:103, 5] = 1          # hazard 100-103 h
        i[107, 5] = 1              # impact starts 4 h after the hazard ends
        self.assertEqual(run(h, i, JoinSpec(lag_h=6)).rates()["hazard_hit_rate"], 1.0)
        self.assertEqual(run(h, i, JoinSpec(lag_h=3)).rates()["hazard_hit_rate"], 0.0)

    def test_lead_window(self):
        h, i = cube(), cube()
        h[100:103, 5] = 1
        i[97:110, 5] = 1           # outage already running 3 h before the hazard: not started by it
        self.assertEqual(run(h, i, JoinSpec(lead_h=1)).rates()["hazard_hit_rate"], 0.0)
        self.assertEqual(run(h, i, JoinSpec(lead_h=3)).rates()["hazard_hit_rate"], 1.0)

    def test_distance(self):
        h, i = cube(), cube()
        h[100, 5] = 1              # cell (1, 1)
        i[101, 6] = 1              # cell (1, 2), 50 km away
        self.assertEqual(run(h, i, JoinSpec(radius_km=50)).rates()["hazard_hit_rate"], 1.0)
        self.assertEqual(run(h, i, JoinSpec(radius_km=0)).rates()["hazard_hit_rate"], 0.0)
        self.assertEqual(len(neighbour_offsets(FakeGrid(), 50)), 5)    # centre + 4 edge neighbours
        self.assertEqual(len(neighbour_offsets(FakeGrid(), 75)), 9)    # + diagonals (70.7 km)

    def test_uncovered_cells_are_not_evaluable(self):
        h, i = cube(), cube()
        h[100, 0] = 1
        h[100, 11] = 1
        cov = np.zeros(12, bool)
        cov[11] = True
        r = run(h, i, JoinSpec(radius_km=0), cov).rates()
        self.assertEqual((r["n_hazard_episodes"], r["n_evaluable"]), (2, 1))

    def test_impact_side_and_tables(self):
        h, i = cube(), cube()
        h[100, 5] = 1
        i[101, 5] = 1
        i[200, 5] = 1              # unrelated outage
        j = run(h, i)
        self.assertEqual(j.rates()["impact_attribution_rate"], 0.5)
        ht, it = j.tables()
        self.assertEqual(ht.loc[0, "first_impact_lag_h"], 1)
        self.assertEqual(it["matched"].tolist(), [True, False])


class BaselineTests(unittest.TestCase):
    def test_shift_days_keeps_distance_from_zero(self):
        d = shift_days(TIMES, n_shifts=50, min_shift_days=2)
        self.assertEqual(d.tolist(), list(range(2, 9)))   # 10-day window: 2..8, no repeats

    def test_aligned_impacts_beat_shifted_baseline(self):
        h, i = cube(), cube()
        for day in range(10):      # every day a hazard at 12 h followed by an outage at 13 h, rotating over 3 cells
            c = day % 3
            h[day * 24 + 12, c] = 1
            i[day * 24 + 13, c] = 1
        row = evaluate(run(h, i, JoinSpec(radius_km=0)), HAZ, IMP)
        self.assertEqual(row["hazard_hit_rate"], 1.0)
        # shifts of 2..8 days realign cells only for 3 and 6 days (and wrap-around edge days)
        self.assertGreater(row["hazard_hit_rate_baseline_mean"], 0.1)
        self.assertLess(row["hazard_hit_rate_baseline_mean"], 0.5)
        self.assertGreater(row["hazard_hit_rate_lift"], 2)
        self.assertLess(row["hazard_hit_rate_p_value"], 0.2)
        self.assertEqual(row["hazard_definition_id"], "hazard_x")
        self.assertEqual(row["impact_definition_id"], "impact_y")
        self.assertEqual(row["join_radius_km"], 0)


if __name__ == "__main__":
    unittest.main()
