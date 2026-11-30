#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Plots of the multi-hazard event database written by events.py.

Reads events.csv, links.csv, sets.csv and labels/event_labels_YYYYMMDD.nc from
an events.py output folder and saves (in out_dir):

  Summaries
    events_per_hazard.png     number of events per hazard, alone vs in a multi-hazard set
    events_per_day.png        events starting per day, one small panel per hazard
    combinations.png          most common hazard combinations in multi-hazard sets
    links.png                 which hazard occurs with / follows which (counts + median gap)
    sizes.png                 duration and area of events, per hazard
  Maps
    multihazard_map.png       per grid cell: hours inside a multi-hazard event and
                              number of distinct multi-hazard sets
  One card per set (largest multi-hazard sets)
    set_<id>.png              footprint map of each hazard + timeline of its events and links
    set_<id>.gif              hour-by-hour animation of the set (first --animate sets)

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

plt.rcParams.update({
    "font.size": 9, "axes.titlesize": 10, "axes.titlelocation": "left",
    "axes.edgecolor": GRID, "axes.labelcolor": INK2, "xtick.color": INK2,
    "ytick.color": INK2, "axes.spines.top": False, "axes.spines.right": False,
    "axes.grid": False, "figure.facecolor": "white", "savefig.facecolor": "white",
})


# Fixed slot per hazard, so a hazard has the same color in every run and plot,
# whatever subset of hazards is present (order of hazards.yml). New hazards
# not listed here take the next free slots.
HAZARD_ORDER = ["hail", "wind_gust", "wind_storm", "rotation", "lightning", "flash_flood",
                "heavy_rain_72h", "heat", "fire_weather", "freeze", "snow", "low_visibility",
                "convective_storm", "deep_convection"]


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
    return ev, links, sets, hazards, members           # members: set -> events (incl. attached long ones)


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
    ax.set_xlim(0, tab.sum(1).max() * 1.35 if len(tab) else 1)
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


