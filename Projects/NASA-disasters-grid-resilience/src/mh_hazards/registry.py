"""Hazard definition registry: one versioned YAML file per definition.

Layout: hazard_definitions/<id>/v<N>.yaml. A definition states what turns a variable into a hazard: the
variable, threshold, time window, how the data summarises a grid cell, the merge gap, the minimum duration,
the hazard family and the region. See hazard_definitions/README.md for the fields.

Versions are immutable once they leave draft: registry.lock.json records each released version's content
hash, and `check` fails if a released file was edited. Change a definition by adding v<N+1>.

    PYTHONPATH=src python -m mh_hazards.registry list
    PYTHONPATH=src python -m mh_hazards.registry check
    PYTHONPATH=src python -m mh_hazards.registry lock
    PYTHONPATH=src python -m mh_hazards.registry import drafts.yaml   # e.g. exported from the dashboard
"""

import copy
import datetime as dt
import hashlib
import json
import re
import sys
from pathlib import Path

import pandas as pd
import yaml

from .grid import PROJECT_DIR

REGISTRY_DIR = PROJECT_DIR / "hazard_definitions"
LOCK_NAME = "registry.lock.json"

FAMILIES = ("space_weather", "terrestrial", "wildfire", "disruption")
STATUSES = ("draft", "provisional", "production", "retired")
WINDOW_STATS = ("max", "mean", "sum", "min")
CELL_AGGREGATIONS = ("max", "mean", "min", "median", "sum", "count", "nearest_site", "area")
OPS = (">=", "<=")
REQUIRED = ("id", "version", "status", "label", "family", "variable", "cell_aggregation", "time_window",
            "threshold", "merge_gap", "min_duration", "region")
HASHED = ("id", "version", "family", "variable", "cell_aggregation", "time_window", "threshold", "merge_gap",
          "min_duration", "region", "bridge_missing", "exposure")


def hours(value):
    """'1h', '30min', '2d', 0 or 1.5 → hours as float."""
    if isinstance(value, (int, float)):
        return float(value)
    return pd.Timedelta(str(value)).total_seconds() / 3600


class DefinitionError(ValueError):
    pass


