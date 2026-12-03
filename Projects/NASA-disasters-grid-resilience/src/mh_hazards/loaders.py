"""Read a catalog dataset onto the analysis grid as an hourly float32 (time, y, x) array.

    load(entry, hours, grid, **opts) -> (array, note)

`entry` is Catalog.dataset(key); `opts` are per-variable options (var, offset, negative_is_zero, field, stat,
match_km). NaN means no data; 0 means observed nothing. Hours follow the team convention: the value labelled
HH covers [HH:00, HH+1:00).
"""

from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

_daily_cache = {}


def _on_grid(ds, grid):
    """Put a dataset with x/y coordinates on the grid (exact match, or nearest-cell regridding)."""
    if grid.same_as(ds["x"].values, ds["y"].values):
        return ds.assign_coords(x=grid.x, y=grid.y), ""
    return ds.interp(x=grid.x, y=grid.y, method="nearest"), f", regridded (nearest) from a {ds.sizes['x']}x{ds.sizes['y']} grid"


def _daily_dataset(entry, hours, grid):
    key = (str(entry["path"]), entry["prefix"], hours[0], hours[-1], grid.name)
    if key in _daily_cache:
        return _daily_cache[key]
    base = Path(entry["path"])
    base = base / "daily" if (base / "daily").exists() else base
    days = pd.date_range(hours[0].normalize(), hours[-1].normalize(), freq="D")
    files = [base / f"{entry['prefix']}_{d:%Y%m%d}.nc" for d in days]
    found = [f for f in files if f.exists()]
    if not found:
        raise FileNotFoundError(f"no {entry['prefix']}_YYYYMMDD.nc files in {base}")
    days = [xr.open_dataset(f) for f in found]
    # a product missing from one day's file (e.g. FLASH QPE on 2024-06-26) becomes NaN for that day
    timed = set().union(*[{v for v in d.data_vars if "time" in d[v].dims} for d in days])
    gaps = {}
    for f, d in zip(found, days):
        for v in sorted(timed - set(d.data_vars)):
            like = next(x[v] for x in days if v in x)
            d[v] = xr.full_like(like.isel(time=0, drop=True), np.nan, dtype="float32").expand_dims(time=d["time"]).assign_attrs(like.attrs)
            gaps.setdefault(v, []).append(f.stem[-8:])
    ds = xr.concat(days, dim="time", data_vars="minimal", coords="minimal", compat="override")
    ds = ds.assign_coords(time=pd.to_datetime(ds["time"].values).floor("h"))
    ds = ds.isel(time=~ds.get_index("time").duplicated())
    ds, regrid = _on_grid(ds, grid)
    ds = ds.reindex(time=hours)
    _daily_cache[key] = (ds, f"{len(found)}/{len(files)} daily files{regrid}", gaps)
    return _daily_cache[key]


def variable_cell_statistic(entry, hours, grid, var=None, **_):
    """How the data summarises a grid cell: the variable's own `cell_statistic` attribute when the files
    carry one (v2.1+ weather products), else the catalog entry's."""
    if entry["kind"] == "daily_grid" and var:
        ds = _daily_dataset(entry, pd.DatetimeIndex(hours), grid)[0]
        if var in ds and "cell_statistic" in ds[var].attrs:
            return ds[var].attrs["cell_statistic"]
    return entry.get("cell_statistic")


def load_daily_grid(entry, hours, grid, var, offset=None, negative_is_zero=False, **_):
    ds, note, gaps = _daily_dataset(entry, hours, grid)
    if var not in ds:
        raise KeyError(f"{var} not in {entry['prefix']} files")
    a = ds[var].transpose("time", "y", "x").values.astype("float32")
    a[a <= -900] = np.nan  # fill values in the team's files
    if negative_is_zero:
        a[a < 0] = 0       # MRMS uses -1 for "nothing detected"
    if offset:
        a += offset
    stat = ds[var].attrs.get("cell_statistic", entry.get("cell_statistic", "?"))
    version = ds.attrs.get("processing_version", entry.get("product_version"))
    missing = f"; missing on {', '.join(gaps[var])} (NaN)" if var in gaps else ""
    return a, f"{var} from {entry['prefix']}{' ' + version if version else ''} ({note}; cell {stat}{missing})"


def _spread_points(values_tp, idx_grid):
    out = np.full((values_tp.shape[0], *idx_grid.shape), np.nan, dtype="float32")
    ok = idx_grid >= 0
    out[:, ok] = values_tp[:, idx_grid[ok]]
    return out


