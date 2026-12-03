"""Loaders: conservative regridding of counts between offset grids."""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from mh_hazards.loaders import regrid_conservative  # noqa: E402


class Target:
    def __init__(self, x, y):
        self.x, self.y = np.asarray(x, float), np.asarray(y, float)
        self.dx, self.dy = self.x[1] - self.x[0], self.y[1] - self.y[0]


class RegridTests(unittest.TestCase):
    def test_totals_kept_and_split_by_overlap(self):
        src_x, src_y = np.array([0.0, 50.0, 100.0]), np.array([0.0, 50.0])
        a = np.zeros((1, 2, 3))
        a[0, 0, 1] = 100                                   # one source cell
        out = regrid_conservative(a, src_x, src_y, Target([25.0, 75.0, 125.0], [-12.5, 37.5]))  # offset by half / quarter cell
        self.assertAlmostEqual(float(np.nansum(out)), 100.0, places=4)
        self.assertAlmostEqual(float(out[0, 0, 0]), 100 * 0.5 * 0.75, places=4)  # half in x, three quarters in y

    def test_missing_cells(self):
        src = np.array([0.0, 50.0])
        a = np.array([[[np.nan, 10.0], [np.nan, np.nan]]])
        out = regrid_conservative(a, src, src, Target([-25.0, 25.0], [0.0, 50.0]))
        self.assertTrue(np.isnan(out[0, 0, 0]))            # only missing source cells overlap it
        self.assertAlmostEqual(float(out[0, 0, 1]), 5.0)   # half of the valid 10; the missing half adds nothing

    def test_same_cell_size_required(self):
        with self.assertRaises(ValueError):
            regrid_conservative(np.zeros((1, 2, 2)), [0.0, 50.0], [0.0, 50.0], Target([0.0, 25.0], [0.0, 25.0]))


if __name__ == "__main__":
    unittest.main()
