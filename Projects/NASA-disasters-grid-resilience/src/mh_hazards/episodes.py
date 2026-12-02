"""Episode builder: hazard definition + gridded values -> per-cell episodes.

Steps, per grid cell (the dashboard's app.js applies the same rules, so both give the same episodes):

1. Time window: if the definition's window is longer than one time step, each value becomes the window
   statistic (max/mean/sum/min, NaN ignored) over the trailing window ending at that step.
2. Exceedance: absolute thresholds compare `value op threshold` (>= or <=). Percentile thresholds take the
   cell's own percentile over the analysis window and use a strict comparison (so a mostly-zero cell does
   not "exceed" at zero), plus the optional absolute floor. Missing values never exceed.
3. Merge: two runs of exceeding steps join into one episode when the gap between them is at most
   `merge_gap` and (unless `bridge_missing: true`) every step in the gap has data.
4. Minimum duration: keep episodes whose span (first to last exceeding step, inclusive) is at least
   `min_duration`.

Each episode reports start, end (exclusive), duration, the number of exceeding steps, peak value and time,
mean value and accumulated exposure: the sum over exceeding steps of |value - threshold| x step length,
in units x hours. Every row carries the definition id, version and hash (see HazardDefinition.provenance_columns).
"""

import itertools

import numpy as np
import pandas as pd

EPISODE_COLUMNS = ["cell_id", "iy", "ix", "lat", "lon", "start", "end", "duration_h", "n_exceeding_steps",
                   "peak_value", "peak_time", "mean_value", "exposure", "units"]


def _as_cube(values, times):
    """(T, ny, nx) or (T, n) array (or DataArray with a time dim first) -> (T, N) float array, times, shape."""
    if hasattr(values, "dims"):  # xarray
        if times is None:
            times = pd.DatetimeIndex(values["time"].values)
        values = values.transpose("time", ...).values
    a = np.asarray(values, dtype="float64")
    if a.ndim < 2:
        raise ValueError("values must be (time, ...) with at least one cell")
    times = pd.DatetimeIndex(times)
    if len(times) != a.shape[0]:
        raise ValueError(f"{len(times)} times but {a.shape[0]} time steps")
    steps = np.diff(times.values).astype("timedelta64[s]").astype(float)
    if len(steps) and not np.allclose(steps, steps[0]):
        raise ValueError("times must be evenly spaced")
    return a.reshape(a.shape[0], -1), times, a.shape[1:]


def _step_hours(times):
    return (times[1] - times[0]).total_seconds() / 3600 if len(times) > 1 else 1.0


def apply_window(a, k, stat):
    """Trailing window of k steps (NaN ignored; all-NaN window -> NaN)."""
    if k <= 1:
        return a
    df = pd.DataFrame(a)
    r = df.rolling(k, min_periods=1)
    out = np.array({"max": r.max, "mean": r.mean, "sum": r.sum, "min": r.min}[stat]().to_numpy())
    if stat == "sum":  # rolling().sum() gives 0 for all-NaN windows
        out[df.notna().rolling(k, min_periods=1).sum().to_numpy() == 0] = np.nan
    return out


def cell_percentile(a, pct, op):
    """Per-cell threshold from the cell's sorted valid values (same index rule as the dashboard)."""
    T, N = a.shape
    thr = np.full(N, np.nan)
    q = min(100.0, max(0.0, float(pct))) / 100
    for c in range(N):
        s = np.sort(a[:, c][np.isfinite(a[:, c])])
        n = s.size
        if not n:
            continue
        thr[c] = s[min(n - 1, int(np.floor(q * (n - 1))))] if op == ">=" else s[max(0, int(np.ceil((1 - q) * (n - 1))))]
    return thr


def exceedance(values, times, definition, region_mask=None):
    """(exceeds (T, N) bool, windowed values (T, N), per-cell threshold (N,), times, cell shape)."""
    a, times, shape = _as_cube(values, times)
    dt_h = _step_hours(times)
    a = apply_window(a, int(round(definition.window_h / dt_h)), definition.window_stat)
    t, op, ge = definition.threshold, definition.op, definition.op == ">="
    finite = np.isfinite(a)
    with np.errstate(invalid="ignore"):
        if t["type"] == "percentile":
            thr = cell_percentile(a, t["percentile"], op)
            ex = (a > thr) if ge else (a < thr)
            floor = t.get("floor")
            if floor is not None:
                ex &= (a >= floor) if ge else (a <= floor)
        else:
            thr = np.full(a.shape[1], float(t["value"]))
            ex = (a >= thr) if ge else (a <= thr)
    ex &= finite
    if region_mask is not None:
        ex &= np.asarray(region_mask, bool).ravel()[None, :]
    return ex, a, thr, times, shape


def _runs(idx):
    """Sorted step indices -> list of [first, last] runs of consecutive steps."""
    if not idx.size:
        return []
    breaks = np.flatnonzero(np.diff(idx) > 1)
    starts = np.concatenate([[idx[0]], idx[breaks + 1]])
    ends = np.concatenate([idx[breaks], [idx[-1]]])
    return [[int(s), int(e)] for s, e in zip(starts, ends)]


