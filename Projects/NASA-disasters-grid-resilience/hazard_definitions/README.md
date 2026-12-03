# Hazard definition registry

Each file here defines what turns a variable into a hazard. Every result computed from a definition (episodes, sweeps, dashboard exports) carries the definition's **id, version and hash**, because a number without its definition can't be interpreted. Everything else reads from this registry: the episode builder (`src/mh_hazards/episodes.py`), the hazard explorer dashboard, and notebooks.

## Layout and rules

```
hazard_definitions/
  <id>/v1.yaml, v2.yaml, …     one file per version
  registry.lock.json           content hash of every released version
```

- **Versions are immutable once released.** Any status other than `draft` counts as released. To change a released definition, add the next version; don't edit the file. `check` fails if a released file's content changed after it was locked. Changing `status`, `label`, `notes` or `provenance` doesn't change the hash, so promoting a version or fixing its notes is fine.
- **Drafts** (`status: draft`) can be edited freely and are never locked.
- `status`: `draft` → `provisional` (usable, not validated) → `production` → `retired`.
- Code asking for `id` without a version gets the latest version that isn't a draft or retired. Use `id@v2` to pin a version.

## Fields

| Field | Meaning |
|---|---|
| `id`, `version` | `lower_snake_case` name; integer version matching the file name |
| `status`, `label`, `family` | lifecycle; display name; `space_weather`, `terrestrial`, `wildfire` or `disruption` |
| `variable` | `name` (variable in the source product), `units` (of the threshold), `product` (free text) |
| `cell_aggregation` | how the data summarises a 50 km cell (`max`, `mean`, `sum`, `count`, `area`, `nearest_site`, …). Must match the product (see `cell_statistic` in `data_catalog.yaml`); a threshold tuned on cell means doesn't carry over to cell maxima |
| `time_window` | `length` (e.g. `1h`, `3h`) and `statistic` (`max`, `mean`, `sum`, `min`): each value becomes that statistic over the trailing window. `1h` on hourly data leaves values unchanged |
| `threshold` | `type: absolute` with `op` (`>=` or `<=`) and `value`, or `type: percentile` with `op`, `percentile` and optional `floor`. Percentiles are each cell's own, over the analysis window, compared strictly (`>`, `<`) so mostly-zero cells don't count at zero |
| `merge_gap` | two exceedance runs join into one episode when the gap between them is at most this long |
| `bridge_missing` | if `false` (default), a gap containing missing data never joins two runs |
| `min_duration` | episodes shorter than this (first to last exceeding hour, inclusive) are dropped |
| `region` | `CONUS`, or `{states: [CA, NV]}`; cells whose centre is within 25 km of the region |
| `exposure` | `excess`: accumulated exposure = Σ \|value − threshold\| × hours over the exceeding steps |
| `provenance` | `created`, `author`, `supersedes` (e.g. `damaging_gust@v1`) and `basis`: where the threshold comes from |
| `notes` | caveats, in prose |

## Commands

Run these from the project folder (`Projects/NASA-disasters-grid-resilience`):

```bash
PYTHONPATH=src python -m mh_hazards.registry list
PYTHONPATH=src python -m mh_hazards.registry check            # run before committing
PYTHONPATH=src python -m mh_hazards.registry lock             # after adding a released version
PYTHONPATH=src python -m mh_hazards.registry import drafts.yaml
```

`import` takes a multi-document YAML file, for example from the dashboard's *Export definitions*. It writes each document as the next free version of its id, with `status: draft`. Review a draft, change its status, then run `lock`.

## The v1 set

Every v1 records the hazard explorer's original defaults: the same thresholds, no merging, and a 1 h minimum. That gives later versions a baseline. Several v1 thresholds are placeholders, and their `notes` say so. The most important caveat: the v1 terrestrial thresholds were applied to cell-**mean** grids, while the v2.1+ weather products use the cell **max**.

## The v2 drafts (cell-max weather)

`large_hail_mesh`, `damaging_gust`, `heavy_rain_1h`, `rotation_track` and `extreme_rain_ari` have draft v2 versions for the v2.1 weather products, where MRMS variables and gust are cell maxima: hail ≥ 25.4 mm (on the renamed `MESH_Max_60min_00.50`), gust ≥ 25 m/s, 1-h rain ≥ 25 mm, rotation ≥ 20 × 0.001 s⁻¹, and ARI ≥ 10 years. Each one's `provenance.basis` says where its threshold comes from. The rotation threshold in particular still needs a physical justification. They stay drafts until the team reviews them; then promote and `lock` them. `extreme_heat` stays at v1, because 2 m temperature is still a cell mean.

## Using it from Python

```python
import sys; sys.path.insert(0, "src")
from mh_hazards import load_registry, build_episodes, sweep

reg = load_registry()
gust = reg.get("damaging_gust")            # latest released version
episodes = build_episodes(values, times, gust, region_mask=conus, grid=grid)
eps, summary = sweep(values, times, gust, thresholds=[20, 25, 30], merge_gaps=["0h", "2h", "6h"])
```

`values` is a `(time, y, x)` array (or an xarray DataArray) and `times` the hourly time axis. `mh_hazards.loaders.load()` produces both from a `data_catalog.yaml` dataset.
