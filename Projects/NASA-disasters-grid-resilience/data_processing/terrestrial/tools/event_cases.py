#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Case studies: look for known events (cases.yml) in the hazard flags and in the
event database.

A case is a time window and a search area. The area is either one lat/lon box
for the whole window, or a list of `segments` (each its own time window and
box) that follow a moving system, e.g. a hurricane track. Everything below is
counted only inside that space-time area ("the case").

For each case it answers two questions:
  1. Did the flags catch it?    hazard_flags_*.nc: flagged cells per hour in the case
  2. How did events.py see it?  events that touch the case, and the sets they belong to

Outputs (out_dir/<case>/ and out_dir/cases_summary.csv)
  flags_timeline.png   flagged cells per hour in the case, one panel per hazard
  flags_map.png        where each hazard was flagged inside the case (hours per cell)
  case_single_events.png  all single-hazard events touching the case (map, not linked)
  case_mh_events.png      all multi-hazard (MH) events of the case on one map, one color each
  case_mh_events_conus.png  the same MH events on the whole grid, with every other
                          multi-hazard event in the US during the case dates in grey
  case_mh_event_<k>.png   multi-hazard (MH) event k (largest first, top 2 by default):
                          footprint inside the case in one color + the single events it merges
  case_mh_events.csv      one row per MH event (hazards, events, timing, share of the case)
  case_mh_members.csv     case events with their MH event (mh_id; attached = background
                          event, e.g. 72-h rain or heat: listed but not connecting)
  case_events.csv      events touching the case, with their cell-hours inside it
  case_sets.csv        sets those events belong to, and how much of each set is
                       inside the case (a set mostly outside = linked by chance)
  cases_summary.csv    one row per case x hazard: flagged, events, expected/found
