"""Validation step 1: join hazard episodes to impact episodes, with a time-shifted chance baseline.

For one hazard definition (or a sweep of them) this answers, descriptively:
- hazard side: what fraction of hazard episodes are followed by an impact (e.g. an Eagle-I outage episode)
  that starts nearby (within `radius_km`) and soon (from `lead_h` before the hazard starts to `lag_h` after it ends)?
- impact side: what fraction of impact episodes start near and soon after a hazard episode?
- chance: the same rates when the impact record is shifted by whole days (circularly within the analysis
  window), which keeps the impacts' own spatial pattern, clustering and daily cycle but breaks their timing
  relative to the hazard. Lift = observed / mean shifted rate.

Only hazard episodes with impact data nearby count ("evaluable"): a cell is covered when the impact data has
values in at least `min_coverage` of its hours (Eagle-I is NaN outside reported counties).

Scope (see notebooks/decisions.md and multihazard_database_plan.md): impact data is one evaluation source, not
a sufficient validation target. These rates are descriptive; they are not causal estimates and should not
alone select a threshold. Space weather has its own matched-control experiment; this join does not replace it.
Every output row carries both definitions' id, version and hash, and the join parameters.
"""

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

from .episodes import build_episodes, sweep as sweep_episodes


@dataclass(frozen=True)
class JoinSpec:
    radius_km: float = 50.0    # impact cell centre within this distance of the hazard cell centre
    lead_h: float = 1.0        # impact may start this long before the hazard episode starts (timing slack)
    lag_h: float = 6.0         # ... or up to this long after the hazard episode ends
    min_coverage: float = 0.5  # fraction of hours a cell needs impact data to count as covered


def coverage_mask(impact_values, min_coverage=0.5):
    """(N,) bool: cells whose impact data is non-missing in at least min_coverage of the time steps."""
    a = np.asarray(impact_values, dtype="float64")
    a = a.reshape(a.shape[0], -1)
    return np.isfinite(a).mean(axis=0) >= min_coverage


def neighbour_offsets(grid, radius_km):
    """(dy, dx) cell offsets whose centres lie within radius_km (a disk on the grid, as in the dashboard)."""
    r = radius_km * 1000 / grid.dx
    R = int(np.floor(r + 1e-9))
    return [(dy, dx) for dy in range(-R, R + 1) for dx in range(-R, R + 1) if dx * dx + dy * dy <= r * r + 1e-9]


def _candidate_pairs(hazard_eps, impact_eps, grid, radius_km):
    """All (hazard row, impact row) pairs whose cells are within radius_km, ignoring time."""
    by_cell = impact_eps.groupby("cell_id").indices
    offs = neighbour_offsets(grid, radius_km)
    h_idx, i_idx = [], []
    hc = hazard_eps["cell_id"].to_numpy()
    for k, c in enumerate(hc):
        iy, ix = divmod(int(c), grid.nx)
        for dy, dx in offs:
            y, x = iy + dy, ix + dx
            if 0 <= y < grid.ny and 0 <= x < grid.nx:
                rows = by_cell.get(y * grid.nx + x)
                if rows is not None:
                    h_idx.extend([k] * len(rows))
                    i_idx.extend(rows)
    return np.asarray(h_idx, dtype=int), np.asarray(i_idx, dtype=int)


def _hours(ts, t0):
    return (pd.DatetimeIndex(ts) - t0) / pd.Timedelta(hours=1)