def load_site_nc(entry, hours, grid, var, match_km=75, **_):
    ds = xr.open_dataset(entry["path"])
    da = ds[var].sel(time=slice(hours[0], hours[-1] + pd.Timedelta("59min"))).resample(time="1h").max()
    hourly = pd.DataFrame(da.transpose("time", "site").values, index=pd.DatetimeIndex(da["time"].values)).reindex(hours)
    idx = grid.nearest_point_index(ds["longitude"].values, ds["latitude"].values, match_km)
    return _spread_points(hourly.to_numpy(np.float32), idx), \
        f"{var} hourly max per site ({ds.sizes['site']} sites), nearest site within {match_km} km"


def load_noaa_geoe(entry, hours, grid, match_km=75, **_):
    files = sorted(Path(entry["path"]).glob("*-empirical-EMTF-*.nc"))
    day_set = {f"{d:%Y%m%d}" for d in pd.date_range(hours[0].normalize(), hours[-1].normalize(), freq="D")}
    files = [f for f in files if f.name[:8] in day_set]
    if not files:
        raise FileNotFoundError(f"no NOAA geoelectric files for these dates in {entry['path']}")
    parts, lat, lon = [], None, None
    for fp in files:
        with xr.open_dataset(fp, decode_times=False) as ds:
            ref = pd.Timestamp(str(ds["time"].attrs.get("REFTIME", fp.name[:8])))
            secs = ds["time"].values
            ok = np.isfinite(secs) & (secs >= 0) & (secs < 2 * 86400)  # some minutes carry the netCDF fill value
            t = ref + pd.to_timedelta(secs[ok], unit="s")
            ex, ey = ds["Ex"].values[ok].astype("float32"), ds["Ey"].values[ok].astype("float32")
            for a in (ex, ey):
                a[(a <= -900) | (np.abs(a) > 1e6)] = np.nan
            parts.append(pd.DataFrame(np.hypot(ex, ey), index=pd.DatetimeIndex(t).floor("h")).groupby(level=0).max())
            if lat is None:
                lat = ds["latitude"].values.astype(float)
                lon = ds["longitude"].values.astype(float)
                lon = np.where(lon > 180, lon - 360, lon)
    hourly = pd.concat(parts).groupby(level=0).max().reindex(hours)
    idx = grid.nearest_point_index(lon, lat, match_km)
    n_hours = int(hourly.notna().any(axis=1).sum())
    return _spread_points(hourly.to_numpy(np.float32), idx), \
        f"|E| = hypot(Ex, Ey), hourly max of 1-min values, {len(files)} daily files, {n_hours}/{len(hours)} hours with data"


def load_swdi_points(entry, hours, grid, stat, field=None, **_):
    path = Path(entry["path"])
    if not path.exists():
        raise FileNotFoundError(f"{path} (run the ArcGIS notebook once to download it)")
    df = pd.read_csv(path)
    out = np.zeros((len(hours), grid.ny, grid.nx), "float32")  # no detection = 0, not unknown
    if len(df):
        t = pd.to_datetime(df["ZTIME"], utc=True).dt.tz_convert(None).dt.floor("h")
        ti = hours.get_indexer(t)
        ix, iy, ok = grid.lonlat_to_cell(df["LON"], df["LAT"])
        ok &= ti >= 0
        if stat == "count":
            np.add.at(out, (ti[ok], iy[ok], ix[ok]), 1)
        else:
            v = pd.to_numeric(df[field], errors="coerce").to_numpy("float32")
            np.fmax.at(out, (ti[ok], iy[ok], ix[ok]), v[ok])
    label = "count" if stat == "count" else f"max {field}"
    return out, f"{len(df):,} SWDI records ({path.name}), hourly {label} per cell"


def _overlap_weights(src, dst, step):
    """(len(dst), len(src)) fraction of each source cell (1-D, centres `src`, width `step`) inside each target cell."""
    s0, s1 = src - step / 2, src + step / 2
    d0, d1 = dst - step / 2, dst + step / 2
    ov = np.clip(np.minimum(d1[:, None], s1[None, :]) - np.maximum(d0[:, None], s0[None, :]), 0, None)
    return ov / step


def regrid_conservative(a, src_x, src_y, grid):
    """Re-aggregate counts (time, y, x) from one regular EPSG:5070 grid onto another by area overlap.

    Totals are kept: each source cell's value is split among target cells in proportion to overlap area
    (i.e. assuming it is spread evenly over the cell). Missing source cells contribute nothing; a target cell
    is NaN only when every source cell overlapping it is missing. Both grids must share the cell size.
    """
    step = float(src_x[1] - src_x[0])
    if not (np.isclose(step, grid.dx) and np.isclose(float(src_y[1] - src_y[0]), grid.dy)):
        raise ValueError("conservative regridding needs grids with the same cell size")
    wx = _overlap_weights(np.asarray(src_x, float), grid.x, step)
    wy = _overlap_weights(np.asarray(src_y, float), grid.y, step)
    valid = np.isfinite(a)
    spread = lambda v: wy @ (v @ wx.T)  # (t, ys, xs) -> (t, yt, xt), two matrix products  # noqa: E731
    out = spread(np.where(valid, a, 0.0))
    has = spread(valid.astype(float)) > 0
    return np.where(has, out, np.nan).astype("float32")


