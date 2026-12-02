"""Pack an event's hourly hazard grids into the files the explorer app reads.

    python build_data.py [june_2024 marapr_2023 ...]      # default: every event in events.py

Data locations come from ../data_catalog.yaml and thresholds from ../hazard_definitions (via src/mh_hazards),
so this script holds no paths or thresholds of its own. Writes app/data/<event>/:
    manifest.json      grid, time axis, variables (units, definition, stats, warnings), missing inputs
    <key>.f32.gz       gzipped float32 (time, y, x), y south→north, NaN = no data
    <key>.region.u8    only for definitions limited to some states: 1 inside the region
    cells_lonlat.f32   lon/lat of cell corners, (ny+1, nx+1, 2), for exports
    in_conus.u8        1 where the cell centre is within 25 km of CONUS
and app/data/states.json (state outlines in EPSG:5070 km), app/data/events.json, app/data/definitions.json.
"""

import gzip
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "src"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from events import EVENTS, GRID  # noqa: E402
from mh_hazards.catalog import load_catalog  # noqa: E402
from mh_hazards.loaders import load, region_mask, states_frame  # noqa: E402
from mh_hazards.registry import load_registry  # noqa: E402

OUT_ROOT = HERE / "app" / "data"
CATALOG = load_catalog()
REGISTRY = load_registry()
G = CATALOG.grid(GRID)


def event_hours(ev):
    return pd.date_range(pd.Timestamp(ev["start"]).floor("h"), pd.Timestamp(ev["end"]).floor("h"), freq="h")


def build_states():
    """CONUS state outlines as polylines in EPSG:5070 kilometres, plus the CONUS mask on the grid."""
    states = states_frame(CATALOG)
    lines = []
    for geom in states.geometry.simplify(3000):
        for poly in getattr(geom, "geoms", [geom]):
            ring = np.asarray(poly.exterior.coords) / 1000
            lines.append(np.round(ring, 1).tolist())
    return states, lines, region_mask("CONUS", G, states).astype("uint8")


def stats_for(a):
    v = a[np.isfinite(a)]
    if not v.size:
        return {"valid_frac": 0.0}
    q = np.percentile(v, [0, 1, 50, 99, 99.9, 100])
    pos = v[v > 0]
    return {
        "valid_frac": round(float(v.size / a.size), 4),
        "min": float(q[0]), "p01": float(q[1]), "p50": float(q[2]), "p99": float(q[3]), "p999": float(q[4]), "max": float(q[5]),
        "pos_frac": round(float(pos.size / v.size), 4),
        "pos_p99": float(np.percentile(pos, 99)) if pos.size else 0.0,
    }


def warnings_for(defn, entry):
    out = []
    have, want = entry.get("cell_statistic"), defn.doc["cell_aggregation"]
    if have and have != want:
        out.append(f"{defn.ref} assumes the cell {want}, but this data holds the cell {have}; its threshold may not carry over.")
    if defn.status == "draft":
        out.append(f"{defn.ref} is a draft: it can still change without a new version.")
    if "placeholder" in (defn.doc.get("notes") or "").lower():
        out.append(f"{defn.ref} uses a placeholder threshold (see its notes).")
    return out


