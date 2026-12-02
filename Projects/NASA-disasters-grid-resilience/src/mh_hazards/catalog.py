"""Data catalog: one place that says where every dataset lives and what it is.

data_catalog.yaml (project root) names a data root and a list of datasets. Code asks the catalog for a
dataset by key instead of hard-coding paths, so pointing the project at newer data (or, later, a shared
host) means editing the catalog, not the code.

The data root is, in order: the MH_DATA_ROOT environment variable, the catalog's `data_root`, or
~/Downloads/mh_notebook_data.
"""

import os
from pathlib import Path

import yaml

from .grid import PROJECT_DIR, Grid

CATALOG_PATH = PROJECT_DIR / "data_catalog.yaml"


class Catalog:
    def __init__(self, path=CATALOG_PATH):
        self.path = Path(path)
        doc = yaml.safe_load(self.path.read_text())
        root = os.environ.get("MH_DATA_ROOT") or doc.get("data_root") or "~/Downloads/mh_notebook_data"
        self.data_root = Path(root).expanduser()
        self.grids = {k: PROJECT_DIR / v for k, v in doc["grids"].items()}
        self.default_grid = doc["default_grid"]
        self.datasets = doc["datasets"]

    def grid(self, name=None):
        return Grid(self.grids[name or self.default_grid])

    def dataset(self, key):
        """The dataset entry with its location resolved: `repo_path` is relative to the project folder,
        `path` to the data root (absolute paths are kept)."""
        if key not in self.datasets:
            raise KeyError(f"dataset {key!r} is not in {self.path.name}; known: {sorted(self.datasets)}")
        entry = dict(self.datasets[key], key=key)
        if "repo_path" in entry:
            entry["path"] = PROJECT_DIR / entry["repo_path"]
        else:
            p = Path(entry["path"]).expanduser()
            entry["path"] = p if p.is_absolute() else self.data_root / p
        return entry


def load_catalog(path=CATALOG_PATH):
    return Catalog(path)