class Join:
    """Hazard episodes x impact episodes for one analysis window; reusable across shifted baselines."""

    def __init__(self, hazard_eps, impact_eps, grid, times, spec, coverage):
        self.spec, self.times = spec, pd.DatetimeIndex(times)
        self.t0 = self.times[0]
        self.span_h = len(self.times) * (self.times[1] - self.times[0]) / pd.Timedelta(hours=1)
        offs = neighbour_offsets(grid, spec.radius_km)
        cov = np.asarray(coverage, bool).reshape(grid.ny, grid.nx)
        ok = np.zeros_like(cov)
        for dy, dx in offs:  # a hazard cell is evaluable if any cell within the radius has impact data
            src = cov[max(0, dy):grid.ny + min(0, dy), max(0, dx):grid.nx + min(0, dx)]
            ok[max(0, -dy):grid.ny + min(0, -dy), max(0, -dx):grid.nx + min(0, -dx)] |= src
        self.hazard = hazard_eps.reset_index(drop=True).copy()
        self.impact = impact_eps.reset_index(drop=True).copy()
        self.hazard["evaluable"] = ok.ravel()[self.hazard["cell_id"].to_numpy()] if len(self.hazard) else []
        self.h_start = _hours(self.hazard["start"], self.t0).to_numpy()
        self.h_end = _hours(self.hazard["end"], self.t0).to_numpy()
        self.i_start = _hours(self.impact["start"], self.t0).to_numpy()
        self.ph, self.pi = _candidate_pairs(self.hazard, self.impact, grid, spec.radius_km)
        self.pair_ok = self.hazard["evaluable"].to_numpy()[self.ph] if len(self.ph) else np.zeros(0, bool)

    def _matches(self, shift_h=0.0):
        s = self.i_start[self.pi]
        if shift_h:
            s = (s + shift_h) % self.span_h
        lo = self.h_start[self.ph] - self.spec.lead_h
        hi = self.h_end[self.ph] + self.spec.lag_h
        return (s >= lo) & (s < hi) & self.pair_ok, s

    def rates(self, shift_h=0.0):
        m, _ = self._matches(shift_h)
        ev = self.hazard["evaluable"].to_numpy()
        h_hit = np.zeros(len(self.hazard), bool)
        h_hit[self.ph[m]] = True
        i_hit = np.zeros(len(self.impact), bool)
        i_hit[self.pi[m]] = True
        n_ev = int(ev.sum())
        return {
            "n_hazard_episodes": len(self.hazard), "n_evaluable": n_ev,
            "hazard_hit_rate": float(h_hit[ev].mean()) if n_ev else np.nan,
            "n_impact_episodes": len(self.impact),
            "impact_attribution_rate": float(i_hit.mean()) if len(self.impact) else np.nan,
        }

    def tables(self):
        """Per-episode tables for the unshifted join (what matched what, and how soon)."""
        m, s = self._matches()
        h, i = self.hazard.copy(), self.impact.copy()
        ph, pi = self.ph[m], self.pi[m]
        lag = s[m] - self.h_start[ph]
        pairs = pd.DataFrame({"h": ph, "i": pi, "lag_h": lag,
                              "impact_peak": i["peak_value"].to_numpy()[pi], "impact_exposure": i["exposure"].to_numpy()[pi]})
        g = pairs.groupby("h")
        h["n_impacts"] = g.size().reindex(range(len(h)), fill_value=0).to_numpy()
        h["first_impact_lag_h"] = g["lag_h"].min().reindex(range(len(h))).to_numpy()
        h["max_impact_peak"] = g["impact_peak"].max().reindex(range(len(h))).to_numpy()
        h["impact_exposure_sum"] = g["impact_exposure"].sum().reindex(range(len(h)), fill_value=0).to_numpy()
        h["matched"] = h["n_impacts"] > 0
        gi = pairs.groupby("i")
        i["n_hazards"] = gi.size().reindex(range(len(i)), fill_value=0).to_numpy()
        i["matched"] = i["n_hazards"] > 0
        return h, i


def shift_days(times, n_shifts=50, min_shift_days=2, seed=0):
    """Whole-day shifts for the baseline, at least min_shift_days from zero either way (no repeats)."""
    span_days = int(len(times) * (times[1] - times[0]) / pd.Timedelta(days=1))
    options = np.arange(min_shift_days, span_days - min_shift_days + 1)
    if not options.size:
        return np.array([], int)
    rng = np.random.default_rng(seed)
    return np.sort(rng.choice(options, size=min(n_shifts, options.size), replace=False))


def _prefixed(definition, prefix):
    p = definition.provenance_columns()
    return {f"{prefix}{k}": v for k, v in p.items()}


