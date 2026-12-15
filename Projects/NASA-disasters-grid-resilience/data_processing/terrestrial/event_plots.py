#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Plots of the multi-hazard event database written by events.py.

Reads events.csv, links.csv, sets.csv and labels/event_labels_YYYYMMDD.nc from
an events.py output folder and saves (in out_dir):

  Summaries
    events_per_hazard.png     number of events per hazard, alone vs in a multi-hazard set
    events_per_day.png        events starting per day, one small panel per hazard
    combinations.png          most common hazard combinations: MH events (mh_events.csv)
                              and multi-hazard sets
    links.png                 which hazard occurs with which (concurrent links); a second
                              panel for sequential links only if there are any
    sizes.png                 duration and area of events, per hazard
  Maps
    multihazard_map.png       per grid cell: hours with hazard activity inside an MH event
                              and number of distinct MH events
  One card per set (sets with the largest MH events)
    set_<id>.png              footprint of each hazard, MH events outlined in black (core
                              cells hit by all of the set's hazards cross-hatched, cells
                              added through 2+ hazards hatched),
                              and a timeline of the set's events with MH event periods shaded
    set_<id>.gif              hour-by-hour animation of the set (first --animate sets)

MH events (mh_events.csv, mh_event labels) come from the `extract` step of events.py.
Older outputs without them fall back to the set-based plots.

