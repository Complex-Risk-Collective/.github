# Multi-hazard explorer

A local browser app for exploring how to define hazards. Each variable starts from a versioned definition in the project's hazard definition registry. You can then:
- change its threshold, time window and episode rules and see the resulting hazard episodes;
- define rules for when hazards close together in space and time count as a potentially significant interaction;
- step through the event with a time slider;
- export what you changed as new draft definition versions.

It runs entirely on your machine: no ArcGIS, no internet connection, no extra libraries.

## Quick start

The built data for every event is committed in `app/data/`, so you only need Python's built-in web server:

```bash
cd Projects/NASA-disasters-grid-resilience/hazard_explorer
python -m http.server 8765 -d app       # then open http://localhost:8765
```

To rebuild the data after changing `events.py`, a definition or an input, use any env with xarray, geopandas, scipy, pyproj and pyyaml (for example the project's `environment.yml`):

```bash
python build_data.py                    # all events on both grids, or: python build_data.py june_2024
python build_data.py --grid conus_50km_v1 june_2024   # one grid
```

This takes about 30 seconds and writes `app/data/<grid>/<event>/` for each grid (about 115 MB in total, gzipped).

## How it fits together

```
data_catalog.yaml        where each dataset lives          ┐
hazard_definitions/      what makes a variable a hazard    ├─ build_data.py ─▶ app/data/ ─▶ app (browser)
events.py                which data + definition per event ┘        (uses src/mh_hazards)
```

- **`../data_catalog.yaml`** lists every dataset: its location, its grid, and how it summarises a 50 km cell (mean, max, …). Data paths are relative to `~/Downloads/mh_notebook_data/`, or to `$MH_DATA_ROOT` if that is set. Pointing the project at newer data means editing the catalog only.
- **`../hazard_definitions/`** is the registry. It holds one YAML file per definition version, giving the threshold, time window, cell aggregation, merge gap, minimum duration, family and region. See its README.
- **`events.py`** pins, for each event variable, a dataset and a definition version (for example `damaging_gust@v1`).
- **`../src/mh_hazards/`** is the shared Python package. It contains the data loaders, the registry, and the episode builder that notebooks use. The app applies the same episode rules in the browser, and both give identical episodes; this was checked on every variable, including non-default windows, percentiles, merge gaps and minimum durations.
- **The app** reads `app/data/` by default. To read built data from another host, add `?data=https://…/data/` to the URL.

## What's in the app

**Hazard thresholds (left).** Each hazard card shows:
- **its definition:** id, version and status, plus a *modified* tag once you change anything;
- **any warnings,** for example a placeholder threshold, a draft definition, or a definition tuned on cell means while the data holds cell maxima;
- **the threshold:** absolute, or *place-specific percentile*, which compares each cell with its own percentile over the event window (not a climatology), with an optional absolute floor. Direction is *high (≥)* or *low (≤)*;
- **time window & episodes:** each hour can take the max, mean, sum or min over a trailing window. Runs of exceeding hours separated by gaps no longer than the *merge gap* (with data in every gap hour) become one **hazard episode**, and episodes shorter than the *minimum duration* are dropped;
- **status:** cells in an episode now, and over the event in cell-hours and episodes.

**Interaction rules (left).** A cell is flagged in a given hour when:
- at least *N* of the rule's hazards are in an episode within *R* km of the cell and within ± *W* hours, and
- the rule's *including* hazard is among them, if one is set, and
- (with *only flag cells where one of these hazards occurs* ticked) one of the rule's hazards occurs in that cell itself during the window.

The default rules are *any two hazards* and *space weather + another hazard*, plus *hazard near outages* when the event has Eagle-I data. Outages are disruption data, not a hazard, so the hazard rules leave them out. You can have up to 8 rules.

**Views (centre).**
- *Interactions map:*
  - a background field of your choice;
  - an outline per hazard in an episode (outages are dashed ink);
  - hatched flagged cells.

  Drag the legend by its header, collapse it with – / +, and double-click its header to reset it.
- *Variable fields:* one panel per variable, with episode contours.

The timeline below the map shows how many cells each hazard and rule has in every hour. Click or drag on it to move in time.

**Right panel.**
- **Flagged episodes:** flagged cells connected in space and time, ranked by cell-hours. Click one to jump to its peak.
- **Cell detail:** each variable's hourly series at the pinned cell, with the threshold and episode hours marked, and a summary of that cell's episodes.
- **Data notes:** the grid, each variable's definition and hash, its source, and any inputs missing on this machine.

**Settings and exports** (top right):
- *Settings:*
  - Save and load thresholds and rules as JSON.
  - *Reset to definitions* restores the registry definitions.
  - Settings are also kept in your browser, per event.
- *Export → Definitions:* every hazard you changed, as the next **draft** version of its definition, in one YAML file. Add the drafts to the registry with `PYTHONPATH=src python -m mh_hazards.registry import <file>` (run from the project folder). Each draft records which version it supersedes and exactly what changed.
- *Export → Hazard episodes:* one row per episode per cell, with the same columns as `mh_hazards.episodes.build_episodes`. Every row carries the definition id, version, hash and any modified fields.
- *Export → Flagged cells / Interaction episodes:* GeoJSON (time-stamped, opens in QGIS or ArcGIS) and CSV. Both record the definitions used.
- The URL (`#event=…&t=…&cell=…`) reopens the same hour and cell.

Keyboard: ← / → step an hour; space plays or pauses.

## Events

| Event | Variables | Notes |
|---|---|---|
| `june_2024`, the proving ground | geoelectric field (NOAA), fire-event polygons, Eagle-I outages, and terrestrial weather v2.1: 1-h rain, gust, temperature, MESH hail, rotation, rainfall ARI | Weather is cell **max** for MRMS and gust, so those use the draft v2 definitions; temperature is a cell mean and keeps `extreme_heat@v1`. FLASH rainfall products are missing on June 26. June 16 and 27 are partial days for space weather. |
| `marapr_2023` | McGranaghan Eh, precipitation, gust, temperature, MESH, rotation, rainfall ARI, FRP | Weather grids hold cell **means** (v1 definitions) |
| `gannon_2024` | geoelectric field (NOAA), NEXRAD hail and tornado signatures, Eagle-I outages | May 2024 weather and FRP grids aren't on this machine |

## Data and caveats

- **Two grids, switchable** with the *Grid* selector in the header (remembered, and in the URL as `#grid=`). Every event is built on both, because the team's products don't share one grid yet:

  | | Weather grid (104 × 55, default) | v1 grid (107 × 67) |
  |---|---|---|
  | File | `data/analysis_grid_CONUS_50km.nc` (the June delivery's `…_v2_terrestrial_weather.nc` is byte-identical) | `data/analysis_grid_CONUS_50km_v1.nc` |
  | Weather | exact | moved to the nearest v1 cell (the grids are offset by 4.9 km × 19.4 km, so up to about 20 km); no data south of about 28° N |
  | Eagle-I | re-aggregated by area overlap (counts split, never duplicated) | native |
  | South Florida and the tip of Texas | outside the grid: outages there dropped (2.4 % of June's customer-hours) | outages, space weather and fire shown; weather blank |

  Each event's *Data notes* say which grid it is on and what that means, and weather cards on the v1 grid carry a warning. The real fix is weather produced on the v1 grid (asked of the team). Validation results agree on both grids.
- **Cell mean vs cell max:** the 2023 MRMS/RTMA grids hold the **mean** over each cell, so point-scale thresholds don't transfer (cell-mean MESH peaks at about 3.8 mm). The v1 hail and rotation definitions are placeholders, and their cards say so. From v2.1 on (June 2024), MRMS variables and gust are cell **maxima**: the files record each variable's `cell_statistic`, and June uses the **draft v2 definitions** (hail ≥ 25.4 mm on `MESH_Max_60min_00.50`, gust ≥ 25 m/s, 1-h rain ≥ 25 mm, rotation ≥ 0.02 s⁻¹, ARI ≥ 10 years).
- **Heat in June:** temperature ≥ 35 °C (cell mean, `extreme_heat@v1`) covers much of the South and Southwest for days, so it dominates the *any two hazards* episodes. Consider a higher threshold, a duration rule, or the new `heat_index_max` variable.
- **Fire events:** each polygon is the event's final perimeter, applied to every hour from its start date to its end date, so early hours overstate the burning area.
- **Eagle-I:** customers out, mapped from counties onto the grid by area. NaN outside reported counties. Zero means no reported outages, not verified power. The cell-level definition `power_outage_eaglei@v1` is a draft for display. The team's production impact-episode definition is county-level (`county_p99`, `notebooks/decisions.md`).
- **Space weather:** each cell takes the nearest site within 75 km; farther cells have no data and are drawn in grey.
- **Place-specific percentiles** are relative to the loaded window, not a climatology.

## Adding an event, dataset or definition

1. **New data:** add an entry to `../data_catalog.yaml` with `kind` (`daily_grid`, `site_nc`, `noaa_geoe`, `swdi_points`, `eaglei_grid` or `fire_polygons`), `path` and `cell_statistic`.
2. **New definition or version:** add `../hazard_definitions/<id>/v<N>.yaml` (or import a dashboard export), then run `PYTHONPATH=src python -m mh_hazards.registry check`. When it's released, run `lock`.
3. **New event:** add it to `EVENTS` in `events.py`. For each variable give a key, label, short name, dataset (plus loader `opts`), definition version, colour slot (1–8 for hazards, one each; 0 for disruption data) and ramp. Then run `python build_data.py <event_id>`.

## Files

| Path | What it is |
|---|---|
| `events.py` | Events, and the dataset + definition version for each variable |
| `build_data.py` | Loads each variable onto each grid (via `src/mh_hazards`) and writes `app/data/<grid>/<event>/` |
| `app/index.html`, `app/app.js`, `app/style.css` | The app: plain HTML/JS, no build step |
| `app/data/` | Built by `build_data.py` and committed so the app runs without rebuilding: `manifest.json` (with each variable's definition), `<variable>.f32.gz`, masks, cell corners, `states.json`, `events.json`, `definitions.json` |