def _episodes_for_cell(ex_c, valid_c, gap_steps, min_steps, bridge_missing):
    runs = _runs(np.flatnonzero(ex_c))
    merged = []
    for s, e in runs:
        if merged:
            ps, pe = merged[-1]
            gap = s - pe - 1
            if gap <= gap_steps and (bridge_missing or valid_c[pe + 1:s].all()):
                merged[-1][1] = e
                continue
        merged.append([s, e])
    return [(s, e) for s, e in merged if e - s + 1 >= min_steps]


def _gap_min_steps(definition, dt_h):
    gap = int(np.floor(definition.merge_gap_h / dt_h + 1e-9))
    min_steps = max(1, int(np.ceil(definition.min_duration_h / dt_h - 1e-9)))
    return gap, min_steps


def episode_mask(values, times, definition, region_mask=None):
    """(T, N) bool: steps that fall inside an episode (merged gaps included). Same as the dashboard's mask."""
    ex, a, thr, times, shape = exceedance(values, times, definition, region_mask)
    gap, min_steps = _gap_min_steps(definition, _step_hours(times))
    valid = np.isfinite(a)
    out = np.zeros_like(ex)
    for c in np.flatnonzero(ex.any(axis=0)):
        for s, e in _episodes_for_cell(ex[:, c], valid[:, c], gap, min_steps, definition.bridge_missing):
            out[s:e + 1, c] = True
    return out


def build_episodes(values, times=None, definition=None, region_mask=None, grid=None):
    """One row per episode per cell, with the definition's provenance columns on every row."""
    ex, a, thr, times, shape = exceedance(values, times, definition, region_mask)
    dt_h = _step_hours(times)
    step = pd.Timedelta(hours=dt_h)
    gap, min_steps = _gap_min_steps(definition, dt_h)
    valid = np.isfinite(a)
    ge = definition.op == ">="
    nx = shape[-1] if len(shape) == 2 else None
    lon = lat = None
    if grid is not None:
        glon, glat = grid.cell_centres_lonlat()
        lon, lat = glon.ravel(), glat.ravel()
    rows = []
    for c in np.flatnonzero(ex.any(axis=0)):
        for s, e in _episodes_for_cell(ex[:, c], valid[:, c], gap, min_steps, definition.bridge_missing):
            on = np.flatnonzero(ex[s:e + 1, c]) + s
            x = a[on, c]
            k = int(np.argmax(x) if ge else np.argmin(x))
            rows.append({
                "cell_id": int(c), "iy": int(c // nx) if nx else None, "ix": int(c % nx) if nx else None,
                "lat": float(lat[c]) if lat is not None else None, "lon": float(lon[c]) if lon is not None else None,
                "start": times[s], "end": times[e] + step, "duration_h": (e - s + 1) * dt_h,
                "n_exceeding_steps": int(on.size), "peak_value": float(x[k]), "peak_time": times[on[k]],
                "mean_value": float(x.mean()), "exposure": float(np.abs(x - thr[c]).sum() * dt_h),
                "units": definition.doc["variable"]["units"],
            })
    df = pd.DataFrame(rows, columns=EPISODE_COLUMNS)
    prov = definition.provenance_columns()
    for k in reversed(list(prov)):
        df.insert(0, k, [prov[k]] * len(df))
    return df


def summarise(episodes, definition):
    row = dict(definition.provenance_columns())
    row.update({
        "n_episodes": len(episodes), "n_cells": int(episodes["cell_id"].nunique()) if len(episodes) else 0,
        "total_duration_h": float(episodes["duration_h"].sum()) if len(episodes) else 0.0,
        "median_duration_h": float(episodes["duration_h"].median()) if len(episodes) else np.nan,
        "total_exposure": float(episodes["exposure"].sum()) if len(episodes) else 0.0,
    })
    return row


def sweep(values, times=None, definition=None, thresholds=None, merge_gaps=None, min_durations=None,
          time_windows=None, region_mask=None, grid=None):
    """Run every combination of the given parameters in one go.

    Returns (episodes, summary): all episode rows (each tagged with the base definition's id/version/hash and
    the parameters used, plus `overridden`), and one summary row per combination. A parameter left as None
    keeps the definition's own value.
    """
    a, times, shape = _as_cube(values, times)
    a = a.reshape((a.shape[0], *shape))
    grids = [thresholds or [None], merge_gaps or [None], min_durations or [None], time_windows or [None]]
    all_eps, summary = [], []
    for thr, gap, dur, win in itertools.product(*grids):
        d = definition.with_overrides(threshold=thr, merge_gap=gap, min_duration=dur, time_window=win)
        eps = build_episodes(a, times, d, region_mask, grid)
        all_eps.append(eps)
        summary.append(summarise(eps, d))
    return pd.concat(all_eps, ignore_index=True), pd.DataFrame(summary)