class HazardDefinition:
    """One version of one hazard definition. `overrides` records sweep changes on top of the file."""

    def __init__(self, doc, path=None, overrides=None):
        self.doc = doc
        self.path = Path(path) if path else None
        self.overrides = dict(overrides or {})
        self.validate()

    # identity ------------------------------------------------------------------------------------------
    @property
    def id(self):
        return self.doc["id"]

    @property
    def version(self):
        return int(self.doc["version"])

    @property
    def ref(self):
        return f"{self.id}@v{self.version}"

    @property
    def status(self):
        return self.doc["status"]

    @property
    def hash(self):
        """Short hash of the fields that change results (not status, label, notes or provenance, and not
        sweep overrides), so promoting a version or fixing its notes keeps the hash."""
        content = {k: v for k, v in self.doc.items() if k in HASHED}
        canon = json.dumps(content, sort_keys=True, default=str, separators=(",", ":"))
        return hashlib.sha256(canon.encode()).hexdigest()[:12]

    # parameters (with sweep overrides applied) ---------------------------------------------------------
    @property
    def threshold(self):
        t = dict(self.doc["threshold"])
        if "threshold" in self.overrides:
            key = "percentile" if t["type"] == "percentile" else "value"
            t[key] = self.overrides["threshold"]
        return t

    @property
    def op(self):
        return self.threshold["op"]

    @property
    def merge_gap_h(self):
        return hours(self.overrides.get("merge_gap", self.doc["merge_gap"]))

    @property
    def min_duration_h(self):
        return hours(self.overrides.get("min_duration", self.doc["min_duration"]))

    @property
    def window_h(self):
        return hours(self.overrides.get("time_window", self.doc["time_window"]["length"]))

    @property
    def window_stat(self):
        return self.doc["time_window"]["statistic"]

    @property
    def bridge_missing(self):
        return bool(self.doc.get("bridge_missing", False))

    def with_overrides(self, **kw):
        """Same definition with sweep parameters changed: threshold, merge_gap, min_duration, time_window."""
        unknown = set(kw) - {"threshold", "merge_gap", "min_duration", "time_window"}
        if unknown:
            raise DefinitionError(f"cannot override {sorted(unknown)}")
        return HazardDefinition(self.doc, self.path, {**self.overrides, **{k: v for k, v in kw.items() if v is not None}})

    def provenance_columns(self):
        """Columns every result row carries, so a number is never separated from its definition."""
        t = self.threshold
        return {
            "definition_id": self.id, "definition_version": self.version, "definition_hash": self.hash,
            "definition_status": self.status,
            "threshold_type": t["type"], "threshold_op": t["op"],
            "threshold_value": t.get("value", t.get("percentile")), "threshold_floor": t.get("floor"),
            "time_window_h": self.window_h, "merge_gap_h": self.merge_gap_h, "min_duration_h": self.min_duration_h,
            "overridden": ",".join(sorted(self.overrides)) or "",
        }

    def to_manifest(self):
        """What the dashboard needs (JSON-safe)."""
        return {
            "id": self.id, "version": self.version, "ref": self.ref, "hash": self.hash, "status": self.status,
            "label": self.doc["label"], "family": self.doc["family"],
            "variable": self.doc["variable"], "cell_aggregation": self.doc["cell_aggregation"],
            "threshold": self.threshold, "time_window_h": self.window_h, "time_stat": self.window_stat,
            "merge_gap_h": self.merge_gap_h, "min_duration_h": self.min_duration_h,
            "bridge_missing": self.bridge_missing, "region": self.doc["region"],
            "notes": (self.doc.get("notes") or "").strip(),
        }

    # validation ----------------------------------------------------------------------------------------
    def validate(self):
        d, where = self.doc, f" ({self.path})" if self.path else ""
        missing = [k for k in REQUIRED if k not in d]
        if missing:
            raise DefinitionError(f"missing {missing}{where}")
        if not re.fullmatch(r"[a-z][a-z0-9_]*", str(d["id"])):
            raise DefinitionError(f"id {d['id']!r} must be lower_snake_case{where}")
        if not isinstance(d["version"], int) or d["version"] < 1:
            raise DefinitionError(f"version must be a positive integer{where}")
        for key, allowed in (("status", STATUSES), ("family", FAMILIES), ("cell_aggregation", CELL_AGGREGATIONS)):
            if d[key] not in allowed:
                raise DefinitionError(f"{key} {d[key]!r} not in {allowed}{where}")
        if not isinstance(d["variable"], dict) or not {"name", "units"} <= set(d["variable"]):
            raise DefinitionError(f"variable needs name and units{where}")
        tw = d["time_window"]
        if not isinstance(tw, dict) or tw.get("statistic") not in WINDOW_STATS or hours(tw.get("length", -1)) <= 0:
            raise DefinitionError(f"time_window needs length > 0 and statistic in {WINDOW_STATS}{where}")
        t = d["threshold"]
        if t.get("op") not in OPS:
            raise DefinitionError(f"threshold.op must be one of {OPS}{where}")
        if t.get("type") == "absolute":
            if not isinstance(t.get("value"), (int, float)):
                raise DefinitionError(f"absolute threshold needs a numeric value{where}")
        elif t.get("type") == "percentile":
            if not 0 < float(t.get("percentile", -1)) < 100:
                raise DefinitionError(f"percentile threshold needs 0 < percentile < 100{where}")
            if t.get("reference", "analysis_window") != "analysis_window":
                raise DefinitionError(f"only reference: analysis_window is implemented{where}")
        else:
            raise DefinitionError(f"threshold.type must be absolute or percentile{where}")
        for key in ("merge_gap", "min_duration"):
            if hours(d[key]) < 0:
                raise DefinitionError(f"{key} must be >= 0{where}")
        r = d["region"]
        if not (r == "CONUS" or (isinstance(r, dict) and isinstance(r.get("states"), list) and r["states"])):
            raise DefinitionError(f"region must be CONUS or {{states: [..]}}{where}")
        if self.path is not None:
            expect = (self.path.parent.name, self.path.name)
            if expect != (d["id"], f"v{d['version']}.yaml"):
                raise DefinitionError(f"file should be {d['id']}/v{d['version']}.yaml, found {'/'.join(expect)}")

    def __repr__(self):
        extra = f" +{self.overrides}" if self.overrides else ""
        return f"<HazardDefinition {self.ref} {self.status}{extra}>"