def plot_combinations(sets, out, top=15):
    mh = sets[sets["is_multihazard"]]
    if mh.empty:
        print("  no multi-hazard sets: combinations.png skipped")
        return
    c = mh["hazard_types"].str.replace("|", " + ", regex=False).value_counts().head(top).iloc[::-1]
    fig, ax = plt.subplots(figsize=(8, 0.32 * len(c) + 1.2))
    ax.barh(np.arange(len(c)), c.values, color=BAR, height=0.7)
    ax.set_yticks(np.arange(len(c)), [textwrap.shorten(s, 70) for s in c.index])
    for i, v in enumerate(c.values):
        ax.text(v, i, f"  {v}", va="center", fontsize=8, color=MUTED)
    ax.set_xlabel("multi-hazard sets")
    ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    ax.set_title(f"Most common hazard combinations (top {len(c)} of "
                 f"{mh['hazard_types'].nunique()}; {len(mh)} multi-hazard sets)")
    style_axes(ax)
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
    sm = pd.crosstab(seq["hazard_a"], seq["hazard_b"]).reindex(index=hz, columns=hz, fill_value=0)
    gap = (seq.groupby(["hazard_a", "hazard_b"])["gap_hours"].median()
              .unstack().reindex(index=hz, columns=hz))
    fmt = lambda v: f"{v:.0f} h" if pd.notna(v) else ""
    gap_txt = gap.map(fmt) if hasattr(gap, "map") and hasattr(pd.DataFrame, "map") else gap.applymap(fmt)   # pandas < 2.1
    size = 0.45 * len(hz) + 2.5
    fig, axes = plt.subplots(1, 2, figsize=(2 * size, size))
    _heatmap(axes[0], cm, "Concurrent links (overlap in time)")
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
        ax.boxplot([v if len(v) else [np.nan] for v in vals], vert=False, widths=0.55,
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
    files = sorted(glob.glob(os.path.join(events_dir, "labels", "event_labels_*.nc")))
    if not files:
        print("  no label files: multihazard_map.png skipped")
        return
    mh_ids = set(sets.loc[sets["is_multihazard"], "set_id"])
    hours, set_seen, x, y = None, None, None, None
    for fp in files:
        with xr.open_dataset(fp) as ds:
            nt = ds["mh_n_types"].values
            ms = ds["mh_set"].values
            if hours is None:
                x, y = ds["x"].values, ds["y"].values
                hours = np.zeros(nt.shape[1:], np.int32)
                set_seen = [[set() for _ in range(nt.shape[2])] for _ in range(nt.shape[1])]
        hours += (nt >= 2).sum(0)
        tt, jj, ii = np.nonzero(nt >= 2)
        for j, i, s in zip(jj, ii, ms[tt, jj, ii]):
            if s in mh_ids:
                set_seen[j][i].add(int(s))
    nsets = np.array([[len(c) for c in row] for row in set_seen], float)
    ext = _extent(x, y)
    aspect = (ext[3] - ext[2]) / (ext[1] - ext[0])
    fig, axes = plt.subplots(1, 2, figsize=(13, 6.5 * aspect + 1.2))
    for ax, val, title in ((axes[0], hours.astype(float), "Hours inside a multi-hazard event"),
                           (axes[1], nsets, "Distinct multi-hazard sets")):
        v = np.where(val > 0, val, np.nan)
        im = ax.pcolormesh(x, y, v, cmap=SEQ, shading="nearest",
                           vmin=0, vmax=np.nanmax(v) if np.isfinite(np.nanmax(v)) else 1)
        _map_axes(ax, ext, bnd)
        ax.set_title(title)
        cax = make_axes_locatable(ax).append_axes("right", size="3%", pad=0.06)
        cb = fig.colorbar(im, cax=cax)
        cb.ax.yaxis.set_major_locator(MaxNLocator(integer=True))
        cb.outline.set_visible(False)
        cb.ax.tick_params(length=0, labelsize=7)
    d0 = pd.Timestamp(os.path.basename(files[0])[13:21])
    d1 = pd.Timestamp(os.path.basename(files[-1])[13:21])
    fig.suptitle(f"Where multi-hazard events occur, {d0:%Y-%m-%d} to {d1:%Y-%m-%d} (white = none)",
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
    y0 = max(int(members["y0"].min()) - margin, 0)
    y1 = min(int(members["y1"].max()) + margin, ds.sizes["y"] - 1)
    x0 = max(int(members["x0"].min()) - margin, 0)
    x1 = min(int(members["x1"].max()) + margin, ds.sizes["x"] - 1)
    # keep at least ~12 cells across so small sets still show context
    while (x1 - x0) < 12 and (x0 > 0 or x1 < ds.sizes["x"] - 1):
        x0, x1 = max(x0 - 1, 0), min(x1 + 1, ds.sizes["x"] - 1)
    while (y1 - y0) < 8 and (y0 > 0 or y1 < ds.sizes["y"] - 1):
        y0, y1 = max(y0 - 1, 0), min(y1 + 1, ds.sizes["y"] - 1)
    return ds.isel(y=slice(y0, y1 + 1), x=slice(x0, x1 + 1))


def _draw_footprints(ax, sub, members, styles, time_sel=None):
    """Fill each hazard's footprint; overlap shows as stacked translucent fills."""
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
        if not bool(m.any()):
            continue
        color, hatch = styles[h]
        ax.pcolormesh(x, y, np.where(m.values, 1.0, np.nan),
                      cmap=ListedColormap([color]), shading="nearest", alpha=0.55)
        ax.contour(x, y, m.values.astype(float), levels=[0.5], colors=[color], linewidths=1.2)
        if hatch:
            ax.contourf(x, y, m.values.astype(float), levels=[0.5, 1.5], colors="none",
                        hatches=[hatch])
        present.append(h)
    return present


def _legend(ax, hazards, styles):
    """Legend outside the map, so it never hides a footprint."""
    handles = [Patch(facecolor=styles[h][0], alpha=0.75, hatch=styles[h][1],
                     edgecolor=styles[h][0], label=h) for h in hazards]
    ax.legend(handles=handles, loc="upper left", bbox_to_anchor=(1.01, 1.0),
              frameon=False, fontsize=7.5)


def _gantt(ax, members, links, styles, max_rows=40, window=None):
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
    for i, r in m.iterrows():
        color, hatch = styles[r.hazard]
        s0, s1 = max(r.start, t0), min(r.end + pd.Timedelta(hours=1), t1)
        ax.barh(i, s1 - s0, left=s0, height=0.6, color=color, hatch=hatch,
                edgecolor="white", linewidth=0.8, alpha=0.45 if r.get("attached_long", False) else 1)
        lbl = f"  {r.hazard}  ({int(r.n_cells)} cells)"
        if r.get("attached_long", False):
            lbl += f"  background, {int(r.duration_hours)} h, shown in this window"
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
            ax.plot([t, t], [row[r.uid_a], row[r.uid_b]], color=MUTED, lw=0.9, ls=":")
    ax.set_yticks([])
    ax.set_ylim(len(m) - 0.4, -0.6)
    pad = (t1 - t0) * 0.22
    ax.set_xlim(t0 - (t1 - t0) * 0.03, t1 + pad)
    ax.spines["left"].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(length=0, labelsize=7)
    ax.grid(axis="x", color=GRID, linewidth=0.6)
    ax.set_axisbelow(True)
    ax.set_title("Timeline: arrows = sequential links, dotted = concurrent" + note)
    for lbl in ax.get_xticklabels():
        lbl.set_rotation(30); lbl.set_ha("right")


def plot_set_card(events_dir, set_row, ev, mem, links, styles, out, bnd):
    members, ds = _set_data(events_dir, set_row, ev, mem)
    if ds is None:
        print(f"  set {set_row.set_id}: no label files, skipped")
        return
    sub = _zoom(ds, members)
    ext = _extent(sub["x"].values, sub["y"].values)
    aspect = (ext[3] - ext[2]) / (ext[1] - ext[0])
    map_h = min(max(11 * aspect, 3.5), 8.0)
    gantt_h = 0.26 * min(len(members), 40) + 1.4
    fig, (axm, axt) = plt.subplots(2, 1, figsize=(12, map_h + gantt_h + 1.2),
                                   gridspec_kw={"height_ratios": [map_h, gantt_h]})
    present = _draw_footprints(axm, sub, members, styles)
    _map_axes(axm, ext, bnd)
    _legend(axm, present, styles)
    axm.set_title("Footprint over the whole set (any hour)")
    _gantt(axt, members, links, styles,
           window=(set_row.start, set_row.end + pd.Timedelta(hours=1)))
    seq = set_row.hazard_sequence.split("|")
    seq_txt = " → ".join(seq) if len(seq) <= 6 else " → ".join(seq[:6]) + f" → … ({len(seq)} steps)"
    fig.suptitle(f"Set {set_row.set_id}: {int(set_row.n_hazard_types)} hazards ("
                 f"{set_row.hazard_types.replace('|', ', ')})\n"
                 f"Order: {seq_txt}\n"
                 f"{set_row.start:%Y-%m-%d %H:%M} to {set_row.end:%Y-%m-%d %H:%M} UTC · "
                 f"{int(set_row.duration_hours)} h · {int(set_row.n_events)} events · "
                 f"{int(set_row.area_km2):,} km²" + (" · cut off by the run window"
                                                    if set_row.truncated else ""),
                 x=0.01, ha="left", fontsize=11, color=INK)
    fig.tight_layout()
    save(fig, out)


def animate_set(events_dir, set_row, ev, mem, styles, out, bnd, fps=4):
    from matplotlib.animation import FuncAnimation, PillowWriter
    members, ds = _set_data(events_dir, set_row, ev, mem)
    if ds is None:
        return
    sub = _zoom(ds, members)
    sub = sub.sel(time=slice(set_row.start, set_row.end))
    ext = _extent(sub["x"].values, sub["y"].values)
    aspect = (ext[3] - ext[2]) / (ext[1] - ext[0])
    fig, ax = plt.subplots(figsize=(8.5, max(3.5, 6.0 * aspect)))
    hz = list(dict.fromkeys(members["hazard"]))

    def frame(k):
        ax.clear()
        present = _draw_footprints(ax, sub, members, styles, time_sel=k)
        _map_axes(ax, ext, bnd)
        _legend(ax, hz, styles)
        t = pd.Timestamp(sub["time"].values[k])
        ax.set_title(f"Set {set_row.set_id}  ·  {t:%Y-%m-%d %H:%M} UTC  ·  "
                     f"active: {', '.join(present) if present else 'none'}", fontsize=9)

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
    ev, links, sets, hazards, mem = load(events_dir)
    styles = hazard_styles(hazards)
    bnd = boundaries(boundaries_src, cache_dir=out_dir)

    plot_events_per_hazard(ev, hazards, os.path.join(out_dir, "events_per_hazard.png"))
    plot_events_per_day(ev, hazards, os.path.join(out_dir, "events_per_day.png"))
    plot_combinations(sets, os.path.join(out_dir, "combinations.png"))
    plot_links(links, hazards, os.path.join(out_dir, "links.png"))
    plot_sizes(ev, hazards, os.path.join(out_dir, "sizes.png"))
    plot_multihazard_map(events_dir, sets, os.path.join(out_dir, "multihazard_map.png"), bnd)

    top = (sets[sets["is_multihazard"]]
           .sort_values(["n_hazard_types", "cell_hours"], ascending=False).head(top_sets))
    for k, r in enumerate(top.itertuples()):
        plot_set_card(events_dir, r, ev, mem, links, styles,
                      os.path.join(out_dir, f"set_{r.set_id}.png"), bnd)
        if k < animate:
            animate_set(events_dir, r, ev, mem, styles,
                        os.path.join(out_dir, f"set_{r.set_id}.gif"), bnd)


if __name__ == "__main__":
    PATH = "/Volumes/MLIA_active_data/gridresilience/data/terrestrial/V2"
    p = argparse.ArgumentParser(description="Plots of the events.py database")
    p.add_argument("--events_dir", default=f"{PATH}/events")
    p.add_argument("--out_dir", help="default: <events_dir>/plots")
    p.add_argument("--top_sets", type=int, default=6,
                   help="set cards for this many multi-hazard sets (most hazard types, then largest)")
    p.add_argument("--animate", type=int, default=2, help="GIF animations for the first N of them")
    p.add_argument("--boundaries", default="census",
                   help="'census', a local shapefile/GeoJSON, or '' for none")
    a = p.parse_args()
    run(a.events_dir, a.out_dir, a.top_sets, a.animate, a.boundaries)