def load_eaglei_grid(entry, hours, grid, var="customers_out", **_):
    """Eagle-I outages already mapped onto an analysis grid (15-min); hourly max of the 15-min values.

    On another grid the counts are re-aggregated by area overlap (regrid_conservative), never by nearest cell,
    so customers out are not moved or duplicated."""
    ds = xr.open_dataset(entry["path"])
    da = ds[var].sel(time=slice(hours[0], hours[-1] + pd.Timedelta("59min")))
    if not da.sizes["time"]:
        raise ValueError(f"{entry['path'].name} has no data between {hours[0]} and {hours[-1]}")
    da = da.resample(time="1h").max().reindex(time=hours)  # NaN where every 15-min value is NaN (outside the mapped counties)
    a = da.transpose("time", "y", "x").values.astype("float64")
    regrid = ""
    if not grid.same_as(ds["x"].values, ds["y"].values):
        before = np.nansum(a)
        a = regrid_conservative(a, ds["x"].values, ds["y"].values, grid)
        outside = 1 - np.nansum(a) / before if before else 0.0
        regrid = (f", re-aggregated by area overlap from the {ds.sizes['x']}x{ds.sizes['y']} grid; "
                  f"{outside:.1%} of customer-hours fall outside this grid and are dropped")
    return a.astype("float32"), (f"Eagle-I county reports of {var.replace('_', ' ')}, split across cells by overlap area "
                                 f"({ds.attrs.get('mapping_method', 'gridded')}{regrid}); hourly max of 15-min values")


def load_fire_polygons(entry, hours, grid, **_):
    """Area (km2) of each cell covered by fire-event polygons that are active (start_date..end_date) that hour."""
    import geopandas as gpd
    import shapely

    ev = gpd.read_file(entry["path"]).to_crs("EPSG:5070")
    start = pd.to_datetime(ev["start_date"]).dt.normalize()
    end = pd.to_datetime(ev["end_date"]).dt.normalize() + pd.Timedelta(days=1)  # end_date is inclusive
    ev = ev[(start < hours[-1] + pd.Timedelta(hours=1)) & (end > hours[0])]
    out = np.zeros((len(hours), grid.ny, grid.nx), "float32")
    boxes = grid.cell_boxes()
    tree = shapely.STRtree(boxes)
    for _, row in ev.iterrows():
        cells = tree.query(row.geometry, predicate="intersects")
        if not cells.size:
            continue
        area = shapely.area(shapely.intersection(boxes[cells], row.geometry)) / 1e6
        s, e = pd.Timestamp(row["start_date"]).normalize(), pd.Timestamp(row["end_date"]).normalize() + pd.Timedelta(days=1)
        ti = np.flatnonzero((hours >= s) & (hours < e))
        iy, ix = np.unravel_index(cells, grid.shape)
        out[ti[:, None], iy[None, :], ix[None, :]] += area.astype("float32")[None, :]
    return out, (f"{len(ev)} fire-event polygons active in the window ({Path(entry['path']).name}); "
                 "km2 of the cell inside the event's final perimeter, on every hour from start_date to end_date")


LOADERS = {
    "daily_grid": load_daily_grid, "site_nc": load_site_nc, "noaa_geoe": load_noaa_geoe,
    "swdi_points": load_swdi_points, "eaglei_grid": load_eaglei_grid, "fire_polygons": load_fire_polygons,
}


def load(entry, hours, grid, **opts):
    kind = entry["kind"]
    if kind not in LOADERS:
        raise ValueError(f"no loader for dataset kind {kind!r}")
    return LOADERS[kind](entry, pd.DatetimeIndex(hours), grid, **opts)


# ---------------------------------------------------------------- regions

def states_frame(catalog):
    import geopandas as gpd
    gdf = gpd.read_file(catalog.dataset("states")["path"])
    return gdf[~gdf["STUSPS"].isin(["AK", "HI", "PR", "VI", "GU", "MP", "AS"])].to_crs("EPSG:5070")


def region_mask(region, grid, states, buffer_m=25_000):
    """(ny, nx) bool: cell centres within buffer_m of CONUS, or of the listed states."""
    import shapely
    if region != "CONUS":
        missing = set(region["states"]) - set(states["STUSPS"])
        if missing:
            raise ValueError(f"unknown state codes {sorted(missing)}")
        states = states[states["STUSPS"].isin(region["states"])]
    shape = states.union_all().buffer(buffer_m)
    return shapely.contains_xy(shape, grid.XX, grid.YY)
