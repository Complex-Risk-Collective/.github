"""Episode builder rules: thresholds, time windows, merge gaps, missing data, minimum duration, sweeps."""
import sys
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mh_hazards.episodes import build_episodes, episode_mask, sweep  # noqa: E402
from mh_hazards.registry import HazardDefinition  # noqa: E402

NAN = np.nan
TIMES = pd.date_range("2024-06-01", periods=12, freq="h")


def definition(**kw):
    doc = {
        "id": "test_hazard", "version": 1, "status": "provisional", "label": "Test", "family": "terrestrial",
        "variable": {"name": "x", "units": "u"}, "cell_aggregation": "max",
        "time_window": {"length": "1h", "statistic": "max"},
        "threshold": {"type": "absolute", "op": ">=", "value": 10},
        "merge_gap": "0h", "min_duration": "1h", "region": "CONUS",
    }
    for k, v in kw.items():
        doc[k] = v
    return HazardDefinition(doc)


def series(*vals):
    """One cell: (T, 1) array padded with zeros to 12 steps."""
    v = list(vals) + [0] * (12 - len(vals))
    return np.array(v, float)[:, None]


class EpisodeRuleTests(unittest.TestCase):
    def test_runs_become_episodes_with_stats(self):
        eps = build_episodes(series(0, 12, 15, 0, 0, 11), TIMES, definition())
        self.assertEqual(len(eps), 2)
        first = eps.iloc[0]
        self.assertEqual(first["start"], TIMES[1])
        self.assertEqual(first["end"], TIMES[3])                # exclusive end
        self.assertEqual(first["duration_h"], 2)
        self.assertEqual(first["peak_value"], 15)
        self.assertEqual(first["peak_time"], TIMES[2])
        self.assertAlmostEqual(first["exposure"], (12 - 10) + (15 - 10))

    def test_merge_gap_joins_runs(self):
        v = series(12, 0, 0, 12)
        self.assertEqual(len(build_episodes(v, TIMES, definition(merge_gap="1h"))), 2)
        eps = build_episodes(v, TIMES, definition(merge_gap="2h"))
        self.assertEqual(len(eps), 1)
        self.assertEqual(eps.iloc[0]["duration_h"], 4)
        self.assertEqual(eps.iloc[0]["n_exceeding_steps"], 2)

    def test_missing_data_blocks_merging_unless_bridged(self):
        v = series(12, NAN, 12)
        self.assertEqual(len(build_episodes(v, TIMES, definition(merge_gap="3h"))), 2)
        self.assertEqual(len(build_episodes(v, TIMES, definition(merge_gap="3h", bridge_missing=True))), 1)

    def test_min_duration_drops_short_episodes(self):
        v = series(12, 0, 12, 12, 12)
        eps = build_episodes(v, TIMES, definition(min_duration="2h"))
        self.assertEqual(len(eps), 1)
        self.assertEqual(eps.iloc[0]["start"], TIMES[2])

    def test_low_direction(self):
        v = np.full((12, 1), 5.0)
        v[1] = 1
        eps = build_episodes(v, TIMES, definition(threshold={"type": "absolute", "op": "<=", "value": 2}))
        self.assertEqual(len(eps), 1)
        self.assertEqual(eps.iloc[0]["peak_value"], 1)
        self.assertAlmostEqual(eps.iloc[0]["exposure"], 1)

    def test_percentile_is_strict_and_per_cell(self):
        # mostly-zero cell: its p50 is 0, and zero must not count as exceeding it
        v = np.column_stack([series(0, 0, 3)[:, 0], np.arange(12.0)])
        mask = episode_mask(v, TIMES, definition(threshold={"type": "percentile", "op": ">=", "percentile": 50}))
        self.assertEqual(mask[:, 0].sum(), 1)
        self.assertEqual(mask[:, 1].sum(), 6)      # p50 of 0..11 is sorted[floor(0.5 * 11)] = 5; 6..11 exceed

    def test_percentile_floor(self):
        v = np.arange(12.0)[:, None]
        d = definition(threshold={"type": "percentile", "op": ">=", "percentile": 50, "floor": 9})
        self.assertEqual(episode_mask(v, TIMES, d)[:, 0].sum(), 3)   # 9, 10, 11

    def test_time_window_sum(self):
        d = definition(time_window={"length": "3h", "statistic": "sum"})
        eps = build_episodes(series(4, 4, 4), TIMES, d)   # 3-h sums: 4, 8, 12, 8, 4 -> only step 2 reaches 10
        self.assertEqual(len(eps), 1)
        self.assertEqual(eps.iloc[0]["start"], TIMES[2])
        self.assertEqual(eps.iloc[0]["peak_value"], 12)

    def test_every_row_carries_the_definition(self):
        d = definition()
        eps = build_episodes(series(12), TIMES, d)
        self.assertEqual(eps.iloc[0]["definition_id"], "test_hazard")
        self.assertEqual(eps.iloc[0]["definition_version"], 1)
        self.assertEqual(eps.iloc[0]["definition_hash"], d.hash)

    def test_grid_shaped_input(self):
        v = np.zeros((12, 2, 3))
        v[2:4, 1, 2] = 20
        eps = build_episodes(v, TIMES, definition())
        self.assertEqual((eps.iloc[0]["iy"], eps.iloc[0]["ix"], eps.iloc[0]["cell_id"]), (1, 2, 5))

    def test_region_mask(self):
        v = np.full((12, 2), 20.0)
        eps = build_episodes(v, TIMES, definition(), region_mask=np.array([True, False]))
        self.assertEqual(set(eps["cell_id"]), {0})


class SweepTests(unittest.TestCase):
    def test_every_combination_tagged(self):
        v = series(12, 0, 0, 25)
        eps, summary = sweep(v, TIMES, definition(), thresholds=[10, 20], merge_gaps=["0h", "2h"])
        self.assertEqual(len(summary), 4)
        by = summary.set_index(["threshold_value", "merge_gap_h"])["n_episodes"].to_dict()
        self.assertEqual(by, {(10, 0.0): 2, (10, 2.0): 1, (20, 0.0): 1, (20, 2.0): 1})
        self.assertTrue((eps["definition_id"] == "test_hazard").all())
        self.assertTrue((eps["definition_version"] == 1).all())
        self.assertIn("threshold", set(",".join(eps["overridden"]).split(",")))


if __name__ == "__main__":
    unittest.main()