Hazard colors are fixed per hazard (same color in every plot). There are 8
colors; hazards 9-16 reuse them with hatching, so no two hazards look the same.
"""

import argparse
import glob
import os
import textwrap

import numpy as np
import pandas as pd
import xarray as xr
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap, ListedColormap
from matplotlib.patches import Patch
from matplotlib.ticker import FuncFormatter, LogLocator, MaxNLocator, NullFormatter
from mpl_toolkits.axes_grid1 import make_axes_locatable

# -------------------------------------------------------------------------
# STYLE
# -------------------------------------------------------------------------
# validated categorical palette (8 slots, fixed order, light surface)
CATEGORICAL = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100",
               "#e87ba4", "#008300", "#6250d6", "#e34948"]
HATCHES = [None, "////", "\\\\\\\\", "...."]
SEQ = LinearSegmentedColormap.from_list(
    "seq_blue", ["#f4f8fd", "#cde2fb", "#86b6ef", "#3987e5", "#1c5cab", "#0d366b"])
SEQ.set_bad("#ffffff")
INK, INK2, MUTED, GRID = "#222222", "#444444", "#6b6a66", "#e6e5e1"
BAR = "#2a78d6"
BAR_LIGHT = "#9ec5f4"
MH_EDGE = "#111111"              # outline of MH event cells on maps
MH_SHADE = "#d9d8d4"             # MH event periods on timelines

# boxplot orientation: `orientation` (matplotlib >= 3.10) replaces `vert`
_mpl = tuple(int(v) for v in matplotlib.__version__.split(".")[:2])
HORIZONTAL = {"orientation": "horizontal"} if _mpl >= (3, 10) else {"vert": False}

plt.rcParams.update({
    "font.size": 9, "axes.titlesize": 10, "axes.titlelocation": "left",
    "axes.edgecolor": GRID, "axes.labelcolor": INK2, "xtick.color": INK2,
    "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": False, "figure.facecolor": "white", "savefig.facecolor": "white",
})


# Fixed slot per hazard, so a hazard has the same color in every run and plot,
# whatever subset of hazards is present (order of hazards.yml). New hazards
# not listed here take the next free slots.
HAZARD_ORDER = ["severe_convection", "extreme_wind", "flood", "extreme_heat",
                "extreme_cold", "heavy_snow", "fire_weather",
                "lightning", "convective_storm", "deep_convection", "vil_density",
                "heavy_rain_72h", "dry_air", "low_visibility"]


def hazard_styles(hazards):
    """hazard -> (color, hatch). Fixed per hazard name, never by rank or by what is present."""
    order = HAZARD_ORDER + [h for h in hazards if h not in HAZARD_ORDER]
    out = {}
    for h in hazards:
        i = order.index(h)
        out[h] = (CATEGORICAL[i % 8], HATCHES[(i // 8) % len(HATCHES)])
    return out


def style_axes(ax, grid_axis="x"):
    ax.spines["left"].set_color(GRID)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(length=0)
    if grid_axis:
        ax.grid(axis=grid_axis, color=GRID, linewidth=0.6)
        ax.set_axisbelow(True)


def save(fig, path):
    fig.savefig(path, dpi=150, bbox_inches="tight")
    plt.close(fig)
    print(f"Saved {path}")


# -------------------------------------------------------------------------
# LOAD
# -------------------------------------------------------------------------
def load(events_dir):
    ev = pd.read_csv(os.path.join(events_dir, "events.csv"),
                     parse_dates=["start", "end", "peak_time"])
    links = pd.read_csv(os.path.join(events_dir, "links.csv"))
    sets = pd.read_csv(os.path.join(events_dir, "sets.csv"), parse_dates=["start", "end"])
    hazards = list(dict.fromkeys(ev["hazard"]))      # order of hazards.yml
    mp = os.path.join(events_dir, "set_members.csv")
    members = pd.read_csv(mp) if os.path.exists(mp) else ev[["set_id", "uid"]]
    if "attached_long" not in members:              # attached = background event
        members = members.assign(attached_long=members["attached"] if "attached" in members
                                 else False)
    hp = os.path.join(events_dir, "mh_events.csv")
    mh = (pd.read_csv(hp, parse_dates=["start", "end", "peak_time"]) if os.path.exists(hp)
          else None)
    if mh is None:
        print("  no mh_events.csv (older events.py run): MH event plots fall back to sets")
    return ev, links, sets, hazards, members, mh    # members: set -> events (incl. attached long ones)


def label_files(events_dir, start, end):
    days = pd.date_range(pd.Timestamp(start).normalize(), pd.Timestamp(end).normalize())
    files = [os.path.join(events_dir, "labels", f"event_labels_{d:%Y%m%d}.nc") for d in days]
    return [f for f in files if os.path.exists(f)]


def boundaries(path, cache_dir, epsg=5070):
    """State outlines (same source as hazard_maps.py); None if unavailable."""
    if not path:
        return None
    try:
        from hazard_maps import _boundaries
    except ImportError:
        try:
            from data_processing.terrestrial.hazard_maps import _boundaries
        except ImportError:
            print("  ! boundaries not drawn (hazard_maps.py not importable)")
            return None
    return _boundaries(path, epsg, cache_dir)


# -------------------------------------------------------------------------
# SUMMARIES
# -------------------------------------------------------------------------
def plot_events_per_hazard(ev, hazards, out):
    multi = ev["set_n_hazard_types"] >= 2
    tab = pd.DataFrame({"in a multi-hazard set": ev[multi].groupby("hazard").size(),
                        "alone": ev[~multi].groupby("hazard").size()}).reindex(hazards).fillna(0)
    tab = tab.iloc[::-1]
    fig, ax = plt.subplots(figsize=(7, 0.32 * len(hazards) + 1.2))
    y = np.arange(len(tab))
    ax.barh(y, tab.iloc[:, 0], color=BAR, height=0.7, edgecolor="white", linewidth=1)
    ax.barh(y, tab.iloc[:, 1], left=tab.iloc[:, 0], color=BAR_LIGHT, height=0.7,
            edgecolor="white", linewidth=1)
    ax.set_yticks(y, tab.index)
    for yi, (a, b) in zip(y, tab.values):
        share = 100 * a / (a + b) if a + b else 0
        ax.text(a + b, yi, f"  {int(a + b)}  ({share:.0f}% multi-hazard)",
                va="center", fontsize=8, color=MUTED)
    ax.set_xlabel("events")
    ax.set_xlim(0, tab.sum(axis=1).max() * 1.35 if len(tab) else 1)
    ax.legend(handles=[Patch(color=BAR, label="in a multi-hazard set"),
                       Patch(color=BAR_LIGHT, label="alone")],
              loc="lower right", frameon=False, fontsize=8)
    ax.set_title("Single-hazard events per hazard")
    style_axes(ax)
    save(fig, out)


def plot_events_per_day(ev, hazards, out):
    days = pd.date_range(ev["start"].min().normalize(), ev["end"].max().normalize())
    n = len(hazards)
    fig, axes = plt.subplots(n, 1, figsize=(9, 0.6 * n + 1.0), sharex=True, squeeze=False)
    counts = ev.groupby([ev["hazard"], ev["start"].dt.normalize()]).size()
    ymax = counts.max() if len(counts) else 1
    for ax, h in zip(axes[:, 0], hazards):
        c = counts.get(h, pd.Series(dtype=float)).reindex(days, fill_value=0)
        ax.bar(c.index, c.values, width=0.8, color=BAR)
        ax.set_ylim(0, ymax * 1.1)
        ax.set_yticks([])
        ax.text(-0.01, 0.5, h, transform=ax.transAxes, ha="right", va="center", fontsize=8, color=INK2)
        ax.text(1.0, 0.85, f"{int(c.sum())}", transform=ax.transAxes, ha="right",
                va="top", fontsize=7, color=MUTED)
        for s in ("left",):
            ax.spines[s].set_visible(False)
        ax.spines["bottom"].set_color(GRID)
        ax.tick_params(length=0)
    axes[0, 0].set_title(f"Events starting per day (same scale in every panel; max {int(ymax)})")
    fig.autofmt_xdate()
    save(fig, out)


def _combo_panel(ax, combos, n_total, unit, top):
    c = combos.str.replace("|", " + ", regex=False).value_counts().head(top).iloc[::-1]
    ax.barh(np.arange(len(c)), c.values, color=BAR, height=0.7)
    ax.set_yticks(np.arange(len(c)), [textwrap.shorten(s, 60) for s in c.index])
    for i, v in enumerate(c.values):
        ax.text(v, i, f"  {v}", va="center", fontsize=8, color=MUTED)
    ax.set_xlabel(unit)
    ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    ax.set_title(f"Top {len(c)} of {combos.nunique()} combinations ({n_total} {unit})")
    style_axes(ax)


def plot_combinations(sets, out, mh=None, top=15):
    """Most common hazard combinations: MH events (where hazards overlap) and MH sets."""
    msets = sets[sets["is_multihazard"]]
    panels = []
    if mh is not None and len(mh):
        panels.append((mh["hazard_types"], len(mh), "MH events"))
    if len(msets):
        panels.append((msets["hazard_types"], len(msets), "multi-hazard sets"))
    if not panels:
        print("  no multi-hazard events: combinations.png skipped")
        return
    nrow = max(min(top, p[0].nunique()) for p in panels)
    fig, axes = plt.subplots(1, len(panels), figsize=(8 * len(panels), 0.32 * nrow + 1.4),
                             squeeze=False)
    for ax, (combos, n, unit) in zip(axes[0], panels):
        _combo_panel(ax, combos, n, unit, top)
    fig.tight_layout()
    save(fig, out)


def _heatmap(ax, mat, title, annot=None):
    m = mat.values.astype(float)
    im = ax.imshow(np.where(m > 0, m, np.nan), cmap=SEQ, vmin=0, vmax=np.nanmax(m) if np.nanmax(m) > 0 else 1)
    ax.set_xticks(range(mat.shape[1]), mat.columns, rotation=60, ha="right")
    ax.set_yticks(range(mat.shape[0]), mat.index)
    vmax = np.nanmax(m) if np.nanmax(m) > 0 else 1
    for i in range(m.shape[0]):
        for j in range(m.shape[1]):
            if m[i, j] > 0:
                txt = f"{int(m[i, j])}" + (f"\n{annot.iat[i, j]}" if annot is not None and annot.iat[i, j] else "")
                ax.text(j, i, txt, ha="center", va="center", fontsize=6.5,
                        color="white" if m[i, j] > 0.55 * vmax else INK)
    ax.set_xticks(np.arange(-.5, m.shape[1]), minor=True)
    ax.set_yticks(np.arange(-.5, m.shape[0]), minor=True)
    ax.grid(which="minor", color="white", linewidth=1.5)
    ax.tick_params(which="both", length=0)
    for s in ax.spines.values():
        s.set_visible(False)
    ax.set_title(title)
    return im


def plot_links(links, hazards, out):
    if links.empty:
        print("  no links: links.png skipped")
        return
    hz = [h for h in hazards if h in set(links["hazard_a"]) | set(links["hazard_b"])]
    conc = links[links["relation"] == "concurrent"]
    seq = links[links["relation"] == "sequential"]
    cm = pd.DataFrame(0, index=hz, columns=hz)
    for a, b in zip(conc["hazard_a"], conc["hazard_b"]):
        cm.loc[a, b] += 1
        if a != b:
            cm.loc[b, a] += 1
    size = 0.45 * len(hz) + 2.5
    if seq.empty:                                  # no lag_hours in events.yml: one panel
        fig, ax = plt.subplots(figsize=(size, size))
        _heatmap(ax, cm, "Concurrent links (same cell, same hour)")
        fig.tight_layout()
        save(fig, out)
        return
    sm = pd.crosstab(seq["hazard_a"], seq["hazard_b"]).reindex(index=hz, columns=hz, fill_value=0)
    gap = (seq.groupby(["hazard_a", "hazard_b"])["gap_hours"].median()
              .unstack().reindex(index=hz, columns=hz))
    fmt = lambda v: f"{v:.0f} h" if pd.notna(v) else ""
    gap_txt = gap.map(fmt) if hasattr(pd.DataFrame, "map") else gap.applymap(fmt)   # pandas < 2.1
    fig, axes = plt.subplots(1, 2, figsize=(2 * size, size))
    _heatmap(axes[0], cm, "Concurrent links (same cell, same hour)")
    _heatmap(axes[1], sm, "Sequential links: row hazard first, column follows\n(count, median gap)",
             annot=gap_txt)
    axes[1].set_xlabel("following hazard")
    axes[1].set_ylabel("leading hazard")
    fig.tight_layout()
    save(fig, out)


def plot_sizes(ev, hazards, out):
    fig, axes = plt.subplots(1, 2, figsize=(10, 0.32 * len(hazards) + 1.5), sharey=True)
    data_h = [h for h in hazards][::-1]
    for ax, col, label in ((axes[0], "duration_hours", "duration (hours)"),
                           (axes[1], "n_cells", "area (50 km grid cells)")):
        vals = [ev.loc[ev["hazard"] == h, col].values for h in data_h]
        ax.boxplot([v if len(v) else [np.nan] for v in vals], **HORIZONTAL, widths=0.55,
                   patch_artist=True, showfliers=True,
                   boxprops=dict(facecolor=BAR_LIGHT, edgecolor=BAR, linewidth=1),
                   medianprops=dict(color=INK, linewidth=1.5),
                   whiskerprops=dict(color=BAR), capprops=dict(color=BAR),
                   flierprops=dict(marker="o", markersize=2.5, markerfacecolor=BAR,
                                   markeredgecolor="none", alpha=0.5))
        ax.set_xscale("log")
        ax.xaxis.set_major_locator(LogLocator(base=10, subs=(1, 2, 5)))
        ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:,.0f}" if v >= 1 else f"{v:g}"))
        ax.xaxis.set_minor_formatter(NullFormatter())
        ax.set_xlabel(label + ", log scale")
        style_axes(ax)
    axes[0].set_yticks(range(1, len(data_h) + 1), data_h)
    axes[0].set_title("Event duration")
    axes[1].set_title("Event area (1 cell = 2,500 km²)")
    for i, h in enumerate(data_h, start=1):
        axes[1].text(1.0, i, f"  n={int((ev['hazard'] == h).sum())}", va="center",
                     fontsize=7, color=MUTED, transform=axes[1].get_yaxis_transform())
    save(fig, out)


# -------------------------------------------------------------------------
# MAPS
# -------------------------------------------------------------------------
def _extent(x, y):
    dx, dy = np.diff(x).mean() / 2, np.diff(y).mean() / 2
    return (x.min() - dx, x.max() + dx, y.min() - dy, y.max() + dy)


def _map_axes(ax, extent, bnd):
    if bnd is not None:
        bnd.boundary.plot(ax=ax, color="#9a9994", linewidth=0.4)
    ax.set_xlim(extent[0], extent[1])
    ax.set_ylim(extent[2], extent[3])
    ax.set_aspect("equal")
    ax.set_xticks([]); ax.set_yticks([])
    ax.set_xlabel(""); ax.set_ylabel("")
    for s in ax.spines.values():
        s.set_visible(False)


def plot_multihazard_map(events_dir, sets, out, bnd):
    """
    Per cell: hours with any of the set's hazards inside an MH event (an MH event is
    the area hit by all of a set's hazards) and the number of distinct MH events.
    Uses the mh_event / n_overlap labels from events.py; older label files without
    them use n_active >= 2 and mh_set instead.
    """
    files = sorted(glob.glob(os.path.join(events_dir, "labels", "event_labels_*.nc")))
    if not files:
        print("  no label files: multihazard_map.png skipped")
        return
    hours, keys, x, y, old = None, [], None, None, False
    for fp in files:
        with xr.open_dataset(fp) as ds:
            if hours is None:
                x, y = ds["x"].values, ds["y"].values
                hours = np.zeros((len(y), len(x)), np.int32)
                old = "mh_event" not in ds
            if old:
                on = ds["n_active"].values >= 2
                ids = np.where(on, ds["mh_set"].values, 0)
            else:
                ids = ds["mh_event"].values
                on = (ds["n_overlap"].values > 0) if "n_overlap" in ds else ids > 0
        hours += on.sum(0)
        tt, jj, ii = np.nonzero(on)
        keys.append((jj.astype(np.int64) * len(x) + ii) * 2**31 + ids[tt, jj, ii])
    keys = np.unique(np.concatenate(keys)) if keys else np.empty(0, np.int64)
    n_ev = np.bincount(keys // 2**31, minlength=hours.size).reshape(hours.shape).astype(float)
    what = "multi-hazard sets with 2+ hazards in the cell" if old else "MH events"
    ext = _extent(x, y)
    aspect = (ext[3] - ext[2]) / (ext[1] - ext[0])
    fig, axes = plt.subplots(1, 2, figsize=(13, 6.5 * aspect + 1.2))
    for ax, val, title in ((axes[0], hours.astype(float),
                            "Hours with hazards inside an MH event" if not old
                            else "Hours with 2 or more hazards at once"),
                           (axes[1], n_ev, f"Distinct {what}")):
        v = np.where(val > 0, val, np.nan)
        vmax = np.nanmax(v) if np.isfinite(v).any() else 1
        im = ax.pcolormesh(x, y, v, cmap=SEQ, shading="nearest", vmin=0, vmax=vmax)
        _map_axes(ax, ext, bnd)
        ax.set_title(title)
        cax = make_axes_locatable(ax).append_axes("right", size="3%", pad=0.06)
        cb = fig.colorbar(im, cax=cax)
        cb.ax.yaxis.set_major_locator(MaxNLocator(integer=True))
        cb.outline.set_visible(False)
        cb.ax.tick_params(length=0, labelsize=7)
    d0 = pd.Timestamp(os.path.basename(files[0])[13:21])
    d1 = pd.Timestamp(os.path.basename(files[-1])[13:21])
    fig.suptitle(f"MH events (areas hit by all of a set's hazards), {d0:%Y-%m-%d} to "
                 f"{d1:%Y-%m-%d} (white = none)",
                 x=0.01, ha="left", fontsize=11, color=INK)
    save(fig, out)


# -------------------------------------------------------------------------
# SET CARDS
# -------------------------------------------------------------------------
def _set_data(events_dir, set_row, ev, mem):
    mem = mem[mem["set_id"] == set_row.set_id]
    members = ev[ev["uid"].isin(mem["uid"])].copy()
    members["attached_long"] = members["uid"].isin(mem.loc[mem["attached_long"], "uid"])
    members = members.sort_values(["start", "uid"])
    files = label_files(events_dir, set_row.start, set_row.end)
    ds = None
    if files:                                 # plain concat: no dask needed
        parts = []
        for f in files:
            with xr.open_dataset(f) as d:
                parts.append(d.load())
        ds = xr.concat(parts, dim="time", data_vars="minimal", coords="minimal",
                       compat="override", join="override")
    return members, ds


def _zoom(ds, members, margin=3):
    """Zoom on the set's own events; attached background events (e.g. a heat wave
    covering half the country) are drawn but do not widen the map."""
    core = members[~members["attached_long"]] if "attached_long" in members else members
    core = core if len(core) else members
    y0 = max(int(core["y0"].min()) - margin, 0)
    y1 = min(int(core["y1"].max()) + margin, ds.sizes["y"] - 1)
    x0 = max(int(core["x0"].min()) - margin, 0)
    x1 = min(int(core["x1"].max()) + margin, ds.sizes["x"] - 1)
    # keep at least ~12 cells across so small sets still show context
    while (x1 - x0) < 12 and (x0 > 0 or x1 < ds.sizes["x"] - 1):
        x0, x1 = max(x0 - 1, 0), min(x1 + 1, ds.sizes["x"] - 1)
    while (y1 - y0) < 8 and (y0 > 0 or y1 < ds.sizes["y"] - 1):
        y0, y1 = max(y0 - 1, 0), min(y1 + 1, ds.sizes["y"] - 1)
    return ds.isel(y=slice(y0, y1 + 1), x=slice(x0, x1 + 1))


def _cell_outline(ax, x, y, m, color, lw=1.2, zorder=3):
    """Outline a boolean cell mask along cell edges (no smoothing)."""
    from matplotlib.collections import LineCollection
    if not m.any():
        return
    dx = np.diff(x).mean() if len(x) > 1 else 1.0
    dy = np.diff(y).mean() if len(y) > 1 else 1.0
    xe = np.r_[x - dx / 2, x[-1] + dx / 2]          # cell edges (increasing or decreasing)
    ye = np.r_[y - dy / 2, y[-1] + dy / 2]
    p = np.pad(m, 1, constant_values=False)
    segs = []
    jj, ii = np.nonzero(p[1:-1, 1:-1] & ~p[:-2, 1:-1])      # boundary below row j
    segs += [((xe[i], ye[j]), (xe[i + 1], ye[j])) for j, i in zip(jj, ii)]
    jj, ii = np.nonzero(p[1:-1, 1:-1] & ~p[2:, 1:-1])       # boundary above row j
    segs += [((xe[i], ye[j + 1]), (xe[i + 1], ye[j + 1])) for j, i in zip(jj, ii)]
    jj, ii = np.nonzero(p[1:-1, 1:-1] & ~p[1:-1, :-2])      # left of column i
    segs += [((xe[i], ye[j]), (xe[i], ye[j + 1])) for j, i in zip(jj, ii)]
    jj, ii = np.nonzero(p[1:-1, 1:-1] & ~p[1:-1, 2:])       # right of column i
    segs += [((xe[i + 1], ye[j]), (xe[i + 1], ye[j + 1])) for j, i in zip(jj, ii)]
    ax.add_collection(LineCollection(segs, colors=color, linewidths=lw, zorder=zorder))


def _cell_hatch(ax, x, y, m, color, hatch, zorder=4):
    """Hatch whole cells of a boolean mask (square cells, no smoothing)."""
    from matplotlib.collections import PatchCollection
    from matplotlib.patches import Rectangle
    dx = np.diff(x).mean() if len(x) > 1 else 1.0
    dy = np.diff(y).mean() if len(y) > 1 else 1.0
    jj, ii = np.nonzero(m)
    rects = [Rectangle((x[i] - dx / 2, y[j] - dy / 2), dx, dy) for j, i in zip(jj, ii)]
    ax.add_collection(PatchCollection(rects, facecolor="none", edgecolor=color, hatch=hatch,
                                      linewidth=0, zorder=zorder))


def _draw_footprints(ax, sub, members, styles, time_sel=None, mh_ids=()):
    """
    Each hazard: light fill + outline along cell edges. Cells of the set's MH events
    (hit by all of the set's hazards): dark outline and hatching on top.
    Returns (hazards drawn, whether any MH cells were drawn).
    """
    x, y = sub["x"].values, sub["y"].values
    present = []
    for h in dict.fromkeys(members["hazard"]):
        var = f"event_{h}"
        if var not in sub:
            continue
        uids = members.loc[members["hazard"] == h, "uid"].values
        lab = sub[var] if time_sel is None else sub[var].isel(time=time_sel)
        m = lab.isin(uids)
        if "time" in m.dims:
            m = m.any("time")
        m = m.values
        if not m.any():
            continue
        color, hatch = styles[h]
        bgnd = bool(members.loc[members["hazard"] == h, "attached_long"].all()) \
            if "attached_long" in members else False
        ax.pcolormesh(x, y, np.where(m, 1.0, np.nan), cmap=ListedColormap([color]),
                      shading="nearest", alpha=0.18 if bgnd else 0.35, zorder=1)
        _cell_outline(ax, x, y, m, color, lw=0.8 if bgnd else 1.4, zorder=2)
        if hatch:
            _cell_hatch(ax, x, y, m, color, hatch, zorder=2)
        present.append(h)
    drew_mh = False
    if len(mh_ids) and "mh_event" in sub:
        sel = (lambda v: sub[v]) if time_sel is None else (lambda v: sub[v].isel(time=time_sel))
        m = sel("mh_event").isin(list(mh_ids))
        core = (m & (sel("mh_core") > 0)) if "mh_core" in sub else m
        if "time" in m.dims:
            m, core = m.any("time"), core.any("time")
        m, core = m.values, core.values
        if m.any():
            _cell_hatch(ax, x, y, m & ~core, MH_EDGE, "//", zorder=4)     # added cells
            _cell_hatch(ax, x, y, core, MH_EDGE, "xxx", zorder=4)         # core cells
            _cell_outline(ax, x, y, m, MH_EDGE, lw=2.0, zorder=5)
            drew_mh = True
    return present, drew_mh


def _legend(ax, hazards, styles, mh=False):
    """Legend outside the map, so it never hides a footprint."""
    handles = [Patch(facecolor=styles[h][0], alpha=0.6, hatch=styles[h][1],
                     edgecolor=styles[h][0], label=h) for h in hazards]
    if mh:
        handles.append(Patch(facecolor="none", edgecolor=MH_EDGE, hatch="xxx", linewidth=2,
                             label="MH event core\n(hit by all the set's hazards)"))
        handles.append(Patch(facecolor="none", edgecolor=MH_EDGE, hatch="//", linewidth=2,
                             label="MH event, added\n(2+ hazards, touching the core)"))
    ax.legend(handles=handles, loc="upper left", bbox_to_anchor=(1.01, 1.0),
              frameon=False, fontsize=7.5)


def _gantt(ax, members, links, styles, max_rows=40, window=None, mh_rows=None):
    m = members.copy()
    note = ""
    if len(m) > max_rows:
        note = f" (largest {max_rows} of {len(m)} events)"
        m = m.nlargest(max_rows, "cell_hours").sort_values(["start", "uid"])
    m = m.reset_index(drop=True)
    row = {u: i for i, u in enumerate(m["uid"])}
    if window is None:
        window = (m["start"].min(), m["end"].max() + pd.Timedelta(hours=1))
    t0, t1 = window
    if mh_rows is not None:
        for r in mh_rows.itertuples():
            ax.axvspan(max(r.start, t0), min(r.end + pd.Timedelta(hours=1), t1),
                       color=MH_SHADE, alpha=0.6, lw=0, zorder=0)
    for i, r in m.iterrows():
        color, hatch = styles[r.hazard]
        s0, s1 = max(r.start, t0), min(r.end + pd.Timedelta(hours=1), t1)
        ax.barh(i, s1 - s0, left=s0, height=0.6, color=color, hatch=hatch,
                edgecolor="white", linewidth=0.8, alpha=0.45 if r.get("attached_long", False) else 1)
        lbl = f"  {r.hazard}  ({int(r.n_cells)} cells)"
        ax.text(s1, i, lbl, va="center", fontsize=7, color=INK2)
    lk = links[links["uid_a"].isin(row) & links["uid_b"].isin(row)]
    for r in lk.itertuples():
        a, b = m.loc[row[r.uid_a]], m.loc[row[r.uid_b]]
        if r.relation == "sequential":
            ax.annotate("", xy=(b.start, row[r.uid_b]), xytext=(a.end + pd.Timedelta(hours=1), row[r.uid_a]),
                        arrowprops=dict(arrowstyle="-|>", color=MUTED, lw=0.9,
                                        connectionstyle="arc3,rad=0.2", shrinkA=2, shrinkB=2))
        else:
            t = max(a.start, b.start)
            ax.plot([t, t], [row[r.uid_a], row[r.uid_b]], color=INK2, lw=1.0, ls=":")
    ax.set_yticks([])
    ax.set_ylim(len(m) - 0.4, -0.6)
    pad = (t1 - t0) * 0.22
    ax.set_xlim(t0 - (t1 - t0) * 0.03, t1 + pad)
    ax.spines["left"].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(length=0, labelsize=7)
    ax.grid(axis="x", color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    ax.set_title("Timeline: gray band = MH event period, dotted = concurrent link, "
                 "arrow = sequential link" + note)
    for lbl in ax.get_xticklabels():
        lbl.set_rotation(30); lbl.set_ha("right")


def _set_mh(mh, set_id):
    if mh is None or "set_id" not in mh:
        return None
    return mh[mh["set_id"] == set_id].sort_values("start")


def plot_set_card(events_dir, set_row, ev, mem, links, styles, out, bnd, mh=None):
    members, ds = _set_data(events_dir, set_row, ev, mem)
    if ds is None:
        print(f"  set {set_row.set_id}: no label files, skipped")
        return
    mh_rows = _set_mh(mh, set_row.set_id)
    mh_ids = mh_rows["mh_id"].tolist() if mh_rows is not None else []
    sub = _zoom(ds, members)
    ext = _extent(sub["x"].values, sub["y"].values)
    aspect = (ext[3] - ext[2]) / (ext[1] - ext[0])
    map_h = min(max(11 * aspect, 3.5), 8.0)
    gantt_h = 0.26 * min(len(members), 40) + 1.4
    fig, (axm, axt) = plt.subplots(2, 1, figsize=(12, map_h + gantt_h + 1.6),
                                   gridspec_kw={"height_ratios": [map_h, gantt_h]})
    present, drew_mh = _draw_footprints(axm, sub, members, styles, mh_ids=mh_ids)
    _map_axes(axm, ext, bnd)
    _legend(axm, present, styles, mh=drew_mh)
    axm.set_title("Footprint over the whole set (any hour); background hazards lighter, "
                  "map zoomed to the set's own events")
    _gantt(axt, members, links, styles,
           window=(set_row.start, set_row.end + pd.Timedelta(hours=1)), mh_rows=mh_rows)
    seq = set_row.hazard_sequence.split("|")
    seq_txt = " → ".join(seq) if len(seq) <= 6 else " → ".join(seq[:6]) + f" → … ({len(seq)} steps)"
    if mh_rows is not None and len(mh_rows):
        mh_txt = (f"{len(mh_rows)} MH event(s): " + "; ".join(
            f"{r.hazard_types.replace('|', ' + ')} ({int(r.n_cells)} cells"
            + (f", {int(r.n_core_cells)} core" if hasattr(r, "n_core_cells") else "")
            + f", {int(r.duration_hours)} h)" for r in mh_rows.head(3).itertuples())
            + (" …" if len(mh_rows) > 3 else ""))
    else:
        mh_txt = ("no MH event (no cell hit by all of the set's hazards)"
                  if mh is not None else "")
    fig.suptitle(f"Set {set_row.set_id}: {int(set_row.n_hazard_types)} hazard type(s) ("
                 f"{set_row.hazard_types.replace('|', ', ')})"
                 + (f" + attached {set_row.attached_hazards}"
                    if isinstance(getattr(set_row, "attached_hazards", None), str)
                    and set_row.attached_hazards else "") + "\n"
                 f"Order: {seq_txt}\n"
                 f"{set_row.start:%Y-%m-%d %H:%M} to {set_row.end:%Y-%m-%d %H:%M} UTC · "
                 f"{int(set_row.duration_hours)} h · {int(set_row.n_events)} events · "
                 f"{int(set_row.area_km2):,} km²" + (" · cut off by the run window"
                                                    if set_row.truncated else "")
                 + (f"\n{textwrap.shorten(mh_txt, 150)}" if mh_txt else ""),
                 x=0.01, ha="left", fontsize=11, color=INK)
    fig.tight_layout()
    save(fig, out)


def animate_set(events_dir, set_row, ev, mem, styles, out, bnd, fps=4, mh=None):
    from matplotlib.animation import FuncAnimation, PillowWriter
    members, ds = _set_data(events_dir, set_row, ev, mem)
    if ds is None:
        return
    mh_rows = _set_mh(mh, set_row.set_id)
    mh_ids = mh_rows["mh_id"].tolist() if mh_rows is not None else []
    sub = _zoom(ds, members)
    sub = sub.sel(time=slice(set_row.start, set_row.end))
    ext = _extent(sub["x"].values, sub["y"].values)
    aspect = (ext[3] - ext[2]) / (ext[1] - ext[0])
    fig, ax = plt.subplots(figsize=(8.5, max(3.5, 6.0 * aspect)))
    hz = list(dict.fromkeys(members["hazard"]))

    def frame(k):
        ax.clear()
        present, drew_mh = _draw_footprints(ax, sub, members, styles, time_sel=k, mh_ids=mh_ids)
        _map_axes(ax, ext, bnd)
        _legend(ax, hz, styles, mh=bool(mh_ids))
        t = pd.Timestamp(sub["time"].values[k])
        ax.set_title(f"Set {set_row.set_id}  ·  {t:%Y-%m-%d %H:%M} UTC  ·  "
                     f"active: {', '.join(present) if present else 'none'}"
                     + ("  ·  MH event" if drew_mh else ""), fontsize=9)

    anim = FuncAnimation(fig, frame, frames=sub.sizes["time"])
    anim.save(out, writer=PillowWriter(fps=fps), dpi=90)
    plt.close(fig)
    print(f"Saved {out}")


# -------------------------------------------------------------------------
# DRIVER
# -------------------------------------------------------------------------
def run(events_dir, out_dir=None, top_sets=6, animate=2, boundaries_src="census"):
    out_dir = out_dir or os.path.join(events_dir, "plots")
    os.makedirs(out_dir, exist_ok=True)
    ev, links, sets, hazards, mem, mh = load(events_dir)
    styles = hazard_styles(hazards)
    bnd = boundaries(boundaries_src, cache_dir=out_dir)

    plot_events_per_hazard(ev, hazards, os.path.join(out_dir, "events_per_hazard.png"))
    plot_events_per_day(ev, hazards, os.path.join(out_dir, "events_per_day.png"))
    plot_combinations(sets, os.path.join(out_dir, "combinations.png"), mh)
    plot_links(links, hazards, os.path.join(out_dir, "links.png"))
    plot_sizes(ev, hazards, os.path.join(out_dir, "sizes.png"))
    plot_multihazard_map(events_dir, sets, os.path.join(out_dir, "multihazard_map.png"), bnd)

    # sets to draw: those with the largest MH events (most hazard types, then most
    # cell-hours); without mh_events.csv, the largest multi-hazard sets
    if mh is not None and len(mh):
        best = (mh.groupby("set_id")
                  .agg(mh_types=("n_hazard_types", "max"), mh_cell_hours=("cell_hours", "sum"))
                  .sort_values(["mh_types", "mh_cell_hours"], ascending=False))
        top = sets.set_index("set_id").loc[best.index[:top_sets]].reset_index()
    else:
        top = (sets[sets["is_multihazard"]]
               .sort_values(["n_hazard_types", "cell_hours"], ascending=False).head(top_sets))
    for k, r in enumerate(top.itertuples()):
        plot_set_card(events_dir, r, ev, mem, links, styles,
                      os.path.join(out_dir, f"set_{r.set_id}.png"), bnd, mh=mh)
        if k < animate:
            animate_set(events_dir, r, ev, mem, styles,
                        os.path.join(out_dir, f"set_{r.set_id}.gif"), bnd, mh=mh)

if __name__ == "__main__":
    PATH = "/Volumes/MLIA_active_data/gridresilience/data/terrestrial/V3"
    p = argparse.ArgumentParser(description="Plots of the events.py database")
    p.add_argument("--events_dir", default=f"{PATH}/events")
    p.add_argument("--out_dir", help="default: <events_dir>/plots")
    p.add_argument("--top_sets", type=int, default=6,
                   help="set cards for this many sets: those with the largest MH events "
                        "(most hazard types, then most cell-hours)")
    p.add_argument("--animate", type=int, default=2, help="GIF animations for the first N of them")
    p.add_argument("--boundaries", default="census",
                   help="'census', a local shapefile/GeoJSON, or '' for none")
    a = p.parse_args()
    run(a.events_dir, a.out_dir, a.top_sets, a.animate, a.boundaries)