"""

import argparse
import os
import textwrap

import numpy as np
import pandas as pd
import xarray as xr
import yaml
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.lines
from matplotlib.colors import ListedColormap
from matplotlib.patches import Patch, Rectangle

try:
    import event_plots as EP
    import events as E
except ImportError:
    from data_processing.terrestrial import event_plots as EP
    from data_processing.terrestrial import events as E

DEFAULT_CASES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cases.yml")
SKIP = {"hazard_count", "n_hazards_valid", "lat", "lon"}


# -------------------------------------------------------------------------
# INPUT
# -------------------------------------------------------------------------
def load_cases(path, only=None):
    with open(path) as f:
        cases = (yaml.safe_load(f) or {}).get("cases") or {}
    if only:
        missing = [c for c in only if c not in cases]
        if missing:
            raise ValueError(f"{path}: no case named {missing}")
        cases = {k: cases[k] for k in only}
    for name, c in cases.items():
        segs = c.get("segments")
        if not segs:
            for k in ("start", "end", "bbox"):
                if k not in c:
                    raise ValueError(f"{path}: case {name} needs start, end and bbox, or segments")
            segs = [{"start": c["start"], "end": c["end"], "bbox": c["bbox"]}]
        for sgm in segs:
            for k in ("start", "end", "bbox"):
                if k not in sgm:
                    raise ValueError(f"{path}: case {name}: a segment has no {k}")
            sgm["start"], sgm["end"] = pd.Timestamp(sgm["start"]), pd.Timestamp(sgm["end"])
        c["segments"] = segs
        c["start"] = pd.Timestamp(c.get("start", min(s["start"] for s in segs)))
        c["end"] = pd.Timestamp(c.get("end", max(s["end"] for s in segs)))
        c.setdefault("expected", [])
        c.setdefault("title", name)
    return cases


def day_files(folder, prefix, t0, t1):
    days = pd.date_range(t0.normalize(), t1.normalize())
    files = [os.path.join(folder, f"{prefix}{d:%Y%m%d}.nc") for d in days]
    return [f for f in files if os.path.exists(f)], len(days)


def read_window(files, t0, t1, keep=None):
    """Concatenate daily files and cut to [t0, t1]."""
    parts = []
    for f in files:
        with xr.open_dataset(f) as d:
            v = [n for n in d.data_vars
                 if n in ("lat", "lon") or keep is None or keep(n, d[n])]
            parts.append(d[v].sel(time=slice(t0, t1)).load())
    ds = xr.concat(parts, dim="time", data_vars="minimal", coords="minimal",
                   compat="override", join="override")
    for c in ("lat", "lon"):
        if c in ds and "time" in ds[c].dims:
            ds[c] = ds[c].isel(time=0, drop=True)
    return ds


def box_mask(ds, bbox):
    la, lo = bbox["lat"], bbox["lon"]
    return ((ds["lat"] >= la[0]) & (ds["lat"] <= la[1]) &
            (ds["lon"] >= lo[0]) & (ds["lon"] <= lo[1])).values


def case_mask(ds, case, outside="none"):
    """
    (time, y, x) boolean: True where the cell-hour is inside the case.
    outside: hours outside all segments get 'none' (False) or 'nearest'
    (the first / last segment's box; used for the context in the timeline).
    """
    t = pd.DatetimeIndex(ds["time"].values)
    boxes = [box_mask(ds, s["bbox"]) for s in case["segments"]]
    m = np.zeros((len(t),) + boxes[0].shape, bool)
    for s, b in zip(case["segments"], boxes):
        m[(t >= s["start"]) & (t <= s["end"])] |= b
    if outside == "nearest":
        first = min(range(len(boxes)), key=lambda i: case["segments"][i]["start"])
        last = max(range(len(boxes)), key=lambda i: case["segments"][i]["end"])
        m[t < case["start"]] = boxes[first]
        m[t > case["end"]] = boxes[last]
    return m


# -------------------------------------------------------------------------
# 1. FLAGS
# -------------------------------------------------------------------------
def flag_summary(fl, M, hazards, expected):
    """Per hazard: flagged cell-hours inside the case, peak cells in one hour, timing."""
    rows = []
    for h in hazards:
        a = fl[h].values
        hit = (a == 1) & M
        valid = (a >= 0) & M
        per_h = hit.sum((1, 2))
        t_hit = fl["time"].values[per_h > 0]
        rows.append(dict(
            hazard=h, expected=h in expected,
            flagged_cell_hours=int(hit.sum()),
            cells_flagged_any_hour=int(hit.any(0).sum()),
            peak_cells_one_hour=int(per_h.max()) if len(per_h) else 0,
            peak_hour=pd.Timestamp(fl["time"].values[per_h.argmax()]) if per_h.max() > 0 else pd.NaT,
            first_flag=pd.Timestamp(t_hit[0]) if len(t_hit) else pd.NaT,
            last_flag=pd.Timestamp(t_hit[-1]) if len(t_hit) else pd.NaT,
            valid_share=round(float(valid.sum()) / max(int(M.sum()), 1), 3)))
    return pd.DataFrame(rows)


def plot_flags_timeline(ds, M, hazards, case, styles, out):
    n = len(hazards)
    fig, axes = plt.subplots(n, 1, figsize=(10, 0.55 * n + 1.4), sharex=True, squeeze=False)
    t = pd.DatetimeIndex(ds["time"].values)
    area = np.maximum(M.sum((1, 2)), 1)
    for ax, h in zip(axes[:, 0], hazards):
        a = ds[h].values
        c = ((a == 1) & M).sum((1, 2))
        ymax = max(int(c.max()), 1)                    # own scale per panel
        ax.axvspan(case["start"], case["end"], color="#f1efe8", zorder=0)
        miss = ((a == -1) & M).sum((1, 2)) / area > 0.5
        if miss.any():
            ax.fill_between(t, 0, ymax, where=miss, step="mid", color="#e6e5e1",
                            hatch="////", edgecolor="#c9c7c0", linewidth=0, zorder=1)
        color = styles[h][0] if h in case["expected"] else EP.BAR
        ax.fill_between(t, 0, c, step="mid", color=color, linewidth=0, zorder=2)
        ax.set_ylim(0, ymax * 1.1)
        ax.set_yticks([])
        star = "  ★" if h in case["expected"] else ""
        ax.text(-0.01, 0.5, h + star, transform=ax.transAxes, ha="right", va="center",
                fontsize=8, color=EP.INK if star else EP.INK2,
                fontweight="bold" if star else "normal")
        ax.text(1.0, 0.85, f"max {int(c.max())}", transform=ax.transAxes,
                ha="right", va="top", fontsize=7, color=EP.MUTED)
        ax.spines["left"].set_visible(False)
        ax.spines["bottom"].set_color(EP.GRID)
        ax.tick_params(length=0, labelsize=7)
    seg = f" · {len(case['segments'])} track segments" if len(case["segments"]) > 1 else ""
    axes[0, 0].set_title(f"{case['title']}: flagged cells per hour inside the case area"
                         f"{seg} (each panel has its own scale)\n"
                         f"shaded = case window · ★ = expected · hatched = mostly no data")
    fig.autofmt_xdate()
    EP.save(fig, out)


def _crop(M2d, pad=4):
    yy, xx = np.nonzero(M2d)
    return (max(yy.min() - pad, 0), min(yy.max() + pad, M2d.shape[0] - 1),
            max(xx.min() - pad, 0), min(xx.max() + pad, M2d.shape[1] - 1))


def _segment_outlines(ax, ds, case, crop, label=True):
    """Dashed outline per segment, with its start date."""
    y0, y1, x0, x1 = crop
    x, y = ds["x"].values[x0:x1 + 1], ds["y"].values[y0:y1 + 1]
    for s in case["segments"]:
        b = box_mask(ds, s["bbox"])[y0:y1 + 1, x0:x1 + 1].astype(float)
        if not b.any():
            continue
        ax.contour(x, y, b, levels=[0.5], colors=[EP.INK], linewidths=0.7, linestyles="--")
        if label and len(case["segments"]) > 1:
            yy, xx = np.nonzero(b)
            ax.text(x[xx.min()], y[yy.max()], f" {s['start']:%m-%d %H}Z", fontsize=6,
                    color=EP.INK2, va="top")


def plot_flags_map(fl, M, hazards, case, styles, out, bnd):
    """Small multiples: hours flagged per cell, counted only inside the case."""
    show = [h for h in hazards if ((fl[h].values == 1) & M).any()]
    show = sorted(show, key=lambda h: (h not in case["expected"], hazards.index(h)))
    if not show:
        print("  nothing flagged inside the case: flags_map.png skipped")
        return
    crop = _crop(M.any(0))
    y0, y1, x0, x1 = crop
    sub = fl.isel(y=slice(y0, y1 + 1), x=slice(x0, x1 + 1))
    Ms = M[:, y0:y1 + 1, x0:x1 + 1]
    x, y = sub["x"].values, sub["y"].values
    ext = EP._extent(x, y)
    ncol = min(4, len(show))
    nrow = int(np.ceil(len(show) / ncol))
    aspect = (ext[3] - ext[2]) / (ext[1] - ext[0])
    w = 3.4
    fig, axes = plt.subplots(nrow, ncol, figsize=(w * ncol, w * aspect * nrow + 1.0), squeeze=False)
    for ax in axes.ravel():
        ax.set_visible(False)
    for ax, h in zip(axes.ravel(), show):
        ax.set_visible(True)
        hours = ((sub[h].values == 1) & Ms).sum(0).astype(float)
        v = np.where(hours > 0, hours, np.nan)
        ax.pcolormesh(x, y, v, cmap=EP.SEQ, shading="nearest", vmin=0, vmax=np.nanmax(v))
        _segment_outlines(ax, fl, case, crop, label=(ax is axes.ravel()[0]))
        EP._map_axes(ax, ext, bnd)
        star = " ★" if h in case["expected"] else ""
        ax.set_title(f"{h}{star}  (max {int(np.nanmax(v))} h)", fontsize=9)
    fig.suptitle(f"{case['title']}: hours flagged per cell inside the case, "
                 f"{case['start']:%Y-%m-%d %H:%M} to {case['end']:%Y-%m-%d %H:%M} UTC "
                 f"(dashed = case area" + (", by segment start" if len(case["segments"]) > 1 else "")
                 + ")", x=0.01, ha="left", fontsize=10, color=EP.INK)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    EP.save(fig, out)


# -------------------------------------------------------------------------
# 2. EVENT DATABASE
# -------------------------------------------------------------------------
def case_labels(events_dir, case):
    files, ndays = day_files(os.path.join(events_dir, "labels"), "event_labels_",
                             case["start"], case["end"])
    if len(files) < ndays:
        return None
    return read_window(files, case["start"], case["end"])


def case_event_table(lab, M, ev):
    """Events touching the case, with their cell-hours inside it."""
    rows, win = [], {}
    for v in lab.data_vars:
        if not v.startswith("event_"):
            continue
        a = lab[v].values
        u, n = np.unique(a[(a > 0) & M], return_counts=True)
        rows += list(zip(u.tolist(), n.tolist()))
        u2, n2 = np.unique(a[a > 0], return_counts=True)       # anywhere, during the window
        win.update(zip(u2.tolist(), n2.tolist()))
    inside = pd.DataFrame(rows, columns=["uid", "cell_hours_in_case"])
    out = ev.merge(inside, on="uid")
    out["share_in_case"] = (out["cell_hours_in_case"] / out["cell_hours"].clip(lower=1)).round(3)
    # share of the event's cell-hours *during the case window* that lie inside the case
    out["share_in_case_window"] = (out["cell_hours_in_case"]
                                   / out["uid"].map(win).clip(lower=1)).round(3)
    return out.sort_values("cell_hours_in_case", ascending=False)


def _clip_to_case(lab, M):
    """Labels cropped to the case area, with everything outside the case set to 0."""
    crop = _crop(M.any(0))
    y0, y1, x0, x1 = crop
    sub = lab.isel(y=slice(y0, y1 + 1), x=slice(x0, x1 + 1)).copy()
    Ms = M[:, y0:y1 + 1, x0:x1 + 1]
    for v in sub.data_vars:
        if v.startswith("event_"):
            sub[v] = sub[v].where(Ms, 0)
    return sub, crop


def _case_dates(case):
    t0, t1 = case["start"], case["end"]
    if t0.year == t1.year and t0.month == t1.month:
        return f"{t0:%b %d}-{t1:%d}, {t1:%Y}"
    return f"{t0:%b %d} - {t1:%b %d}, {t1:%Y}"


def plot_case_single_events(lab, M, case_ev, case, styles, out, bnd):
    """Map of all single-hazard events touching the case (inside the case only)."""
    sub, crop = _clip_to_case(lab, M)
    ext = EP._extent(sub["x"].values, sub["y"].values)
    aspect = (ext[3] - ext[2]) / (ext[1] - ext[0])
    fig, ax = plt.subplots(figsize=(12, min(max(10.5 * aspect, 5.0), 13.5) + 0.6))
    present = EP._draw_footprints(ax, sub, case_ev, styles)
    _segment_outlines(ax, lab, case, crop)
    EP._map_axes(ax, ext, bnd)
    n = case_ev.groupby("hazard").size()
    handles = [Patch(facecolor=styles[h][0], alpha=0.75, hatch=styles[h][1],
                     edgecolor=styles[h][0], label=f"{h} ({n[h]})") for h in present]
    ax.legend(handles=handles, loc="upper left", bbox_to_anchor=(1.01, 1.0),
              frameon=False, fontsize=8, title="events per hazard", title_fontsize=8)
    ax.set_title(f"{case['title']}: {len(case_ev)} single-hazard events ({_case_dates(case)})",
                 fontsize=11)
    EP.save(fig, out)


def case_mh_events(case_ev, links, background=(), split_quiet_hours=None):
    """
    Link the case's single events into multi-hazard events, using the links from
    events.py between events that both touch the case (same rules as events.py):
    background hazards (events.yml linking.background) never connect and are
    attached to the MH events they link to (attached = True); groups are split
    where none of their events is active for more than split_quiet_hours.
    Returns the case events with mh_id / attached columns, and a table per MH event.
    """
    ce = case_ev.copy()
    uids = set(ce["uid"])
    connector = dict(zip(ce["uid"], ~ce["hazard"].isin(set(background))))
    lk = links[links["uid_a"].isin(uids) & links["uid_b"].isin(uids)]

    parent = {u: u for u in uids if connector[u]}

    def root(u):
        while parent[u] != u:
            parent[u] = parent[parent[u]]
            u = parent[u]
        return u

    for a, b in zip(lk["uid_a"], lk["uid_b"]):
        if connector[a] and connector[b]:
            ra, rb = root(a), root(b)
            if ra != rb:
                parent[max(ra, rb)] = min(ra, rb)
    comp = {u: root(u) for u in parent}
    if split_quiet_hours:
        hrs = lambda col: dict(zip(ce["uid"], pd.to_datetime(ce[col]).astype("int64")
                                   // 3_600_000_000_000))
        con_lk = lk[[connector[a] and connector[b] for a, b in zip(lk["uid_a"], lk["uid_b"])]]
        comp, n_split = E.split_quiet(comp, hrs("start"), hrs("end"), con_lk, split_quiet_hours)
        if n_split:
            print(f"  {n_split} linked group(s) split at quiet periods > {split_quiet_hours} h")

    # number MH events by size inside the case (1 = largest)
    ch = ce.set_index("uid")["cell_hours_in_case"]
    size = pd.Series({r: ch[[u for u, c in comp.items() if c == r]].sum()
                      for r in set(comp.values())}).sort_values(ascending=False)
    rank = {r: i + 1 for i, r in enumerate(size.index)}
    ce["mh_id"] = ce["uid"].map(lambda u: rank[comp[u]] if u in comp else np.nan)
    ce["attached"] = False

    # non-connecting long events: attach to the MH events they link to
    extra = []
    for u in uids:
        if connector[u]:
            continue
        partners = set(lk.loc[lk["uid_a"] == u, "uid_b"]) | set(lk.loc[lk["uid_b"] == u, "uid_a"])
        ids = sorted({rank[comp[p]] for p in partners if p in comp})
        for k in ids:
            row = ce[ce["uid"] == u].iloc[0].copy()
            row["mh_id"], row["attached"] = k, True
            extra.append(row)
    ce = ce[ce["mh_id"].notna()]
    if extra:
        ce = pd.concat([ce, pd.DataFrame(extra)], ignore_index=True)
    ce["mh_id"] = ce["mh_id"].astype(int)

    # share of the case: relative to the connecting events (background events excluded)
    total = case_ev.loc[case_ev["uid"].map(connector), "cell_hours_in_case"].sum()
    rows = []
    for k, g in ce.groupby("mh_id"):
        core = g[~g["attached"]]
        att = g[g["attached"]]
        rows.append(dict(
            mh_id=k, n_events=len(core), n_hazard_types=core["hazard"].nunique(),
            hazard_types="|".join(sorted(core["hazard"].unique())),
            attached_hazards="|".join(sorted(att["hazard"].unique())),
            attached=", ".join(f"{r.event_id}" for r in att.itertuples()),
            start=core["start"].min(), end=core["end"].max(),
            cell_hours_in_case=int(core["cell_hours_in_case"].sum()),
            share_of_case=round(float(core["cell_hours_in_case"].sum()) / max(total, 1), 3)))
    tab = pd.DataFrame(rows)
    tab["is_multihazard"] = tab["n_hazard_types"] >= 2
    # number multi-hazard groups first (1..N, largest first), single-hazard groups after
    tab = tab.sort_values(["is_multihazard", "cell_hours_in_case"], ascending=[False, False])
    new_id = {old: i + 1 for i, old in enumerate(tab["mh_id"])}
    tab["mh_id"] = tab["mh_id"].map(new_id)
    ce["mh_id"] = ce["mh_id"].map(new_id)
    return ce, tab.reset_index(drop=True)


def bridge_report(ce, links, mh_id=1, min_days=1.0, top=8):
    """
    Print what holds a multi-hazard event together across days: links between
    its connecting events whose starts are at least `min_days` apart, by hazard
    pair, and the longest quiet period inside it. Use it to find chaining.
    """
    g = ce[(ce["mh_id"] == mh_id) & ~ce["attached"]]
    if g.empty:
        return
    st = dict(zip(g["uid"], g["start"]))
    lk = links[links["uid_a"].isin(st) & links["uid_b"].isin(st)].copy()
    lk["apart_h"] = [abs((st[a] - st[b]) / pd.Timedelta(hours=1))
                     for a, b in zip(lk["uid_a"], lk["uid_b"])]
    far = lk[lk["apart_h"] >= 24 * min_days]
    # longest stretch with none of its events active
    iv = g.sort_values("start")[["start", "end"]].values
    run_end, gap, at = iv[0][1], pd.Timedelta(0), None
    for a, b in iv[1:]:
        if a - run_end > gap:
            gap, at = a - run_end, run_end
        run_end = max(run_end, b)
    print(f"  MH event {mh_id}: {len(g)} events, {len(lk)} links; "
          f"{len(far)} links join events starting >= {min_days:g} day(s) apart")
    if len(far):
        pairs = (far.assign(pair=[" - ".join(sorted(p)) for p in zip(far["hazard_a"], far["hazard_b"])])
                 .groupby(["pair", "relation"]).size().sort_values(ascending=False).head(top))
        for (pair, rel), n in pairs.items():
            print(f"      {pair} ({rel}): {n}")
    if at is not None:
        print(f"    longest quiet period: {gap / pd.Timedelta(hours=1):.0f} h after {pd.Timestamp(at):%m-%d %HZ}")


def _mh_footprint(sub, g):
    """2-D mask: cells covered by any connecting event of one MH event (inside the case)."""
    foot = np.zeros((sub.sizes["y"], sub.sizes["x"]), bool)
    for h in g["hazard"].unique():
        v = f"event_{h}"
        if v in sub:
            foot |= sub[v].isin(g.loc[g["hazard"] == h, "uid"].values).any("time").values
    return foot


def _mh_colors(tab):
    """mh_id -> (color, hatch) for the case's MH events, assigned in time order."""
    mh = tab[tab["is_multihazard"]].sort_values("start")
    n = len(EP.CATEGORICAL)
    return {k: (EP.CATEGORICAL[i % n], EP.HATCHES[(i // n) % len(EP.HATCHES)])
            for i, k in enumerate(mh["mh_id"])}


def _fill(ax, x, y, mask, color, hatch=None, alpha=0.45, lw=1.4):
    f = mask.astype(float)
    ax.pcolormesh(x, y, np.where(mask, 1.0, np.nan), cmap=ListedColormap([color]),
                  shading="nearest", alpha=alpha)
    ax.contour(x, y, f, levels=[0.5], colors=[color], linewidths=lw)
    if hatch:
        ax.contourf(x, y, f, levels=[0.5, 1.5], colors="none", hatches=[hatch])


def _number(ax, x, y, mask, k, color):
    """Number label on a covered cell near the middle of the footprint."""
    yy, xx = np.nonzero(mask)
    o = np.lexsort((xx, yy))
    j = o[len(o) // 2]
    ax.text(x[xx[j]], y[yy[j]], str(k), ha="center", va="center", fontsize=9,
            fontweight="bold", color="white",
            bbox=dict(boxstyle="circle,pad=0.2", fc=color, ec="white", lw=0.8))


def plot_case_conus(lab, ce, tab, case, mem, sets, out, bnd):
    """
    The whole grid during the case window: the case's MH events in color (full
    footprints, numbered as in case_mh_events.png), every other multi-hazard
    event in the US in grey, and the case area dashed. Shows how the case
    compares with what else happened on those days.
    """
    x, y = lab["x"].values, lab["y"].values
    colors = _mh_colors(tab)
    mh_ids = list(colors)
    case_core = ce[ce["mh_id"].isin(mh_ids) & ~ce["attached"]]

    def footprint(uids_by_h):
        m = np.zeros((lab.sizes["y"], lab.sizes["x"]), bool)
        for h, u in uids_by_h.items():
            if f"event_{h}" in lab and len(u):
                m |= lab[f"event_{h}"].isin(u).any("time").values
        return m

    # other multi-hazard events: core events of multi-hazard sets, not in the case's MH events
    att = mem["attached"] if "attached" in mem else mem["attached_long"]
    mh_sets = set(sets.loc[sets["is_multihazard"], "set_id"])
    other = mem[mem["set_id"].isin(mh_sets) & ~att & ~mem["uid"].isin(case_core["uid"])]
    present = set()
    for v in lab.data_vars:
        if v.startswith("event_"):
            present.update(np.unique(lab[v].values).tolist())
    other = other[other["uid"].isin(present)]                 # active during the window
    n_other = other["set_id"].nunique()
    grey = footprint({h: g["uid"].values for h, g in other.groupby("hazard")})

    fig, ax = plt.subplots(figsize=(16, 10.5))
    ext = EP._extent(x, y)
    if grey.any():
        _fill(ax, x, y, grey, "#9a9994", alpha=0.35, lw=0.6)
    for k in mh_ids:
        g = case_core[case_core["mh_id"] == k]
        m = footprint({h: gh["uid"].values for h, gh in g.groupby("hazard")})
        if m.any():
            color, hatch = colors[k]
            _fill(ax, x, y, m, color, hatch, alpha=0.6)
            _number(ax, x, y, m, k, color)
    full = (0, len(y) - 1, 0, len(x) - 1)
    _segment_outlines(ax, lab, case, full, label=False)
    EP._map_axes(ax, ext, bnd)
    handles = [Patch(facecolor=EP.CATEGORICAL[0], alpha=0.6,
                     label=f"multi-hazard events in the case area ({len(mh_ids)})"),
               Patch(facecolor="#9a9994", alpha=0.35,
                     label=f"other multi-hazard events ({n_other})"),
               matplotlib.lines.Line2D([], [], color=EP.INK, ls="--", lw=0.8, label="case area")]
    ax.legend(handles=handles, loc="lower left", frameon=False, fontsize=9)
    ax.set_title(f"Multi-hazard events in the US, {_case_dates(case)} "
                 f"(footprints over the whole period)", fontsize=12)
    EP.save(fig, out)


def plot_case_mh_all(lab, M, ce, tab, case, out, bnd):
    """
    All multi-hazard events of the case on one map, one color per MH event,
    numbered as in case_mh_events.csv. MH events can cover the same cells at
    different times, so footprints are translucent with an outline.
    """
    mh = tab[tab["is_multihazard"]].sort_values("start")
    if mh.empty:
        return
    sub, crop = _clip_to_case(lab, M)
    x, y = sub["x"].values, sub["y"].values
    ext = EP._extent(x, y)
    aspect = (ext[3] - ext[2]) / (ext[1] - ext[0])
    h_map = min(max(10.5 * aspect, 5.0), 13.5)
    fig, (axm, axl) = plt.subplots(1, 2, figsize=(16, h_map + 0.8),
                                   gridspec_kw={"width_ratios": [1.0, 0.55]})
    colors = _mh_colors(tab)
    lines = []
    for r in mh.itertuples():
        color, hatch = colors[r.mh_id]
        foot = _mh_footprint(sub, ce[(ce["mh_id"] == r.mh_id) & ~ce["attached"]])
        if not foot.any():
            continue
        _fill(axm, x, y, foot, color, hatch)
        _number(axm, x, y, foot, r.mh_id, color)
        hz = r.hazard_types.replace("|", ", ")
        bg = f" (+ {r.attached_hazards.replace('|', ', ')})" if isinstance(r.attached_hazards, str) \
            and r.attached_hazards else ""
        lines.append((color, hatch, f"{r.mh_id}  {r.start:%m-%d %H}Z to {r.end:%m-%d %H}Z",
                      f"{hz}{bg}"))
    _segment_outlines(axm, lab, case, crop)
    EP._map_axes(axm, ext, bnd)

    axl.axis("off")
    axl.text(0.0, 0.99, "Multi-hazard events (in time order)", transform=axl.transAxes,
             va="top", fontsize=10, fontweight="bold", color=EP.INK)
    step = min(0.9 / max(len(lines), 1), 0.065)
    for i, (color, hatch, head, body) in enumerate(lines):
        yt = 0.93 - i * step
        axl.add_patch(Rectangle((0.0, yt - 0.011), 0.035, 0.022, transform=axl.transAxes,
                                facecolor=color, alpha=0.6, edgecolor=color, hatch=hatch))
        axl.text(0.05, yt, head, transform=axl.transAxes, va="center", fontsize=9,
                 fontweight="bold", color=EP.INK)
        axl.text(0.05, yt - step * 0.42, textwrap.shorten(body, 70), transform=axl.transAxes,
                 va="center", fontsize=8, color=EP.INK2)
    axl.text(0.0, 0.0, "(+ ...) = background, attached but not linking\n"
                       "Details: case_mh_events.csv, case_mh_members.csv",
             transform=axl.transAxes, va="bottom", fontsize=8, color=EP.MUTED)
    fig.suptitle(f"{case['title']}: {len(lines)} multi-hazard events ({_case_dates(case)})",
                 x=0.01, ha="left", fontsize=12, color=EP.INK)
    fig.tight_layout(rect=(0, 0, 1, 1 - 0.6 / fig.get_figheight()))
    EP.save(fig, out)


def plot_case_mh_event(lab, M, ce, tab, case, out, bnd, mh_id=1, max_list=8):
    """
    One multi-hazard event of the case: its footprint (all its connecting events,
    inside the case) in a single color, and the list of single events it merges.
    """
    r = tab[tab["mh_id"] == mh_id].iloc[0]
    g = ce[(ce["mh_id"] == mh_id) & ~ce["attached"]]
    sub, crop = _clip_to_case(lab, M)
    foot = _mh_footprint(sub, g)
    x, y = sub["x"].values, sub["y"].values
    ext = EP._extent(x, y)
    aspect = (ext[3] - ext[2]) / (ext[1] - ext[0])
    h_map = min(max(9.5 * aspect, 5.0), 12.5)
    fig, (axm, axl) = plt.subplots(1, 2, figsize=(15, h_map + 0.8),
                                   gridspec_kw={"width_ratios": [1.0, 0.4]})
    axm.pcolormesh(x, y, np.where(foot, 1.0, np.nan), cmap=ListedColormap([EP.BAR]),
                   shading="nearest", alpha=0.8)
    axm.contour(x, y, foot.astype(float), levels=[0.5], colors=[EP.BAR], linewidths=1.2)
    _segment_outlines(axm, lab, case, crop)
    EP._map_axes(axm, ext, bnd)
    axm.set_title(f"Footprint inside the case: {int(foot.sum())} cells "
                  f"({int(foot.sum()) * 2500:,} km²)", fontsize=9)

    # list of the single events merged into this MH event
    axl.axis("off")
    lines = [(f"Linked hazards ({len(g)} single events)", "bold")]
    for hz, gh in sorted(g.groupby("hazard"), key=lambda kv: -kv[1]["cell_hours_in_case"].sum()):
        lines.append((f"  {hz} ({len(gh)})", "normal"))
    if r.attached_hazards:
        lines += [("", "normal"), ("Background", "bold")]
        for hz in r.attached_hazards.split("|"):
            lines.append((f"  {hz}", "normal"))
    lines += [("", "normal"), ("Event details: case_mh_members.csv", "normal")]
    for i, (txt, wt) in enumerate(lines):
        axl.text(0.0, 0.95 - i * 0.05, txt, transform=axl.transAxes, va="top",
                 fontsize=10, fontweight=wt,
                 color=EP.MUTED if txt.startswith("Event details") else EP.INK)

    fig.suptitle(f"{case['title']}, multi-hazard event {mh_id} of {int(tab['is_multihazard'].sum())}: "
                 f"{r.hazard_types.replace('|', ', ')}\n"
                 f"{100 * r.share_of_case:.0f}% of the case · {r.start:%m-%d %H}Z to "
                 f"{r.end:%m-%d %H}Z UTC",
                 x=0.01, ha="left", fontsize=11, color=EP.INK)
    fig.tight_layout(rect=(0, 0, 1, 1 - 0.8 / fig.get_figheight()))
    EP.save(fig, out)


def case_set_table(case_ev, sets, mem, ev):
    """Sets touched by the case and how much of each lies inside it."""
    m = mem[mem["uid"].isin(case_ev["uid"])]
    inside = case_ev.set_index("uid")["cell_hours_in_case"]
    total = ev.set_index("uid")["cell_hours"]
    rows = []
    core = mem[~mem["attached_long"]] if "attached_long" in mem else mem
    for sid, g in m.groupby("set_id"):
        all_uids = core.loc[core["set_id"] == sid, "uid"]      # attached long events excluded
        if all_uids.empty:
            all_uids = mem.loc[mem["set_id"] == sid, "uid"]
        gin = g[g["uid"].isin(all_uids)]
        rows.append(dict(set_id=sid, events_in_case=len(g), events_in_set=len(mem[mem["set_id"] == sid]),
                         cell_hours_in_case=int(inside.reindex(g["uid"]).sum()),
                         share_of_set_in_case=round(float(inside.reindex(gin["uid"]).sum())
                                                    / max(float(total.reindex(all_uids).sum()), 1), 3)))
    out = pd.DataFrame(rows)
    if out.empty:
        return out
    out = out.merge(sets[["set_id", "n_hazard_types", "hazard_types", "start", "end",
                          "duration_hours", "is_multihazard"]], on="set_id")
    return out.sort_values("cell_hours_in_case", ascending=False)


# -------------------------------------------------------------------------
# DRIVER
# -------------------------------------------------------------------------
def run_case(name, case, flag_dir, events_dir, out_dir, bnd, pad_days=1):
    print(f"\n=== {name}: {case['title']}  ({case['start']:%Y-%m-%d %H:%M} to "
          f"{case['end']:%Y-%m-%d %H:%M} UTC, {len(case['segments'])} segment(s))")
    cdir = os.path.join(out_dir, name)
    os.makedirs(cdir, exist_ok=True)
    for f in os.listdir(cdir):                    # drop plots from earlier runs
        if f.startswith(("case_mh_event", "case_card")) and f.endswith(".png"):
            os.remove(os.path.join(cdir, f))

    files, ndays = day_files(flag_dir, "hazard_flags_", case["start"], case["end"])
    if not files:
        print(f"  ! no flag files for these days in {flag_dir}: run hazard_flags.py for "
              f"{case['start']:%Y-%m-%d} to {case['end']:%Y-%m-%d}")
        return pd.DataFrame()
    if len(files) < ndays:
        print(f"  ! only {len(files)} of {ndays} days have flag files (missing days = no data)")
    keep = lambda n, da: n not in SKIP and "time" in da.dims
    fl = read_window(files, case["start"], case["end"], keep)
    hazards = [h for h in fl.data_vars if h not in SKIP
               and fl[h].attrs.get("kind", "hazard") == "hazard"]
    styles = EP.hazard_styles(hazards)
    M = case_mask(fl, case)

    t0p, t1p = case["start"] - pd.Timedelta(days=pad_days), case["end"] + pd.Timedelta(days=pad_days)
    pfiles, _ = day_files(flag_dir, "hazard_flags_", t0p, t1p)
    pad = read_window(pfiles, t0p, t1p, keep)

    summ = flag_summary(fl, M, hazards, case["expected"])
    plot_flags_timeline(pad, case_mask(pad, case, outside="nearest"), hazards, case, styles,
                        os.path.join(cdir, "flags_timeline.png"))
    plot_flags_map(fl, M, hazards, case, styles, os.path.join(cdir, "flags_map.png"), bnd)

    # ---- event database ----
    summ["n_events"] = np.nan
    summ["largest_event"] = ""
    lab = case_labels(events_dir, case) if events_dir else None
    if lab is None:
        print("  event database does not cover these days: only flags checked "
              "(run events.py over the case days)")
    else:
        ev, links, sets, all_hz, mem = EP.load(events_dir)
        Ml = M if lab["event_" + all_hz[0]].shape == M.shape else case_mask(lab, case)
        cev = case_event_table(lab, Ml, ev)
        cev.to_csv(os.path.join(cdir, "case_events.csv"), index=False)
        cs = case_set_table(cev, sets, mem, ev)
        cs.to_csv(os.path.join(cdir, "case_sets.csv"), index=False)
        for i, r in summ.iterrows():
            e = cev[cev["hazard"] == r.hazard]
            summ.at[i, "n_events"] = len(e)
            if len(e):
                b = e.iloc[0]
                summ.at[i, "largest_event"] = (f"{b.event_id} ({int(b.cell_hours_in_case)} "
                                               f"cell-h in case, {int(b.n_cells)} cells overall)")
        print(f"  events touching the case: {len(cev)} · sets: {len(cs)}")
        big = cev[(cev["share_in_case"] < 0.25) & (cev["n_cells"] >= 200)]
        if len(big):
            print(f"  ! {len(big)} large events lie mostly outside the case (e.g. "
                  f"{big.iloc[0].event_id}: {int(big.iloc[0].n_cells)} cells, "
                  f"{100 * big.iloc[0].share_in_case:.0f}% inside): events.yml may merge "
                  f"too much for {', '.join(sorted(big['hazard'].unique()))}")
        if len(cs):
            top = cs.iloc[0]
            print(f"  main set: {top.set_id} ({top.hazard_types}; {top.events_in_case} of "
                  f"{top.events_in_set} events in the case, "
                  f"{100 * top.share_of_set_in_case:.0f}% of its cell-hours inside)")
        if len(cev):
            sty = EP.hazard_styles(all_hz)
            plot_case_single_events(lab, Ml, cev, case, sty,
                                    os.path.join(cdir, "case_single_events.png"), bnd)
            lk_cfg = _events_linking(events_dir)
            ce, mh = case_mh_events(cev, links, lk_cfg["background"],
                                    case.get("split_quiet_hours", lk_cfg["split_quiet_hours"]))
            ce.to_csv(os.path.join(cdir, "case_mh_members.csv"), index=False)
            mh.to_csv(os.path.join(cdir, "case_mh_events.csv"), index=False)
            top = mh.iloc[0]
            print(f"  linked inside the case: {len(mh)} groups, "
                  f"{int(mh['is_multihazard'].sum())} multi-hazard; MH event 1 = "
                  f"{top.hazard_types} ({top.n_events} events, "
                  f"{100 * top.share_of_case:.0f}% of the case)")
            bridge_report(ce, links, mh_id=1)
            plot_case_mh_all(lab, Ml, ce, mh, case, os.path.join(cdir, "case_mh_events.png"), bnd)
            plot_case_conus(lab, ce, mh, case, mem, sets,
                            os.path.join(cdir, "case_mh_events_conus.png"), bnd)
            for k in mh.loc[mh["is_multihazard"], "mh_id"].head(case.get("mh_plots", 2)):
                plot_case_mh_event(lab, Ml, ce, mh, case,
                                   os.path.join(cdir, f"case_mh_event_{k}.png"), bnd, mh_id=k)

    # ---- verdict ----
    for h in case["expected"]:
        r = summ[summ["hazard"] == h]
        if r.empty:
            print(f"  ? {h}: not in the flag files")
        elif r.iloc[0].flagged_cell_hours == 0:
            print(f"  ✗ {h}: expected but never flagged in the case (check hazards.yml)")
        else:
            r = r.iloc[0]
            print(f"  ✓ {h}: {r.flagged_cell_hours} cell-hours, up to {r.peak_cells_one_hour} "
                  f"cells at {r.peak_hour:%m-%d %H:%M}")
    other = summ[(~summ["expected"]) & (summ["flagged_cell_hours"] > 0)]
    if len(other):
        print("  also flagged: " + ", ".join(f"{r.hazard} ({r.flagged_cell_hours})"
                                            for r in other.itertuples()))
    summ.insert(0, "case", name)
    return summ


def _events_linking(events_dir):
    """Linking rules the event database was built with (events_used.yml)."""
    p = os.path.join(events_dir, "events_used.yml")
    cfg = E.load_config(p) if os.path.exists(p) else E.load_config()
    return cfg["linking"]


def clip_case(case, start=None, end=None):
    """
    Case cut to [start, end] (whole days if given as dates). Segments outside are
    dropped and the others shortened. Returns None if nothing is left.
    """
    t0 = pd.Timestamp(start) if start else case["start"]
    t1 = pd.Timestamp(end) if end else case["end"]
    if end and len(str(end)) <= 10:                      # a date: include the whole day
        t1 = t1 + pd.Timedelta(hours=23)
    segs = []
    for s in case["segments"]:
        a, b = max(s["start"], t0), min(s["end"], t1)
        if a <= b:
            segs.append({**s, "start": a, "end": b})
    if not segs:
        return None
    return {**case, "segments": segs, "start": min(s["start"] for s in segs),
            "end": max(s["end"] for s in segs)}


def run(flag_dir, events_dir, cases_path=DEFAULT_CASES, out_dir=None, only=None,
        boundaries_src="census", start=None, end=None):
    """start / end (YYYY-MM-DD or YYYY-MM-DDTHH:MM): look at only part of each case;
    output goes to <case>_<start>-<end>/ so the full-case plots are kept."""
    out_dir = out_dir or os.path.join(os.path.dirname(flag_dir.rstrip("/")), "cases")
    os.makedirs(out_dir, exist_ok=True)
    cases = load_cases(cases_path, only)
    if start or end:
        clipped = {}
        for n, c in cases.items():
            cc = clip_case(c, start, end)
            if cc is None:
                print(f"  {n}: nothing between {start} and {end}, skipped")
                continue
            clipped[f"{n}_{cc['start']:%m%d}-{cc['end']:%m%d}"] = cc
        cases = clipped
    bnd = EP.boundaries(boundaries_src, cache_dir=out_dir)
    tables = [run_case(n, c, flag_dir, events_dir, out_dir, bnd) for n, c in cases.items()]
    tables = [t for t in tables if len(t)]
    if tables:
        out = pd.concat(tables, ignore_index=True)
        out.to_csv(os.path.join(out_dir, "cases_summary.csv"), index=False)
        print(f"\nSaved {os.path.join(out_dir, 'cases_summary.csv')}")
        return out


if __name__ == "__main__":
    PATH = "/Volumes/MLIA_active_data/gridresilience/data/terrestrial/V3"
    p = argparse.ArgumentParser(description="Look for known events in flags and events")
    p.add_argument("--flag_dir", default=f"{PATH}/hazard_flags")
    p.add_argument("--events_dir", default=f"{PATH}/events",
                   help="events.py output covering the case days ('' = flags only)")
    p.add_argument("--cases", default=DEFAULT_CASES)
    p.add_argument("--out_dir", help="default: <PATH>/cases")
    p.add_argument("--only", nargs="+", help="case names to run (default: all)")
    p.add_argument("--boundaries", default="census")
    p.add_argument("--start", help="look at only part of the case: first day (YYYY-MM-DD) "
                                   "or hour (YYYY-MM-DDTHH:MM), UTC")
    p.add_argument("--end", help="last day (whole day included) or hour, UTC")
    a = p.parse_args()
    run(a.flag_dir, a.events_dir or None, a.cases, a.out_dir, a.only, a.boundaries,
        a.start, a.end)