class Registry:
    def __init__(self, root=REGISTRY_DIR):
        self.root = Path(root)
        self.defs = {}
        for path in sorted(self.root.glob("*/v*.yaml")):
            d = HazardDefinition(yaml.safe_load(path.read_text()), path)
            self.defs[d.ref] = d

    @property
    def lock_path(self):
        return self.root / LOCK_NAME

    def ids(self):
        return sorted({d.id for d in self.defs.values()})

    def versions(self, id_):
        return sorted((d for d in self.defs.values() if d.id == id_), key=lambda d: d.version)

    def get(self, ref, allow_draft=False):
        """'id@v3' → that version; 'id' → the latest version that is not a draft (or retired)."""
        if "@" in ref:
            if ref not in self.defs:
                raise KeyError(f"{ref} is not in the registry")
            return self.defs[ref]
        usable = [d for d in self.versions(ref) if d.status != "retired" and (allow_draft or d.status != "draft")]
        if not usable:
            raise KeyError(f"no {'' if allow_draft else 'non-draft '}version of {ref!r} in the registry")
        return usable[-1]

    # immutability ----------------------------------------------------------------------------------------
    def read_lock(self):
        return json.loads(self.lock_path.read_text()) if self.lock_path.exists() else {}

    def check(self):
        """(errors, warnings). Errors: a released version whose content changed after it was locked."""
        lock, errors, warnings = self.read_lock(), [], []
        for d in self.defs.values():
            if d.status == "draft":
                continue
            if d.ref not in lock:
                warnings.append(f"{d.ref} is {d.status} but not locked yet (run `lock`)")
            elif lock[d.ref] != d.hash:
                errors.append(f"{d.ref} changed after release (hash {lock[d.ref]} -> {d.hash}); "
                              f"revert it and add v{max(x.version for x in self.versions(d.id)) + 1} instead")
        for ref in lock:
            if ref not in self.defs:
                errors.append(f"{ref} is locked but its file is missing")
        return errors, warnings

    def lock(self):
        """Record hashes of released (non-draft) versions that are not locked yet. Never rewrites an entry."""
        lock, added = self.read_lock(), []
        for d in sorted(self.defs.values(), key=lambda d: d.ref):
            if d.status != "draft" and d.ref not in lock:
                lock[d.ref] = d.hash
                added.append(d.ref)
        self.lock_path.write_text(json.dumps(dict(sorted(lock.items())), indent=1) + "\n")
        return added

    def import_drafts(self, path):
        """Write each YAML document in `path` as the next free version of its id, with status draft."""
        written = []
        for doc in yaml.safe_load_all(Path(path).read_text()):
            if not doc:
                continue
            doc = copy.deepcopy(doc)
            existing = self.versions(doc["id"])
            doc["version"] = (existing[-1].version + 1) if existing else 1
            doc["status"] = "draft"
            prov = doc.setdefault("provenance", {})
            prov.setdefault("created", dt.date.today().isoformat())
            target = self.root / doc["id"] / f"v{doc['version']}.yaml"
            d = HazardDefinition(doc, target)  # validates before writing
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(dump_yaml(doc))
            self.defs[d.ref] = d
            written.append(target)
        return written


def dump_yaml(doc):
    order = [*REQUIRED, "bridge_missing", "exposure", "provenance", "notes"]
    ordered = {k: doc[k] for k in order if k in doc}
    ordered.update({k: v for k, v in doc.items() if k not in ordered})
    return yaml.safe_dump(ordered, sort_keys=False, allow_unicode=True, width=100)


def load_registry(root=REGISTRY_DIR):
    return Registry(root)


def _main(argv):
    if not argv or argv[0] not in ("list", "check", "lock", "import"):
        print(__doc__)
        return 2
    reg = Registry()
    if argv[0] == "list":
        for id_ in reg.ids():
            vs = reg.versions(id_)
            print(f"{id_:28s} " + "  ".join(f"v{d.version}:{d.status}" for d in vs) + f"   | {vs[-1].doc['label']}")
        return 0
    if argv[0] == "check":
        errors, warnings = reg.check()
        for w in warnings:
            print("warning:", w)
        for e in errors:
            print("ERROR:", e)
        print(f"{len(reg.defs)} definitions, {len(errors)} errors, {len(warnings)} warnings")
        return 1 if errors else 0
    if argv[0] == "lock":
        errors, _ = reg.check()
        if errors:
            print("\n".join("ERROR: " + e for e in errors))
            return 1
        added = reg.lock()
        print(f"locked {len(added)} new version(s): {', '.join(added) or 'none'}")
        return 0
    if len(argv) < 2:
        print("usage: import <drafts.yaml>")
        return 2
    for p in reg.import_drafts(argv[1]):
        print("wrote", p.relative_to(PROJECT_DIR))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