def evaluate(join, hazard_def, impact_def, n_shifts=50, min_shift_days=2, seed=0):
    """One summary row: observed rates, the shifted baseline (mean, 5-95 %), lift and an empirical p-value."""
    obs = join.rates()
    days = shift_days(join.times, n_shifts, min_shift_days, seed)
    base = pd.DataFrame([join.rates(d * 24.0) for d in days])
    row = {**_prefixed(hazard_def, "hazard_"), **_prefixed(impact_def, "impact_"),
           **{f"join_{k}": v for k, v in asdict(join.spec).items()},
           "window_start": join.times[0], "window_end": join.times[-1] + (join.times[1] - join.times[0]),
           "n_baseline_shifts": len(days), **obs}
    for key in ("hazard_hit_rate", "impact_attribution_rate"):
        b = base[key].dropna() if len(base) else pd.Series(dtype=float)
        row[f"{key}_baseline_mean"] = float(b.mean()) if len(b) else np.nan
        row[f"{key}_baseline_p05"] = float(b.quantile(0.05)) if len(b) else np.nan
        row[f"{key}_baseline_p95"] = float(b.quantile(0.95)) if len(b) else np.nan
        bm = row[f"{key}_baseline_mean"]
        row[f"{key}_lift"] = (obs[key] / bm if bm > 0 else (np.inf if obs[key] > 0 else np.nan)) if np.isfinite(bm) else np.nan
        row[f"{key}_p_value"] = float((1 + (b >= obs[key]).sum()) / (1 + len(b))) if len(b) else np.nan
    return row


def validate(hazard_values, times, hazard_def, impact_eps, impact_def, grid, coverage, spec=JoinSpec(),
             region_mask=None, n_shifts=50, seed=0):
    """Hazard definition -> (summary row, hazard episode table, impact episode table)."""
    hazard_eps = build_episodes(hazard_values, times, hazard_def, region_mask, grid)
    j = Join(hazard_eps, impact_eps, grid, times, spec, coverage)
    h, i = j.tables()
    return evaluate(j, hazard_def, impact_def, n_shifts, seed=seed), h, i


def validate_sweep(hazard_values, times, hazard_def, impact_eps, impact_def, grid, coverage, spec=JoinSpec(),
                   region_mask=None, thresholds=None, merge_gaps=None, min_durations=None, time_windows=None,
                   n_shifts=50, seed=0):
    """validate() for every combination of sweep parameters; one summary row per combination."""
    eps, _ = sweep_episodes(hazard_values, times, hazard_def, thresholds, merge_gaps, min_durations, time_windows,
                            region_mask, grid)
    keys = ["threshold_value", "time_window_h", "merge_gap_h", "min_duration_h"]
    rows = []
    for thr in thresholds or [None]:
        for gap in merge_gaps or [None]:
            for dur in min_durations or [None]:
                for win in time_windows or [None]:
                    d = hazard_def.with_overrides(threshold=thr, merge_gap=gap, min_duration=dur, time_window=win)
                    p = d.provenance_columns()
                    sel = np.ones(len(eps), bool)
                    for k in keys:
                        sel &= eps[k].to_numpy() == p[k]
                    j = Join(eps[sel], impact_eps, grid, times, spec, coverage)
                    rows.append(evaluate(j, d, impact_def, n_shifts, seed=seed))
    return pd.DataFrame(rows)


def plot_sweep(summary, x="hazard_threshold_value", by="hazard_merge_gap_h", rate="hazard_hit_rate", ax=None, title=None):
    """Observed rate vs the sweep parameter, one line per `by` value, with the shifted-baseline 5-95 % band."""
    import matplotlib.pyplot as plt

    if ax is None:
        _, ax = plt.subplots(figsize=(6.4, 4))
    colours = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
    for k, (val, g) in enumerate(summary.sort_values(x).groupby(by, sort=True)):
        c = colours[k % len(colours)]
        ax.fill_between(g[x], g[f"{rate}_baseline_p05"], g[f"{rate}_baseline_p95"], color=c, alpha=0.15, linewidth=0)
        ax.plot(g[x], g[f"{rate}_baseline_mean"], color=c, linewidth=1, linestyle=":")
        ax.plot(g[x], g[rate], color=c, linewidth=2, marker="o", markersize=5, label=f"{by.replace('hazard_', '')} = {val:g}")
    ax.set_xlabel(x.replace("hazard_", "").replace("_", " "))
    ax.set_ylabel(rate.replace("_", " "))
    ax.set_ylim(0, None)
    ax.grid(True, color="#e1e0d9", linewidth=0.6)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.legend(frameon=False, fontsize=9, title="solid: observed · dotted + band: shifted baseline", title_fontsize=8)
    if title:
        ax.set_title(title, fontsize=11)
    return ax
