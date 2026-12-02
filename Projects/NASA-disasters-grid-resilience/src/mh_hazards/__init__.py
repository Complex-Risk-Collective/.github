"""Multi-hazard definitions, episodes and data access for the NASA grid-resilience project.

- registry: versioned hazard definitions (hazard_definitions/<id>/v<N>.yaml)
- episodes: definition + gridded values -> per-cell episodes, with threshold / merge-gap sweeps
- catalog:  where each dataset lives (data_catalog.yaml), so code never hard-codes paths
- grid:     the analysis grid (EPSG:5070, 50 km)
- loaders:  read a catalog dataset onto the grid as an hourly (time, y, x) array

Every episode row carries the id, version and content hash of the definition that produced it.
"""

_EXPORTS = {
    "HazardDefinition": "registry", "Registry": "registry", "load_registry": "registry",
    "build_episodes": "episodes", "episode_mask": "episodes", "exceedance": "episodes", "sweep": "episodes",
    "load_catalog": "catalog",
}
__all__ = list(_EXPORTS)


def __getattr__(name):  # lazy, so `python -m mh_hazards.registry` doesn't import the module twice
    if name in _EXPORTS:
        import importlib
        return getattr(importlib.import_module(f".{_EXPORTS[name]}", __name__), name)
    raise AttributeError(name)