def build_event(event_id, states):
    ev = EVENTS[event_id]
    hours = event_hours(ev)
    out_dir = OUT_ROOT / event_id
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.f32*"):
        if old.name != "cells_lonlat.f32":
            old.unlink()
    print(f"\n{ev['title']}: {hours[0]} → {hours[-1]} ({len(hours)} h) on {G.name} ({G.nx}x{G.ny})")

    variables, missing, slots, used_defs = [], [], {}, {}
    for spec in ev["variables"]:
        defn = REGISTRY.get(spec["definition"])
        try:
            if spec["dataset"] is None:
                raise FileNotFoundError("no dataset configured for this event")
            entry = CATALOG.dataset(spec["dataset"])
            a, note = load(entry, hours, G, **spec.get("opts", {}))
        except Exception as exc:  # missing input on this machine: record it, keep going
            print(f"  – {spec['key']:14s} not available: {type(exc).__name__}: {exc}")
            missing.append({"key": spec["key"], "label": spec["label"], "dataset": spec["dataset"],
                            "reason": f"{type(exc).__name__}: {str(exc).replace(str(Path.home()), '~')}"})
            continue
        if spec["color_slot"] and spec["color_slot"] in slots:
            raise ValueError(f"{spec['key']} and {slots[spec['color_slot']]} share colour slot {spec['color_slot']}; "
                             "give one of them a free slot in events.py (8 slots, one hazard each)")
        slots[spec["color_slot"]] = spec["key"]
        a = np.ascontiguousarray(a, dtype="<f4")
        # mtime=0 keeps the bytes identical across rebuilds of unchanged data, so git only sees real changes
        with gzip.GzipFile(out_dir / f"{spec['key']}.f32.gz", "wb", compresslevel=6, mtime=0) as fh:
            fh.write(a.tobytes())
        region_file = None
        if defn.doc["region"] != "CONUS":
            region_file = f"{spec['key']}.region.u8"
            region_mask(defn.doc["region"], G, states).astype("uint8").tofile(out_dir / region_file)
        st = stats_for(a)
        md = defn.to_manifest()
        used_defs[defn.ref] = md
        t = md["threshold"]
        variables.append({
            "key": spec["key"], "label": spec["label"], "short": spec["short"], "units": md["variable"]["units"],
            "family": md["family"], "direction": t["op"],
            "threshold": t.get("value", st.get("p99", 0.0)),
            "color_slot": spec["color_slot"], "ramp": spec["ramp"], "file": f"{spec['key']}.f32.gz",
            "region_file": region_file, "source": note, "dataset": spec["dataset"],
            "estimate": bool(entry.get("estimate")), "caveat": " ".join((entry.get("caveat") or "").split()),
            "definition": md, "warnings": warnings_for(defn, entry), "stats": st,
        })
        print(f"  ✓ {spec['key']:14s} {defn.ref:24s} valid {st['valid_frac']:.0%}  max {st.get('max', float('nan')):.4g} {md['variable']['units']}  | {note}")

    G.cell_corners_lonlat().astype("<f4").tofile(out_dir / "cells_lonlat.f32")
    CONUS.tofile(out_dir / "in_conus.u8")

    manifest = {
        "event_id": event_id, "title": ev["title"],
        "start": f"{hours[0]:%Y-%m-%dT%H:%M:%SZ}", "n_hours": len(hours), "step_hours": 1,
        "grid": {"name": G.name, "nx": G.nx, "ny": G.ny, "x0_km": G.x[0] / 1000, "y0_km": G.y[0] / 1000,
                 "dx_km": G.dx / 1000, "dy_km": G.dy / 1000, "crs": "EPSG:5070"},
        "variables": variables, "missing": missing,
        "built": pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%MZ"),
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False))
    return ({"event_id": event_id, "title": ev["title"], "start": manifest["start"], "n_hours": len(hours),
             "n_variables": len(variables)}, used_defs)


if __name__ == "__main__":
    targets = sys.argv[1:] or list(EVENTS)
    unknown = [t for t in targets if t not in EVENTS]
    if unknown:
        sys.exit(f"unknown event(s) {unknown}; choose from {list(EVENTS)}")
    errors, _ = REGISTRY.check()
    if errors:
        sys.exit("hazard definition registry has errors:\n  " + "\n  ".join(errors))
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    states, lines, CONUS = build_states()
    (OUT_ROOT / "states.json").write_text(json.dumps({"crs": "EPSG:5070", "units": "km", "lines": lines}))

    index_path = OUT_ROOT / "events.json"
    index = {e["event_id"]: e for e in (json.loads(index_path.read_text()) if index_path.exists() else [])}
    defs_path = OUT_ROOT / "definitions.json"
    defs = json.loads(defs_path.read_text()) if defs_path.exists() else {}
    for t in targets:
        index[t], used = build_event(t, states)
        defs.update(used)
    index_path.write_text(json.dumps([index[k] for k in EVENTS if k in index], indent=1, ensure_ascii=False))
    defs_path.write_text(json.dumps(dict(sorted(defs.items())), indent=1, ensure_ascii=False))
    print(f"\nWrote {OUT_ROOT}. Start the app with:  python -m http.server 8765 -d {HERE / 'app'}")
