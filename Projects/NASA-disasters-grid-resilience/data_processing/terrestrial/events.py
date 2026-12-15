#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Multi-hazard event database from hazard flags (MYRIAD-style).

Reads the hourly flag files written by hazard_flags.py (hazard_flags_YYYYMMDD.nc;
1 present, 0 absent, -1 no data) and builds three linked layers, following the
MYRIAD-HESA idea (Claassen et al. 2023, Sci. Data 10:290): single-hazard events
are linked when they overlap in space and follow each other within a time lag,
and linked events form multi-hazard sets.

  1. events      one row per single-hazard event (space-time blob of flags)
  2. links       one row per pair of linked events of different hazards
  3. sets        one row per connected group of events (multi-hazard event
                 when it holds >= 2 hazard types)

plus gridded labels on the same 50 km grid / hourly axis as the inputs, so the
database can be joined with weather, outages or model inputs cell-by-cell.

Rules (gap filling, minimum size, lags) are in events.yml. Hazard definitions
stay in hazards.yml. How it works and how to use the output: EVENTS.md.

Outputs (out_dir)
  events.csv                single-hazard events
  links.csv                 event pairs
  sets.csv                  event groups (singletons included)
  set_members.csv           event -> set, with order inside the set
  labels/event_labels_YYYYMMDD.nc   hourly gridded labels per day
  events_used.yml           copy of the rules used
