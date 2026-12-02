"""The project's analysis grid: regular 50 km cells in EPSG:5070 (CONUS Albers), x/y in metres."""

import os
from pathlib import Path

os.environ.setdefault("PROJ_NETWORK", "OFF")  # a failed datum-grid download returns inf coordinates

import numpy as np
import xarray as xr
from pyproj import Transformer
from scipy.spatial import cKDTree

PROJECT_DIR = Path(__file__).resolve().parents[2]
CRS = "EPSG:5070"


class Grid:
    """Cell centres (x, y), spacing, and lon/lat <-> cell helpers. Arrays are (y, x), y south to north."""

    def __init__(self, path):
        self.path = Path(path)
        ds = xr.open_dataset(self.path)
        self.x = ds["x"].values.astype(float)
        self.y = ds["y"].values.astype(float)
        ds.close()
        self.dx = float(self.x[1] - self.x[0])
        self.dy = float(self.y[1] - self.y[0])
        self.nx, self.ny = len(self.x), len(self.y)
        self.XX, self.YY = np.meshgrid(self.x, self.y)
        self.to_albers = Transformer.from_crs("EPSG:4326", CRS, always_xy=True)
        self.to_lonlat = Transformer.from_crs(CRS, "EPSG:4326", always_xy=True)

    @property
    def name(self):
        return self.path.stem

    @property
    def shape(self):
        return (self.ny, self.nx)

    def nearest_point_index(self, lon, lat, max_km):
        """For each cell, the index of the nearest source point, or -1 when none is within max_km."""
        px, py = self.to_albers.transform(np.asarray(lon, float), np.asarray(lat, float))
        dist, idx = cKDTree(np.column_stack([px, py])).query(np.column_stack([self.XX.ravel(), self.YY.ravel()]), k=1)
        return np.where(dist <= max_km * 1000, idx, -1).reshape(self.shape)

    def lonlat_to_cell(self, lon, lat):
        """(ix, iy, inside) for points; ix/iy are clipped, use `inside` to drop points off the grid."""
        x, y = self.to_albers.transform(np.asarray(lon, float), np.asarray(lat, float))
        ix = np.rint((x - self.x[0]) / self.dx).astype(int)
        iy = np.rint((y - self.y[0]) / self.dy).astype(int)
        ok = (ix >= 0) & (ix < self.nx) & (iy >= 0) & (iy < self.ny)
        return np.clip(ix, 0, self.nx - 1), np.clip(iy, 0, self.ny - 1), ok

    def cell_centres_lonlat(self):
        return self.to_lonlat.transform(self.XX, self.YY)

    def cell_corners_lonlat(self):
        """(ny+1, nx+1, 2) lon/lat of cell corners."""
        cx = np.concatenate([self.x - self.dx / 2, [self.x[-1] + self.dx / 2]])
        cy = np.concatenate([self.y - self.dy / 2, [self.y[-1] + self.dy / 2]])
        CX, CY = np.meshgrid(cx, cy)
        lon, lat = self.to_lonlat.transform(CX, CY)
        return np.stack([lon, lat], axis=-1)

    def cell_boxes(self):
        """Shapely boxes for every cell, flattened in (y, x) order."""
        import shapely
        return shapely.box(self.XX.ravel() - self.dx / 2, self.YY.ravel() - self.dy / 2,
                           self.XX.ravel() + self.dx / 2, self.YY.ravel() + self.dy / 2)

    def same_as(self, x, y):
        return len(x) == self.nx and len(y) == self.ny and np.allclose(x, self.x) and np.allclose(y, self.y)