"""

import argparse
import glob
import os
import re
import shutil
from collections import defaultdict

import numpy as np
import pandas as pd
import xarray as xr
import yaml
from scipy import ndimage

CELL_KM2 = 50.0 * 50.0           # 50 km analysis grid
SKIP_VARS = {"hazard_count", "n_hazards_valid", "lat", "lon"}
INTENSITY_OPS = {">=": "max", ">": "max", "<=": "min", "<": "min"}
TEMPERATURE_VARS = ("t2m", "t2m_min", "t2m_max", "d2m", "d2m_max", "heat_index_max")

DEFAULT_CONFIG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "events.yml")


# =========================================================================
# CONFIG
# =========================================================================
def load_config(path=DEFAULT_CONFIG):
    """Read events.yml and fill defaults."""
    with open(path) as f:
        cfg = yaml.safe_load(f) or {}
    ev = cfg.setdefault("events", {})
    ev.setdefault("spatial_connectivity", 8)
    ev.setdefault("allow_drift", True)
    # small events: dropped if n_cells <= drop_max_cells AND duration <= drop_max_hours
    # (0 / 0 = drop nothing)
    base = {"gap_hours": 1, "drop_max_cells": 0, "drop_max_hours": 0,
            "spatial_connectivity": ev["spatial_connectivity"], "allow_drift": ev["allow_drift"],
            "split_daily_at_utc": None}
    old_keys = {"min_cells", "min_cell_hours", "min_duration_hours"}
    ev["per_hazard"] = ev.get("per_hazard") or {}
    for where, d in [("defaults", ev.get("defaults") or {})] + \
                    [(f"per_hazard.{n}", o or {}) for n, o in ev["per_hazard"].items()]:
        if old_keys & set(d):
            raise ValueError(f"{path}: events.{where}: {sorted(old_keys & set(d))} were replaced "
                             f"by drop_max_cells and drop_max_hours (an event is dropped if it "
                             f"has at most drop_max_cells cells AND lasts at most drop_max_hours hours)")
    bad = set(ev.get("defaults") or {}) - set(base)
    if bad:
        raise ValueError(f"{path}: events.defaults: unknown keys {sorted(bad)}")
    base.update(ev.get("defaults") or {})
    ev["defaults"] = base
    for name, over in ev["per_hazard"].items():
        bad = set(over or {}) - set(base)
        if bad:
            raise ValueError(f"{path}: events.per_hazard.{name}: unknown keys {sorted(bad)}")
        if (over or {}).get("spatial_connectivity", 8) not in (4, 8):
            raise ValueError(f"{path}: events.per_hazard.{name}.spatial_connectivity must be 4 or 8")
    if ev["spatial_connectivity"] not in (4, 8):
        raise ValueError(f"{path}: events.spatial_connectivity must be 4 or 8")
    if "overlap" in cfg:
        raise ValueError(f"{path}: the `overlap` section is now called `extract`")
    ov = cfg.get("extract") or {}
    removed = {"window_hours", "gap_hours"} & set(ov)
    if removed:
        raise ValueError(f"{path}: extract: {sorted(removed)} are no longer used (an MH event "
                         f"is now the area hit by all of a set's hazards, at any time in the set)")
    known = {"include_background", "neighbors", "drop_max_cells", "drop_max_hours"}
    bad = set(ov) - known
    if bad:
        raise ValueError(f"{path}: extract: unknown keys {sorted(bad)}")
    cfg["extract"] = {"include_background": False, "neighbors": False,
                      "drop_max_cells": base["drop_max_cells"],
                      "drop_max_hours": base["drop_max_hours"], **ov}
    lk = cfg.setdefault("linking", {})
    lk["lag_hours"] = lk.get("lag_hours") or {}
    lk["background"] = set(lk.get("background") or [])
    lk.setdefault("split_quiet_hours", None)
    cfg.setdefault("include", "hazards")
    cfg["exclude"] = cfg.get("exclude") or []
    return cfg


def event_rules(cfg, hazard):
    return {**cfg["events"]["defaults"], **(cfg["events"]["per_hazard"].get(hazard) or {})}


def lag_hours(cfg, leading, following):
    """Allowed gap (hours) when `leading` ends before `following` starts (0 = same hour only)."""
    return float((cfg["linking"]["lag_hours"].get(leading) or {}).get(following, 0))


# =========================================================================
# 1. READ FLAGS
# =========================================================================
def scan_flag_files(flag_dir, pattern="hazard_flags_*.nc", start=None, end=None):
    """
    List flag files, build one continuous hourly axis and find the flag names.
    Hours with no file become 'no data' (-1) later, never 'absent'.
    """
    files = []
    for fp in sorted(glob.glob(os.path.join(flag_dir, pattern))):
        m = re.search(r"_(\d{8})\.nc$", fp)
        if not m:
            continue
        day = pd.Timestamp(m.group(1))
        if (start and day < pd.Timestamp(start)) or (end and day > pd.Timestamp(end)):
            continue
        files.append(fp)
    if not files:
        raise FileNotFoundError(f"No files matching {pattern} in {flag_dir}")

    times, kinds, desc = [], {}, {}
    with xr.open_dataset(files[0]) as ds:
        y, x = ds["y"].values, ds["x"].values
        lat = ds["lat"].values if "lat" in ds else None
        lon = ds["lon"].values if "lon" in ds else None
    for fp in files:
        with xr.open_dataset(fp) as ds:
            times.append(pd.DatetimeIndex(ds["time"].values))
            for v in ds.data_vars:
                if v in SKIP_VARS or "time" not in ds[v].dims:
                    continue
                kinds.setdefault(v, ds[v].attrs.get("kind", "hazard"))
                desc.setdefault(v, ds[v].attrs.get("description", v))
    t_all = times[0].append(times[1:]) if len(times) > 1 else times[0]
    t_axis = pd.date_range(t_all.min().floor("h"), t_all.max().floor("h"), freq="1h")
    return dict(files=files, file_times=times, time=t_axis, y=y, x=x,
                lat=lat, lon=lon, kinds=kinds, desc=desc)


def select_hazards(scan, include, exclude=()):
    names = list(scan["kinds"])
    if include == "all":
        out = names
    elif include == "hazards":
        out = [n for n in names if scan["kinds"][n] == "hazard"]
    else:
        missing = [n for n in include if n not in scan["kinds"]]
        if missing:
            raise ValueError(f"include: {missing} not found in the flag files")
        out = list(include)
    return [n for n in out if n not in set(exclude)]


def read_flag_cube(scan, hazard):
    """(time, y, x) int8 cube for one hazard on the full hourly axis; gaps = -1."""
    T, ny, nx = len(scan["time"]), len(scan["y"]), len(scan["x"])
    cube = np.full((T, ny, nx), -1, dtype=np.int8)
    pos = pd.Series(np.arange(T), index=scan["time"])
    for fp, ft in zip(scan["files"], scan["file_times"]):
        with xr.open_dataset(fp) as ds:
            if hazard not in ds:
                continue
            idx = pos.reindex(ft.floor("h")).values
            ok = ~np.isnan(idx)
            cube[idx[ok].astype(int)] = ds[hazard].values[ok].astype(np.int8)
    return cube


# =========================================================================
# 2. SINGLE-HAZARD EVENTS
# =========================================================================
def bridge_gaps(mask, max_gap):
    """
    Fill runs of False of length <= max_gap that lie between two True values
    of the same cell (along time). Returns (filled mask, bridged-only mask).
    Done row by row to keep memory low.
    """
    if max_gap <= 0:
        return mask, np.zeros_like(mask)
    T = mask.shape[0]
    out, added = mask.copy(), np.zeros_like(mask)
    t_idx = np.arange(T, dtype=np.int32)[:, None]
    for j in range(mask.shape[1]):
        m = mask[:, j, :]
        if not m.any():
            continue
        last = np.maximum.accumulate(np.where(m, t_idx, -1), axis=0)
        nxt = np.minimum.accumulate(np.where(m, t_idx, T)[::-1], axis=0)[::-1]
        fill = (~m) & (last >= 0) & (nxt < T) & ((nxt - last - 1) <= max_gap)
        out[:, j, :] |= fill
        added[:, j, :] = fill
    return out, added


def connectivity(spatial, drift):
    """3x3x3 neighbourhood (time, y, x) used to join cell-hours into one event."""
    sp = np.ones((3, 3), bool) if spatial == 8 else ndimage.generate_binary_structure(2, 1)
    s = np.zeros((3, 3, 3), bool)
    s[1] = sp
    if drift:
        s[0] = s[2] = sp            # neighbours in the previous / next hour
    else:
        s[0, 1, 1] = s[2, 1, 1] = True
    return s


def daily_slabs(times, split_hour):
    """Index ranges [a, b) of the time axis, cut every day at split_hour (UTC)."""
    hours = pd.DatetimeIndex(times)
    day = (hours - pd.Timedelta(hours=int(split_hour))).normalize()
    cut = np.flatnonzero(day[1:] != day[:-1]) + 1
    edges = np.r_[0, cut, len(hours)]
    return list(zip(edges[:-1], edges[1:]))


def label_events(flags, rules, structure, times=None):
    """
    Label space-time components of flag == 1 (after gap filling) and drop small
    ones: at most drop_max_cells cells AND at most drop_max_hours hours long.
    Returns list of dicts with the event's cell-hours
    (flat indices into time*ncell + cell) and summary counts, plus attrition.
    With rules['split_daily_at_utc'] = H, components are cut at H UTC each day,
    so an event cannot run across days (e.g. lightning: one afternoon's storms).
    """
    T, ny, nx = flags.shape
    ncell = ny * nx
    hit = flags == 1
    filled, bridged = bridge_gaps(hit, int(rules["gap_hours"]))
    split = rules.get("split_daily_at_utc")
    if split is None or times is None:
        labels, n = ndimage.label(filled, structure=structure)
    else:
        labels = np.zeros(filled.shape, np.int32)
        n = 0
        for a, b in daily_slabs(times, split):
            lab, k = ndimage.label(filled[a:b], structure=structure)
            labels[a:b] = np.where(lab > 0, lab + n, 0)
            n += k
    attrition = {"components": int(n)}
    if n == 0:
        attrition.update(kept=0)
        return [], attrition

    flat = np.flatnonzero(labels)
    lab = labels.ravel()[flat]
    order = np.argsort(lab, kind="stable")
    flat, lab = flat[order], lab[order]
    bounds = np.r_[0, np.cumsum(np.bincount(lab, minlength=n + 1)[1:])]
    is_hit = hit.ravel()
    flag_2d = flags.reshape(T, ncell)

    events, fails = [], defaultdict(int)
    for k in range(n):
        idx = flat[bounds[k]:bounds[k + 1]]
        t, cell = idx // ncell, idx % ncell
        hits = is_hit[idx]
        cells = np.unique(cell)
        t0, t1 = int(t.min()), int(t.max())
        cell_hours = int(hits.sum())
        duration = t1 - t0 + 1
        if len(cells) <= rules["drop_max_cells"] and duration <= rules["drop_max_hours"]:
            fails["small"] += 1                         # small in space AND short in time
            continue
        window = flag_2d[t0:t1 + 1][:, cells]          # footprint x time span
        events.append(dict(
            idx=idx, hit_idx=idx[hits], cells=cells, t0=t0, t1=t1,
            cell_hours=cell_hours, bridged_cell_hours=int((~hits).sum()),
            peak_cells=int(np.bincount(t[hits] - t0).max()) if cell_hours else 0,
            peak_t=t0 + int(np.argmax(np.bincount(t[hits] - t0))) if cell_hours else t0,
            nodata_frac=float((window == -1).mean()),
        ))
    attrition.update({f"dropped_{k}": v for k, v in fails.items()})
    attrition["kept"] = len(events)
    return events, attrition


# =========================================================================
# 3. OPTIONAL INTENSITY FROM THE DAILY WEATHER FILES
# =========================================================================
def intensity_specs(hazards_yml):
    """hazard -> (variable, 'max'|'min') from its first condition in hazards.yml."""
    if not hazards_yml or not os.path.exists(hazards_yml):
        return {}
    with open(hazards_yml) as f:
        hz = yaml.safe_load(f) or {}
    out = {}
    for group in ("hazards", "context"):
        for name, h in (hz.get(group) or {}).items():
            c = (h.get("conditions") or [None])[0]
            if c and c.get("op") in INTENSITY_OPS:
                out[name] = (c["var"], INTENSITY_OPS[c["op"]])
    return out


def read_weather_cube(daily_dir, var, scan, pattern="weather_*_*.nc"):
    """(time, y, x) float32 cube of one weather variable on the flag time axis."""
    T, ny, nx = len(scan["time"]), len(scan["y"]), len(scan["x"])
    cube = np.full((T, ny, nx), np.nan, dtype=np.float32)
    pos = pd.Series(np.arange(T), index=scan["time"])
    days = {pd.Timestamp(t.min()).normalize() for t in scan["file_times"]}
    for fp in sorted(glob.glob(os.path.join(daily_dir, pattern))):
        m = re.search(r"_(\d{8})\.nc$", fp)
        if not m or pd.Timestamp(m.group(1)) not in days:
            continue
        with xr.open_dataset(fp) as ds:
            if var not in ds or "time" not in ds[var].dims:
                continue
            a = ds[var].values.astype(np.float32)
            if var in TEMPERATURE_VARS and ds[var].attrs.get("units", "K") == "K":
                a = a - 273.15                                  # older Kelvin files
            idx = pos.reindex(pd.DatetimeIndex(ds["time"].values).floor("h")).values
        ok = ~np.isnan(idx)
        cube[idx[ok].astype(int)] = a[ok]
    return cube


# =========================================================================
# 4. LINKS AND SETS
# =========================================================================
def cell_table(ev, ncell):
    """One row per (event, cell): first and last hour of the event in that cell."""
    parts = []
    for r in ev.itertuples():
        t, cell = np.divmod(r.idx, ncell)
        df = pd.DataFrame({"cell": cell, "t": t}).groupby("cell")["t"].agg(["min", "max"])
        parts.append(pd.DataFrame({"uid": np.int32(r.uid), "hazard": r.hazard,
                                   "cell": df.index.values.astype(np.int32),
                                   "first_t": df["min"].values.astype(np.int32),
                                   "last_t": df["max"].values.astype(np.int32)}))
    return pd.concat(parts, ignore_index=True)


def _flat(evs):
    """All cell-hours (time * ncell + cell) of a set of events, with their uid."""
    if evs.empty:
        return np.empty(0, np.int64), np.empty(0, np.int32)
    idx = np.concatenate(evs["idx"].values).astype(np.int64)
    uid = np.concatenate([np.full(len(i), u, np.int32) for i, u in zip(evs["idx"], evs["uid"])])
    return idx, uid


def _concurrent_pairs(ev_a, ev_b, ncell):
    """Pairs of events in the same cell in the same hour: shared cells and cell-hours."""
    ia, ua = _flat(ev_a)
    ib, ub = _flat(ev_b)
    cols = ["uid_a", "uid_b", "n_cells", "n_cell_hours"]
    if not len(ia) or not len(ib):
        return pd.DataFrame(columns=cols)
    a = pd.DataFrame({"k": ia, "uid_a": ua})
    b = pd.DataFrame({"k": ib, "uid_b": ub})
    m = a.merge(b, on="k")
    if m.empty:
        return pd.DataFrame(columns=cols)
    m["cell"] = m["k"] % ncell
    return (m.groupby(["uid_a", "uid_b"])
             .agg(n_cells=("cell", "nunique"), n_cell_hours=("k", "nunique"))
             .reset_index())


def _sequential_pairs(cells_a, cells_b, lag):
    """Pairs where b starts in a cell 1..lag hours after a was last in that cell."""
    cols = ["uid_a", "uid_b", "gap_hours", "n_cells"]
    if cells_a.empty or cells_b.empty or lag <= 0:
        return pd.DataFrame(columns=cols)
    m = (cells_a[["uid", "cell", "last_t"]].rename(columns={"uid": "uid_a"})
         .merge(cells_b[["uid", "cell", "first_t"]].rename(columns={"uid": "uid_b"}), on="cell"))
    m["gap"] = m["first_t"] - m["last_t"]
    m = m[(m["gap"] >= 1) & (m["gap"] <= lag)]
    if m.empty:
        return pd.DataFrame(columns=cols)
    return (m.groupby(["uid_a", "uid_b"])
             .agg(gap_hours=("gap", "min"), n_cells=("cell", "nunique"))
             .reset_index())


def find_links(ev, cfg, ny, nx):
    """
    Link two events of different hazards where they actually meet:

      concurrent  same grid cell, same hour
      sequential  only for pairs in linking.lag_hours (e.g. heavy_rain_72h ->
                  flash_flood): the second starts in a cell at most lag hours
                  after the first was last in that cell
    """
    ncell = ny * nx
    hazards = list(dict.fromkeys(ev["hazard"]))
    by_h = {h: ev[ev["hazard"] == h] for h in hazards}
    lagged = [(a, b) for a, d in cfg["linking"]["lag_hours"].items() for b in (d or {})
              if a in by_h and b in by_h]
    cells = cell_table(ev, ncell) if lagged else None
    start = dict(zip(ev["uid"], ev["t0"]))

    rows = []
    for i, ha in enumerate(hazards):
        for hb in hazards[i + 1:]:
            for r in _concurrent_pairs(by_h[ha], by_h[hb], ncell).itertuples():
                a, b = (r.uid_a, r.uid_b) if start[r.uid_a] <= start[r.uid_b] else (r.uid_b, r.uid_a)
                rows.append(dict(uid_a=a, uid_b=b, relation="concurrent", gap_hours=0,
                                 shared_cells=int(r.n_cells), shared_cell_hours=int(r.n_cell_hours)))
    for lead, follow in lagged:
        seq = _sequential_pairs(cells[cells["hazard"] == lead], cells[cells["hazard"] == follow],
                                lag_hours(cfg, lead, follow))
        for r in seq.itertuples():
            rows.append(dict(uid_a=r.uid_a, uid_b=r.uid_b, relation="sequential",
                             gap_hours=int(r.gap_hours), shared_cells=int(r.n_cells),
                             shared_cell_hours=0))

    cols = ["uid_a", "uid_b", "hazard_a", "hazard_b", "relation",
            "gap_hours", "shared_cells", "shared_cell_hours"]
    if not rows:
        return pd.DataFrame(columns=cols)
    df = pd.DataFrame(rows)
    # one row per pair: concurrent wins over sequential
    df["pair"] = [tuple(sorted(p)) for p in zip(df["uid_a"], df["uid_b"])]
    df = (df.assign(_rank=(df["relation"] != "concurrent").astype(int))
            .sort_values(["pair", "_rank", "gap_hours"]).drop_duplicates("pair"))
    hz = dict(zip(ev["uid"], ev["hazard"]))
    df["hazard_a"] = df["uid_a"].map(hz)
    df["hazard_b"] = df["uid_b"].map(hz)
    return df[cols].reset_index(drop=True)


def connected_sets(uids, links):
    """Union-find: events joined by links form one set. Returns uid -> set number."""
    parent = {u: u for u in uids}

    def root(u):
        while parent[u] != u:
            parent[u] = parent[parent[u]]
            u = parent[u]
        return u

    for a, b in zip(links["uid_a"], links["uid_b"]):
        if a in parent and b in parent:
            ra, rb = root(a), root(b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    roots = {u: root(u) for u in uids}
    numbering = {r: i + 1 for i, r in enumerate(sorted(set(roots.values())))}
    return {u: numbering[r] for u, r in roots.items()}


def split_quiet(comp, t0, t1, links, quiet_hours):
    """
    Split linked groups in time: within a group, sort events by start; a new
    group begins when an event starts more than `quiet_hours` after every
    earlier event of the group has ended. Each part is then re-linked with its
    own links only. comp: uid -> group; t0, t1: uid -> first/last hour.
    Returns uid -> new group (1..N) and the number of groups that were split.
    """
    if not quiet_hours or not comp:
        return comp, 0
    groups = defaultdict(list)
    for u, g in comp.items():
        groups[g].append(u)
    block, n_split = {}, 0
    for g, us in groups.items():
        k, run_end = 0, None
        for u in sorted(us, key=lambda u: (t0[u], u)):
            if run_end is not None and t0[u] - run_end > quiet_hours:
                k += 1
            run_end = t1[u] if run_end is None else max(run_end, t1[u])
            block[u] = (g, k)
        n_split += k > 0
    lk = links[np.array([a in block and b in block and block[a] == block[b]
                         for a, b in zip(links["uid_a"], links["uid_b"])], dtype=bool)]
    return connected_sets(list(block), lk), n_split


# =========================================================================
# MULTI-HAZARD OVERLAP EVENTS
# =========================================================================
def build_overlap_events(scan, ev, members, hazards, cfg):
    """
    Multi-hazard (MH) events: for each set, the area hit by all of the set's
    hazards (core), grown through neighboring cells hit by 2 or more hazards.

    Only the set's own hours count: each hazard's cells are those where it was
    flagged (flagged hours only, not gap-filled ones) between the first and last
    hour of the set's own (non-background) events.
    1. Core cells: hit by every one of the set's hazards (not necessarily at the same
       hour). Background hazards (e.g. heat) are required only with
       extract.include_background. Sets need 2 or more such hazards.
    2. Grow: add touching cells (spatial_connectivity) hit by 2 or more of the set's
       hazards, at least one of them not background; background hazards (heat) count
       as one of the two. Heat alone never qualifies. Repeat until nothing touches.
    3. Each connected area that contains core cells is one MH event (cores that meet
       through 2-hazard cells merge). Its time runs from the first to the last hour
       a non-background hazard of the set was flagged in its cells. Events with at
       most extract.drop_max_cells cells AND lasting at most extract.drop_max_hours
       hours are dropped.
    With extract.neighbors, each hazard also counts in the 8 cells around where it
    was flagged.

    Returns (mh table, mh_at, n_at, core_at, ev_mh): per flat cell-hour, mh_at = MH
    event id (its cells, start to end; 0 = none), n_at = hazards flagged there inside
    an MH event, core_at = 1 for core cells of an MH event; ev_mh = uid -> MH ids.
    """
    oc = cfg["extract"]
    T, ny, nx = len(scan["time"]), len(scan["y"]), len(scan["x"])
    ncell = ny * nx
    bg = cfg["linking"]["background"]
    sp = np.ones((3, 3), bool) if cfg["events"]["spatial_connectivity"] == 8 \
        else ndimage.generate_binary_structure(2, 1)

    lat = scan["lat"].ravel() if scan["lat"] is not None else None
    lon = scan["lon"].ravel() if scan["lon"] is not None else None
    evi = ev.set_index("uid")
    mh_at = np.zeros(T * ncell, np.int32)
    n_at = np.zeros(T * ncell, np.uint8)
    core_at = np.zeros(T * ncell, np.uint8)
    rows, ev_mh = [], defaultdict(list)
    k, n_cores = 0, 0

    for sid, g in members.groupby("set_id", sort=True):
        sub = evi.loc[g["uid"].values]
        sub = sub[sub["hazard"].isin(hazards)]
        own = sub[~sub["hazard"].isin(bg)]
        core_types = sorted(sub["hazard"].unique()) if oc["include_background"] \
            else sorted(own["hazard"].unique())
        if len(own) == 0 or len(core_types) < 2:
            continue
        s0, s1 = int(own["t0"].min()), int(own["t1"].max())     # the set's own hours
        lo, hi = s0 * ncell, (s1 + 1) * ncell
        hits, area = {}, {}
        for h in sorted(sub["hazard"].unique()):
            hidx = np.concatenate(sub.loc[sub["hazard"] == h, "hit_idx"].values)
            hidx = hidx[(hidx >= lo) & (hidx < hi)]
            if not len(hidx):
                continue
            hits[h] = hidx
            a = np.zeros(ncell, bool)
            a[hidx % ncell] = True
            if oc["neighbors"]:
                a = ndimage.binary_dilation(a.reshape(ny, nx), structure=np.ones((3, 3), bool)).ravel()
            area[h] = a
        if any(h not in area for h in core_types):
            continue
        # 1. core: hit by all core hazards
        core = np.logical_and.reduce([area[h] for h in core_types])
        if not core.any():
            continue
        # 2. grow through cells with 2+ hazards, at least one not background
        n_all = np.sum([area[h] for h in area], axis=0)
        n_own = np.sum([area[h] for h in area if h not in bg], axis=0) if any(
            h not in bg for h in area) else np.zeros(ncell, int)
        ok = ((n_all >= 2) & (n_own >= 1)) | core
        lab, n = ndimage.label(ok.reshape(ny, nx), structure=sp)
        lab = lab.ravel()
        own_hits = np.unique(np.concatenate([hits[h] for h in hits if h not in bg]))
        all_hits = np.unique(np.concatenate(list(hits.values())))
        for c in np.unique(lab[core]):              # 3. areas that contain a core
            n_cores += 1
            cells = np.flatnonzero(lab == c)
            idx_c = own_hits[np.isin(own_hits % ncell, cells)]
            if not len(idx_c):
                continue
            t0, t1 = int(idx_c.min() // ncell), int(idx_c.max() // ncell)
            if len(cells) <= oc["drop_max_cells"] and (t1 - t0 + 1) <= oc["drop_max_hours"]:
                continue
            k += 1
            is_core = core[cells]
            tt = np.arange(t0, t1 + 1)
            span = (tt[:, None] * ncell + cells[None, :]).ravel()
            mh_at[span] = k
            core_at[(tt[:, None] * ncell + cells[is_core][None, :]).ravel()] = 1
            in_span = all_hits[np.isin(all_hits % ncell, cells)
                               & (all_hits >= t0 * ncell) & (all_hits < (t1 + 1) * ncell)]
            cnt = np.zeros(len(in_span), np.uint8)
            for h in hits:
                cnt += np.isin(in_span, hits[h])
            n_at[in_span] = np.maximum(n_at[in_span], cnt)
            types = sorted(h for h in area if area[h][cells].any())
            mem = [u for u, hidx in zip(sub.index, sub["hit_idx"])
                   if np.isin(hidx[(hidx >= lo) & (hidx < hi)] % ncell, cells).any()]
            for u in mem:
                ev_mh[u].append(k)
            tc = idx_c // ncell
            per_t = np.bincount(tc - t0)
            all_core = np.ones(len(idx_c), bool)    # all core hazards flagged at once
            for h in core_types:
                all_core &= np.isin(idx_c, hits[h])
            yy, xx = np.divmod(cells, nx)
            rows.append(dict(
                mh_id=k, set_id=int(sid),
                start=scan["time"][t0], end=scan["time"][t1], duration_hours=t1 - t0 + 1,
                n_cells=len(cells), n_core_cells=int(is_core.sum()),
                n_added_cells=int((~is_core).sum()), area_km2=len(cells) * CELL_KM2,
                cell_hours=len(idx_c), peak_cells=int(per_t.max()),
                peak_time=scan["time"][t0 + int(np.argmax(per_t))],
                n_hazard_types=len(types), hazard_types="|".join(types),
                core_hazard_types="|".join(core_types),
                max_simultaneous=int(cnt.max()) if len(cnt) else 0,
                hours_all_at_once=int(len(np.unique(tc[all_core]))),
                centroid_lat=float(lat[cells].mean()) if lat is not None else np.nan,
                centroid_lon=float(lon[cells].mean()) if lon is not None else np.nan,
                y0=int(yy.min()), y1=int(yy.max()), x0=int(xx.min()), x1=int(xx.max()),
                event_ids="|".join(evi.loc[u, "event_id"] for u in mem),
                truncated=bool(t0 == 0 or t1 == T - 1)))
    cols = ["mh_id", "set_id", "start", "end", "duration_hours", "n_cells", "n_core_cells",
            "n_added_cells", "area_km2", "cell_hours", "peak_cells", "peak_time",
            "n_hazard_types", "hazard_types", "core_hazard_types", "max_simultaneous",
            "hours_all_at_once", "centroid_lat", "centroid_lon", "y0", "y1", "x0", "x1",
            "event_ids", "truncated"]
    mh = pd.DataFrame(rows, columns=cols)
    print(f"  {n_cores} cores (areas hit by all of a set's hazards, grown through 2+ hazard "
          f"cells) -> {len(mh)} MH events in {mh['set_id'].nunique() if len(mh) else 0} sets")
    return mh, mh_at, n_at, core_at, {u: "|".join(str(x) for x in sorted(v)) for u, v in ev_mh.items()}


# =========================================================================
# 5. GRIDDED LABELS
# =========================================================================
def write_labels(out_dir, scan, ev, hazards, set_ntypes, extra=None):
    """
    One file per day, same grid/time as the flags:
      event_<hazard>  uid of the event covering the cell-hour (0 = none)
      mh_set          set id of an event at the cell-hour (0 = none; if events
                      of several sets meet, the set with most hazard types)
      mh_n_types      number of hazard types in that set (1 = single hazard)
      n_active        number of hazards with an event at the cell-hour
      extra           {name: (flat array over time*ncell, description)}, e.g.
                      mh_event (MH overlap event id) and n_overlap
    """
    T, ny, nx = len(scan["time"]), len(scan["y"]), len(scan["x"])
    ncell = ny * nx
    os.makedirs(os.path.join(out_dir, "labels"), exist_ok=True)

    per_h = {}
    all_idx, all_set = [], []
    for h in hazards:
        sub = ev[ev["hazard"] == h]
        if sub.empty:
            per_h[h] = (np.empty(0, np.int64), np.empty(0, np.int32))
            continue
        idx = np.concatenate(sub["idx"].values)
        uid = np.concatenate([np.full(len(i), u, np.int32) for i, u in zip(sub["idx"], sub["uid"])])
        o = np.argsort(idx, kind="stable")
        per_h[h] = (idx[o], uid[o])
        all_idx.append(idx)
        all_set.append(np.concatenate([np.full(len(i), s, np.int32)
                                       for i, s in zip(sub["idx"], sub["set_id"])]))
    if all_idx:
        a_idx, a_set = np.concatenate(all_idx), np.concatenate(all_set)
        a_nt = np.array([set_ntypes[s] for s in a_set], np.int8) if len(a_set) else np.empty(0, np.int8)
        o = np.lexsort((-a_nt, a_idx))                 # per cell-hour: most hazard types first
        a_idx, a_set, a_nt = a_idx[o], a_set[o], a_nt[o]
    else:
        a_idx = np.empty(0, np.int64)
        a_set, a_nt = np.empty(0, np.int32), np.empty(0, np.int8)

    days = pd.Series(np.arange(T), index=scan["time"]).groupby(scan["time"].normalize())
    for day, pos in days:
        t0, t1 = int(pos.min()), int(pos.max()) + 1
        lo_i, hi_i = t0 * ncell, t1 * ncell
        nt = t1 - t0
        ds = xr.Dataset(coords={"time": scan["time"][t0:t1], "y": scan["y"], "x": scan["x"]})
        n_active = np.zeros(nt * ncell, np.int8)
        for h in hazards:
            idx, uid = per_h[h]
            a, b = np.searchsorted(idx, [lo_i, hi_i])
            grid = np.zeros(nt * ncell, np.int32)
            grid[idx[a:b] - lo_i] = uid[a:b]
            n_active += (grid > 0)
            ds[f"event_{h}"] = (("time", "y", "x"), grid.reshape(nt, ny, nx))
            ds[f"event_{h}"].attrs = {"description": f"uid of the {h} event (events.csv); 0 = none"}
        a, b = np.searchsorted(a_idx, [lo_i, hi_i])
        sl_idx, sl_set, sl_nt = a_idx[a:b], a_set[a:b], a_nt[a:b]
        first = np.r_[True, sl_idx[1:] != sl_idx[:-1]] if len(sl_idx) else np.empty(0, bool)
        mh_set = np.zeros(nt * ncell, np.int32)
        mh_nt = np.zeros(nt * ncell, np.int8)
        mh_set[sl_idx[first] - lo_i] = sl_set[first]
        mh_nt[sl_idx[first] - lo_i] = sl_nt[first]
        ds["mh_set"] = (("time", "y", "x"), mh_set.reshape(nt, ny, nx))
        ds["mh_set"].attrs = {"description": "set_id (sets.csv) of an event at this cell-hour; 0 = none"}
        ds["mh_n_types"] = (("time", "y", "x"), mh_nt.reshape(nt, ny, nx))
        ds["mh_n_types"].attrs = {"description": "hazard types in that set; >= 2 = multi-hazard event"}
        ds["n_active"] = (("time", "y", "x"), n_active.reshape(nt, ny, nx))
        ds["n_active"].attrs = {"description": "hazards with an event at this cell-hour"}
        for name, (arr, desc) in (extra or {}).items():
            ds[name] = (("time", "y", "x"), arr[lo_i:hi_i].reshape(nt, ny, nx))
            ds[name].attrs = {"description": desc}
        if scan["lat"] is not None:
            ds["lat"] = (("y", "x"), scan["lat"])
            ds["lon"] = (("y", "x"), scan["lon"])
        ds.attrs = {"source": "events.py", "tables": "events.csv, sets.csv",
                    "warning": "set fields use the whole event period, including later hours "
                               "(see EVENTS.md before using them as model inputs)"}
        enc = {v: {"zlib": True, "complevel": 4} for v in ds.data_vars}
        ds.to_netcdf(os.path.join(out_dir, "labels", f"event_labels_{day:%Y%m%d}.nc"), encoding=enc)


# =========================================================================
# DRIVER
# =========================================================================
def build_events(scan, hazards, cfg, daily_dir=None, hazards_yml=None):
    """Events table (one row per event) with ids, timing, size and location."""
    T, ny, nx = len(scan["time"]), len(scan["y"]), len(scan["x"])
    ncell = ny * nx
    lat = scan["lat"].ravel() if scan["lat"] is not None else None
    lon = scan["lon"].ravel() if scan["lon"] is not None else None
    ispec = intensity_specs(hazards_yml) if daily_dir else {}

    rows, attrition, uid = [], [], 0
    for h in hazards:
        rules = event_rules(cfg, h)
        structure = connectivity(rules["spatial_connectivity"], rules["allow_drift"])
        flags = read_flag_cube(scan, h)
        events, att = label_events(flags, rules, structure, scan["time"])
        attrition.append({"hazard": h, **att})
        wx = None
        if h in ispec:
            wx = read_weather_cube(daily_dir, ispec[h][0], scan).reshape(-1)
        for n, e in enumerate(events, start=1):
            uid += 1
            yy, xx = np.divmod(e["cells"], nx)
            hit_cells = e["hit_idx"] % ncell
            row = dict(
                uid=uid, event_id=f"{h}_{n:06d}", hazard=h, kind=scan["kinds"].get(h, ""),
                start=scan["time"][e["t0"]], end=scan["time"][e["t1"]],
                duration_hours=e["t1"] - e["t0"] + 1,
                n_cells=len(e["cells"]), area_km2=len(e["cells"]) * CELL_KM2,
                cell_hours=e["cell_hours"], bridged_cell_hours=e["bridged_cell_hours"],
                peak_cells=e["peak_cells"], peak_time=scan["time"][e["peak_t"]],
                centroid_lat=float(lat[hit_cells].mean()) if lat is not None else np.nan,
                centroid_lon=float(lon[hit_cells].mean()) if lon is not None else np.nan,
                y0=int(yy.min()), y1=int(yy.max()), x0=int(xx.min()), x1=int(xx.max()),
                nodata_frac=round(e["nodata_frac"], 4),
                truncated=bool(e["t0"] == 0 or e["t1"] == T - 1),
                t0=e["t0"], t1=e["t1"], cells=e["cells"], idx=e["idx"], hit_idx=e["hit_idx"])
            if wx is not None:
                vals = wx[e["hit_idx"]]
                vals = vals[np.isfinite(vals)]
                row["intensity_var"] = ispec[h][0]
                row["intensity"] = (float(vals.max() if ispec[h][1] == "max" else vals.min())
                                    if vals.size else np.nan)
            rows.append(row)
        print(f"  {h}: {att['components']} components -> {att['kept']} events")
    return pd.DataFrame(rows), pd.DataFrame(attrition)


def build_sets(ev, links, background=(), split_quiet_hours=None):
    """
    Group linked events into sets (union-find), then split sets at quiet periods.

    Background hazards (e.g. heavy_rain_72h, heat: states that stay on for days)
    never join events into a set. They are attached to every set they link to
    (set_members.csv, attached = True) and listed in attached_hazards; the set's
    time, size and location come from its other ("core") events.
    """
    ev = ev.copy()
    is_bg = dict(zip(ev["uid"], ev["hazard"].isin(set(background))))
    core_links = links[np.array([not (is_bg[a] or is_bg[b])
                                 for a, b in zip(links["uid_a"], links["uid_b"])], dtype=bool)]
    smap = connected_sets([u for u in ev["uid"] if not is_bg[u]], core_links)
    if split_quiet_hours:
        smap, n_split = split_quiet(smap, dict(zip(ev["uid"], ev["t0"])),
                                    dict(zip(ev["uid"], ev["t1"])), core_links, split_quiet_hours)
        print(f"  {n_split} linked group(s) split at quiet periods > {split_quiet_hours} h")

    # background events: attach to every set of their partners
    partner_sets = defaultdict(lambda: defaultdict(int))
    for a, b in zip(links["uid_a"], links["uid_b"]):
        for x, y in ((a, b), (b, a)):
            if is_bg[x] and not is_bg[y]:
                partner_sets[x][smap[y]] += 1
    next_id = max(smap.values(), default=0) + 1
    membership = [(smap[u], u, False) for u in ev["uid"] if not is_bg[u]]
    primary = dict(smap)
    for u in ev["uid"]:
        if not is_bg[u]:
            continue
        ps = partner_sets.get(u)
        if ps:
            primary[u] = max(ps, key=ps.get)            # set it links to most
            membership += [(sid, u, True) for sid in ps]
        else:
            primary[u] = next_id                         # alone: its own set
            membership.append((next_id, u, False))
            next_id += 1
    ev["set_id"] = ev["uid"].map(primary)
    ev["is_background"] = ev["uid"].map(is_bg)
    mem = pd.DataFrame(membership, columns=["set_id", "uid", "attached"])
    ev["n_sets"] = ev["uid"].map(mem.groupby("uid").size())

    evi = ev.set_index("uid")
    rows, members = [], []
    for sid, m in mem.groupby("set_id", sort=True):
        g = evi.loc[m["uid"]].reset_index().sort_values(["start", "uid"])
        att_uids = set(m.loc[m["attached"], "uid"])
        core = g[~g["uid"].isin(att_uids)]
        att = g[g["uid"].isin(att_uids)]
        cells = np.unique(np.concatenate(core["cells"].values))
        seq = core["hazard"].tolist()
        dedup = [h for k, h in enumerate(seq) if k == 0 or h != seq[k - 1]]
        rows.append(dict(
            set_id=sid, n_events=len(core), n_hazard_types=core["hazard"].nunique(),
            hazard_types="|".join(sorted(core["hazard"].unique())),
            hazard_sequence="|".join(dedup), first_hazard=seq[0],
            attached_hazards="|".join(sorted(att["hazard"].unique())),
            start=core["start"].min(), end=core["end"].max(),
            duration_hours=int(core["t1"].max() - core["t0"].min() + 1),
            n_cells=len(cells), area_km2=len(cells) * CELL_KM2,
            cell_hours=int(core["cell_hours"].sum()),
            centroid_lat=float(np.average(core["centroid_lat"], weights=core["cell_hours"])),
            centroid_lon=float(np.average(core["centroid_lon"], weights=core["cell_hours"])),
            truncated=bool(core["truncated"].any())))
        for order, r in enumerate(g.itertuples(), start=1):
            members.append(dict(set_id=sid, uid=r.uid, event_id=r.event_id, hazard=r.hazard,
                                order_in_set=order, attached=r.uid in att_uids))
    sets = pd.DataFrame(rows)
    sets["is_multihazard"] = sets["n_hazard_types"] >= 2
    big = sets["n_events"].max()
    print(f"  largest set: {int(big)} events ({100 * big / len(ev):.1f}% of all events)")
    return ev, sets, pd.DataFrame(members)


def run(flag_dir, out_dir, config=DEFAULT_CONFIG, start=None, end=None,
        daily_dir=None, hazards_yml=None, write_grids=True):
    os.makedirs(out_dir, exist_ok=True)
    cfg = load_config(config)
    shutil.copy(config, os.path.join(out_dir, "events_used.yml"))
    if hazards_yml is None:                        # definitions saved by hazard_flags.py
        cand = os.path.join(flag_dir, "hazards_used.yml")
        hazards_yml = cand if os.path.exists(cand) else None

    scan = scan_flag_files(flag_dir, start=start, end=end)
    hazards = select_hazards(scan, cfg["include"], cfg["exclude"])
    print(f"{len(scan['files'])} flag files, {len(scan['time'])} hours, hazards: {', '.join(hazards)}")

    print("1/5 single-hazard events")
    ev, attrition = build_events(scan, hazards, cfg, daily_dir, hazards_yml)
    if ev.empty:
        print("No events found.")
        return None

    print("2/5 links")
    ny, nx = len(scan["y"]), len(scan["x"])
    links = find_links(ev, cfg, ny, nx)
    print(f"  {len(links)} links")

    print("3/5 sets")
    lk = cfg["linking"]
    ev, sets, members = build_sets(ev, links, lk["background"], lk.get("split_quiet_hours"))
    set_ntypes = dict(zip(sets["set_id"], sets["n_hazard_types"]))

    print("4/5 extract MH events: core hit by all of a set's hazards, grown through 2+ hazards")
    mh, mh_at, n_at, core_at, ev_mh = build_overlap_events(scan, ev, members, hazards, cfg)
    ev["mh_ids"] = ev["uid"].map(ev_mh).fillna("")

    # ---- tables ----
    uid2id = dict(zip(ev["uid"], ev["event_id"]))
    links.insert(0, "event_id_b", links["uid_b"].map(uid2id))
    links.insert(0, "event_id_a", links["uid_a"].map(uid2id))
    sid, bg = dict(zip(ev["uid"], ev["set_id"])), dict(zip(ev["uid"], ev["is_background"]))
    links["set_id"] = [sid[b] if bg[a] else sid[a] for a, b in zip(links["uid_a"], links["uid_b"])]
    ev["set_n_hazard_types"] = ev["set_id"].map(set_ntypes)
    deg = pd.concat([links["uid_a"], links["uid_b"]]).value_counts()
    ev["n_links"] = ev["uid"].map(deg).fillna(0).astype(int)
    table_cols = [c for c in ev.columns if c not in ("cells", "idx", "hit_idx", "t0", "t1")]
    ev[table_cols].to_csv(os.path.join(out_dir, "events.csv"), index=False)
    links.to_csv(os.path.join(out_dir, "links.csv"), index=False)
    sets.to_csv(os.path.join(out_dir, "sets.csv"), index=False)
    members.to_csv(os.path.join(out_dir, "set_members.csv"), index=False)
    attrition.to_csv(os.path.join(out_dir, "event_attrition.csv"), index=False)
    mh.to_csv(os.path.join(out_dir, "mh_events.csv"), index=False)

    if write_grids:
        print("5/5 gridded labels")
        write_labels(out_dir, scan, ev, hazards, set_ntypes, extra={
            "mh_event": (mh_at, "id of the MH event (mh_events.csv): its cells, from its "
                                "start to its end; 0 = none"),
            "n_overlap": (n_at, "number of the set's hazards flagged at this cell-hour "
                                "inside an MH event; 0 = none"),
            "mh_core": (core_at, "1 = core cell of an MH event (hit by all of the set's "
                                 "hazards), 0 = added cell or no MH event")})

    # ---- summary ----
    hubs = ev.nlargest(3, "n_links")
    print("Most-linked events (possible hubs): " + ", ".join(
        f"{r.event_id} ({r.n_links} links, {r.duration_hours} h)" for r in hubs.itertuples()))
    mhs = sets[sets["is_multihazard"]]
    print(f"\n{len(ev)} events, {len(links)} links, {len(sets)} sets, {len(mhs)} multi-hazard sets, "
          f"{len(mh)} MH events")
    if len(mh):
        print("Most common MH event combinations:")
        print(mh["hazard_types"].value_counts().head(10).to_string())
    return dict(events=ev[table_cols], links=links, sets=sets, members=members,
                attrition=attrition, mh_events=mh)


if __name__ == "__main__":
    PATH = "/Volumes/MLIA_active_data/gridresilience/data/terrestrial/V3"
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--flag_dir", default=f"{PATH}/hazard_flags")
    p.add_argument("--out_dir", default=f"{PATH}/events")
    p.add_argument("--config", default=DEFAULT_CONFIG, help="event/linking rules (YAML)")
    p.add_argument("--start", help="first day, YYYY-MM-DD")
    p.add_argument("--end", help="last day, YYYY-MM-DD")
    p.add_argument("--daily_dir", help="weather_*.nc folder; adds peak intensity per event")
    p.add_argument("--hazards_yml", help="hazard definitions for intensity "
                                         "(default: hazards_used.yml in flag_dir)")
    p.add_argument("--no_grids", action="store_true", help="tables only, no gridded labels")
    a = p.parse_args()
    run(a.flag_dir, a.out_dir, a.config, a.start, a.end, a.daily_dir, a.hazards_yml,
        write_grids=not a.no_grids)
