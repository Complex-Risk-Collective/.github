
# Architecture

> **Original purpose of this file**
>
> This file should detail what is in this directory, file structure, key dependencies, and directories the code accesses outside this directory.

## Purpose

This project develops a data-driven, graph-based system for quantifying and reducing risk to the electric power grid from interacting space-weather, terrestrial-weather, and wildfire hazards. The scientific objectives and intended stakeholder partnerships are described in [README.md](../README.md). This document describes the implementation as of 2026-12-17. The repository contains reusable tested pipelines alongside exploratory notebooks and candidate hazard-definition experiments; a validated, current full-period multihazard catalogue is not yet available.

## Repository Layout

| Path | Role |
| --- | --- |
| `data/` | Small, local project assets: analysis-grid NetCDF, California and event AOIs, NERC boundaries, outage/intersection tables, and shapefile components. |
| `data_processing/` | Mixed research-processing modules: legacy terrestrial-weather ingestion, V3 hazard experiments, Eagle-I gridding, GeoE/OMNI/SuperMAG access, and shared utilities. The intended terrestrial-weather sub-area remains a documented but deferred reorganization. |
| `notebooks/` | Exploratory analyses, diagnostic experiments, event studies, visualizations, and the three project-maintenance documents. `_cache/` and `outputs/` contain notebook-generated or staged artifacts. |
| `output/production/` | Versioned derived experiment outputs and reports. The directory name `production` does not mean that a hazard definition or catalogue is scientifically validated. |
| `tests/` | Offline regression tests for Eagle-I mapping/pipeline, GeoE loading and analysis, and June hazard experiments. |
| `src/xrgrib/` and `pyproject.toml` | A small optional lazy GRIB xarray backend, used by an ERA5 experiment; current MRMS ingestion uses `cfgrib`. |
| `environment.yml` | Curated conda specification for reproducing project workflows; its default environment name is `nasa-grid-resilience`. |
| `src/environment.yml` | Older `grid_resilience` exported environment record; retained for comparison and historical reproducibility. |
| `data_processing/multi-haz.yml` | Older `multi-haz` processing environment record; not the canonical project environment. |
| `README.md` | Scientific motivation, goals, technical approach, and partner context. |

The `hazard_explorer` dashboard is being developed on a separate GitHub branch and is not part of this branch's implementation. Its editor tab or unmerged files should not be treated as available project code here.

The notebooks are deliberately named as experiments and versions. They are evidence of development and analysis, but they should not automatically be treated as reusable library code or as reproducible results. Many retain outputs from earlier execution even when their cells are currently marked unexecuted.

## Main Data Flow

```text
NOAA SWDI / NOAA SWPC / AWS MRMS and RTMA / wildfire sources / outage archives
				    |
			    download or cache
				    |
		   AnalysisGridTemplate (EPSG:5070)
				    |
		    daily gridding and xarray merge
				    |
		hazard layers on a shared 50 km CONUS grid
				    |
	notebooks: events, network projection, impacts, diagnostics
```

### Current processing boundary

`data_processing/` originated with terrestrial-weather ingestion and daily-file production under `/Users/ryanmc/Documents/NASA_JPL/Projects/NaturalHazards/NASA ROSES Disasters 2025-2027/data/terrestrial_weather`. It has since grown to include Eagle-I, GeoE, OMNI/SuperMAG, and bounded multihazard experiment modules, so it is no longer accurate to describe the whole directory as terrestrial-weather-only.

The intended future name for the terrestrial-weather subset is `terrestrial_weather_data_processing/`. This restructure is documented but deferred: moving files requires updating imports, notebook path assumptions, tests, and external callers. Future processing areas may separately organize grid impacts, space weather, wildfire, and shared utilities.

### Processing modules

- `data_processing/grid.py` defines `AnalysisGridTemplate`. It loads or creates a projected grid, stores per-cell latitude and longitude, creates bin edges, and can create hourly time axes.
- `data_processing/get_swdi_data.py` downloads NOAA SWDI CSV products; `aggregate_swdi.py` aggregates selected products to the analysis grid.
- `data_processing/get_aggregate_mrms_data.py` accesses public MRMS GRIB2 files on AWS, loads selected variables, and bins them to the grid.
- `data_processing/get_aggregate_rtma_data.py` performs the corresponding RTMA GRIB2 loading and gridding.
- `data_processing/pipeline.py` orchestrates one-day processing: SWDI, MRMS, and RTMA are merged with xarray and written as compressed daily NetCDF files.
- `data_processing/eaglei_grid_mapping.py` and `eaglei_grid_pipeline.py` implement polygon-area county-to-grid mapping and streamed annual Eagle-I products with QA/manifests. Existing annual gridded products use V2 and require reprocessing onto V3.
- `data_processing/geoe_data.py` is the shared NOAA GeoE daily-file loader (`open_geoe`, `select_geoe_files`). It decodes the seconds-of-day time convention, prefers per-day cleaned reprocessings (e.g. `NOAA_geoE/2024-2025`) over legacy files, and never concatenates model versions whose site grids differ; dropped days are reported in a provenance mapping. Covered by `tests/test_geoe_data.py` and used by the May 2024 storm notebook.
- `data_processing/omni_data.py` and `supermag_data.py` provide cache-first OMNI/SuperMAG readers; downloads require explicit opt-in.
- `data_processing/june_hazard_experiment.py` and `plot_june_hazard_experiment.py` generate and render the bounded June 2024 V3 empirical candidate experiment. They do not replace the legacy full-period pipeline.
- `data_processing/aggregate_eagle-i.py`, `aggregate_swdi.py`, and `grid.py` include legacy or shared utilities; inspect their assumptions before reuse.

The legacy top-level pipeline uses `xr.merge(..., compat="override")`, renames SWDI dimensions to `time`, `y`, and `x`, and writes files named `weather_CONUS_YYYYMMDD.nc`. It contains a machine-specific `PATH` (`/Users/marchett/Documents/Disasters/data`) and a June 2024 example date range; it is not the V3 June experiment runner and should not be treated as the current V3 producer.

## Canonical Spatial Representation

The current canonical CONUS representation is V3: a projected 50 km grid in EPSG:5070 with dimensions 68 x 110. V1 and V2 remain legacy grids. Every derived product, cache, manifest, and analysis must identify the grid version on which it was calculated; never infer the version from a filename alone.

| Grid version | Dimensions (`y` x `x`) | Current role and known locations |
| --- | ---: | --- |
| V1 | 55 x 104 | Legacy grid in `data/analysis_grid_CONUS_50km.nc`; retain only for explicitly versioned historical products. |
| V2 | 67 x 107 | Legacy expansion in `data/analysis_grid_CONUS_50km_v1.nc`; the filename suffix is historical and does not make this V1. Existing Eagle-I gridded products use this grid. |
| V3 | 68 x 110 | Canonical current grid at `/Users/ryanmc/Documents/NASA_JPL/Projects/NaturalHazards/NASA ROSES Disasters 2025-2027/data/terrestrial_weather/V3/analysis_grid_CONUS_50km_v1.nc`; used by the June 2024 V3 experiment. |

The V3 grid is not currently stored in this repository's `data/` directory. Grid identity should be recorded as an explicit version plus dimensions and preferably a coordinate fingerprint or file hash in every product manifest and NetCDF metadata.

## Hazard and Impact Inputs

| Family | Current sources and examples | Current role |
| --- | --- | --- |
| Severe weather | NOAA SWDI products such as `nx3tvs`, `nx3hail`, and `nx3structure` | Point/event observations aggregated to the common grid. |
| Terrestrial weather | MRMS and RTMA GRIB2 data on public AWS S3; legacy, V2, and V3 derived products | Hourly precipitation, reflectivity, lightning, wind, temperature, and related fields. The V3 June run is a candidate-definition experiment, not a validated production catalogue. |
| Space weather | NOAA SWPC InterMagEarthScope geoelectric NetCDF files, interpolated to a fill-masked, no-extrapolation analysis-grid cache (`geoe_interpolated_v1_fillmasked_interp_noextrap`, monthly NetCDFs, 2024-2025) | `Ex`/`Ey`-derived `E_mag` on the analysis grid, now also compared against Eagle-I grid-impact episodes to derive an operational threshold (see Eagle-I Processing below). |
| Wildfire | Daily wildfire event/polygon products, including GeoPackage-based inputs in recent work | Event inventory and spatial hazard mask. The final source contract is still provisional. |
| Grid impacts | Eagle-I county outage records, Whisker Labs JSON/THD data, and NERC/PJM/SCE experiments | Temporal and spatial impact evidence for validation and decision-support exploration. |

## Eagle-I Processing

Eagle-I county-level power-outage data has a county-native panel/episode workflow in `notebooks/geoe_eaglei_threshold_analysis.ipynb` and a separate gridding pipeline in `data_processing/eaglei_grid_pipeline.py`.

- **Raw sources:** two overlapping raw formats exist for 2024 (a daily-granular directory with a `Contains Override Data` column, and separate top-level annual legacy files for 2024 and 2025). The full-period production pipeline deliberately uses only the two annual legacy files for both years, after a source-collision bug was found where mixing both formats silently corrupted max-based aggregation (see `decisions.md`). The daily-granular source remains in use for the May 2024 pilot window only.
- **County panel:** `build_eaglei_county_panel()` builds a county-by-15-minute panel (58,183,354 rows, 3,077 counties, 2024-2025) from the raw source, with 2025's missing `total_customers` backfilled per-county from 2024 values.
- **Thresholds and episodes:** a per-county threshold table (99th-percentile customers-out/percent-out, floored absolute minimums) feeds `identify_eaglei_impact_episodes()`, which identifies impact episodes under the `county_p99` definition (see `decisions.md` for the full rule) -- 37,950 episodes across 2,999 counties in the current full-period run.
- **Matched quiet periods and GeoE alignment:** `construct_time_matched_quiet_periods()` builds time-conditioned quiet-period controls per episode, and a descriptor-extraction/bootstrap-shift pipeline compares GeoE electric-field exposure between the two populations -- the active workstream for a `space_weather_extreme` threshold (see `multihazard_database_plan.md`).
- **Gridding:** Eagle-I's native unit is county FIPS. Its existing annual gridded products and mapping records use V2 (67 x 107), despite legacy directory/file names containing `_v1`. Reprocess Eagle-I mapping and both years onto canonical V3 before combining the gridded product with V3 hazards. The county-native panel remains separate from this grid-version dependency.
- **Output locations:** Eagle-I-only outputs (panel, thresholds, episodes, quiet periods) live in `EAGLEI_DIR/processed/`; outputs that align Eagle-I against GeoE live in `space_weather/processed_data/` (`GEOE_OUTPUT_DIR`). These were deliberately separated after Eagle-I-only files were found duplicated in the wrong directory (see `eaglei_full_period_regen_checklist.md`).

## Network Analysis Layer

The network notebooks load transmission-line geometries, construct graph representations, clip them to event AOIs, and explore assigning gridded hazards to lines, substations, or other network elements. `grid_network_analysis_v1.ipynb` is foundational; `multihazard_network_analysis_experiment_v1.ipynb` through `v3` progressively combine network structure with hazard layers. The later notebooks are scaffolds and diagnostics: the final projection rule and multi-hazard impact score are not yet fixed.

## Observable System Architecture

The emerging scientific model is a five-state chain:

```text
Hazard -> Stress propagation -> Localized fault -> Outage / swell response -> Restoration
```

This is a conceptual architecture for organizing observables and hypotheses, not yet a validated causal model. The current measurement strategy is:

- Build local hazard-exposure features for lines, substations, and counties, including lag windows such as 0-6 hours.
- Treat Whisker sag, deep-sag, frequency-jump, outage, and swell behavior as intermediate stress or response observables.
- Use lagged Whisker features and network-neighbor terms to predict Eagle-I surge or major-outage states.
- Trace Whisker and Eagle-I events through space and time, then measure cluster growth, lead-lag relationships, spread, and recovery.
- Keep stress decomposed by hazard mechanism as well as summed, so attribution is not lost.

The primary proposed analysis table is a county-by-15-minute merged panel containing hazard exposures, Whisker states, Eagle-I states, network context, event phase, and recovery indicators. This panel is a proposed research product, not yet a stable artifact in the repository.

### Evidence and information levels

Risk surfaces should be developed only after classifying each outcome by the strongest available evidence:

| Outcome | Direct observation currently identified | Proxy or model candidate | Qualitative or unavailable gap |
| --- | --- | --- | --- |
| Voltage/frequency instability | Whisker frequency-jump and power-quality signals | Hazard-conditioned stress model | Direct transmission-level measurements need assessment. |
| Localized fault | No consistently identified direct fault series | Line/substation exposure and network-neighbor models | Fault mechanisms and labels remain a major gap. |
| Outage | Eagle-I and Whisker outage observations at different scales | Lagged hazard/stress prediction | Source reconciliation and coverage limits remain. |
| Islanding | No direct observation identified | Network simulation or partner data | Likely requires operational grid data. |
| Cascades | No direct cascade label identified | Graph-based spread and event-sequence models | Direct cascade evidence is fundamentally limited without system telemetry. |
| Restoration | Outage and swell decay may provide partial indicators | Recovery curves and phase-aware models | Restoration actions and operator state are not directly observed. |

The table is a working inventory and must be revised as datasets are inspected. It distinguishes observation from inference and from absence of quantitative information.


## Production and Validation Status

- The older full-period 2024-2025 MYRIAD production catalogue is legacy, out of date, and unvalidated; do not cite it as current validated results.
- The June 2024 V3 run in `output/production/june2024_v3_empirical_20261201_run02/` is the latest bounded empirical test. It completed with QA, but thresholds and event objects remain candidates pending independent physical validation.
- Whisker Labs analyses continue as an additional grid-impact workstream alongside multihazard database development; they are not replaced by the current database experiment.
- Reprocessing Eagle-I on V3 is required for aligned gridded impact analyses and has not been done.
- The current offline test suite has 75 passing tests in `spwxr_network_new`; one NumPy binary-compatibility warning was observed. No CI workflow was identified in the checked repository state.

## Notebook Families

- **Multi-hazard network analysis:** `multihazard_network_analysis_experiment_v1.ipynb`, `v2`, `v3`, and `multihazard_network_analysis_may2024_storm.ipynb` develop grid construction, AOI clipping, hazard alignment, network overlays, and event diagnostics.
- **California and event studies:** `ca_multihazard_2024_exploration.ipynb`, `multihazard_system_CA_experiment_v1.ipynb`, `CA_grid_representation_exploration.ipynb`, `California_shape_files.ipynb`, and `calculate_aoi_geojsons.ipynb` focus on California geometry, event AOIs, and system-level impact questions.
- **Grid impact data:** `grid_network_analysis_v1.ipynb`, `eagleI_outage_visualization_experiment_v1.ipynb`, `NERC_TADS_data_exploration_v1.ipynb`, `PJM_API_experiment_v1.ipynb`, `PJM_PCLLRW_experiment_v1.ipynb`, `SCE_PSPS_report_extractor_experiment_v1.ipynb`, and `whisker_labs_experiment_v1.ipynb` investigate network structure, outages, reliability data, and partner-specific sources.
- **MYRIAD identification:** `myriad_data_experiment_v1.ipynb` prepares a historical reference event list; `myriad_algorithm_multihazard_identification.ipynb` implements and tunes a CONUS multi-hazard event-identification workflow.
- **V2/V3 terrestrial-weather validation:** `terrestrial_hazard_v2_validation.ipynb` compares processing versions; `multihazard_database_plan.md` tracks the V3 June experiment and remaining validation tasks.
- **Space weather:** `NOAA_geoE_exploration_v1.ipynb` documents NOAA geoelectric file structure, caching, and location time series. Its current cells are unexecuted, although some outputs remain stored.
- **Eagle-I / GeoE distributional-shift analysis:** `geoe_eaglei_threshold_analysis.ipynb` builds the Eagle-I county outage panel and `county_p99` impact-episode table, constructs matched quiet-period controls, extracts GeoE electric-field descriptors over both populations from the interpolated cache, and scores distributional shift via a bootstrap log-exceedance-ratio -- the active workstream for a `space_weather_extreme` threshold (see `decisions.md` and `multihazard_database_plan.md`). See the dedicated "Eagle-I Processing" section above for the full pipeline.

## External Dependencies and Paths

The code currently reaches outside this directory. These paths are exact local paths observed in the work and are not portable interfaces:

- Hazard data and MYRIAD outputs: `/Users/ryanmc/Documents/NASA_JPL/Projects/NaturalHazards/NASA ROSES Disasters 2025-2027/data/`
- External development and grid/outage references: `/Users/ryanmc/Documents/Conferences/Jack_Eddy_Symposium_2022/dev`
- Transmission lines: `/Users/ryanmc/Documents/Conferences/Jack_Eddy_Symposium_2022/dev/physical_grid_data/U.S._Electric_Power_Transmission_Lines.geojson`
- Eagle-I 2024 outages: `/Users/ryanmc/Documents/Conferences/Jack_Eddy_Symposium_2022/dev/outage_data/EAGLE-I/eaglei_outages_2024.csv`
- NERC TADS data: `/Users/ryanmc/Documents/Conferences/Jack_Eddy_Symposium_2022/dev/NERC_TADS`
- Historical MYRIAD source: `/Users/ryanmc/Documents/Conferences/Jack_Eddy_Symposium_2022/dev/candidate_multihazards_data/myriad-hes.csv`
- Whisker Labs data: `/Users/ryanmc/Documents/NASA_JPL/Projects/NaturalHazards/NASA ROSES Disasters 2025-2027/data/Whisker_Labs_Data_March2026/`
- NOAA geoelectric cache: `/Users/ryanmc/Documents/NASA_JPL/Projects/NaturalHazards/NASA ROSES Disasters 2025-2027/data/space_weather/NOAA_geoE/`
- Eagle-I-only processed outputs (panel, thresholds, episodes, quiet periods): `/Users/ryanmc/Documents/Conferences/Jack_Eddy_Symposium_2022/dev/outage_data/EAGLE-I/processed/`
- Outputs aligning Eagle-I against GeoE (`GEOE_OUTPUT_DIR`): `/Users/ryanmc/Documents/NASA_JPL/Projects/NaturalHazards/NASA ROSES Disasters 2025-2027/data/space_weather/processed_data/`

Online interfaces include NOAA SWDI, NOAA SWPC, and anonymous/public AWS S3 access for MRMS and RTMA. Census/TIGER county geometry is also used in some workflows. Credentials, network availability, public bucket policies, and local cache contents affect reproducibility.

## Environment

The canonical project specification is the root `environment.yml`, whose default creation name is `nasa-grid-resilience` and whose packages target Python 3.10 and conda-forge. The user currently works locally in the separately named `spwxr_network_new` environment; the two names do not need to match. The specification is intentionally curated around the current terrestrial-weather, geospatial, notebook, and network-analysis workflows. Important packages include xarray, numpy, pandas, scipy, scikit-learn, dask, geopandas, shapely, pyproj, rasterio/rioxarray, netCDF4/h5py/cdflib, cfgrib/pygrib, boto3, matplotlib, folium, NetworkX, and Jupyter. `src/environment.yml` (`grid_resilience`, Python 3.9) and `data_processing/multi-haz.yml` (`multi-haz`, Python 3.10) remain older environment records and should not be silently treated as equivalent.

## Known Architectural Constraints

- Machine-specific absolute paths prevent a fresh clone from running without edits.
- Coordinate and time naming differs across source modules; normalize before merging.
- Large MRMS/RTMA periods can exceed memory and disk budgets; daily or chunked processing is the current practical pattern.
- Eagle-I county keys must be normalized as five-character strings before joining to Census/TIGER GEOIDs.
- Whisker timestamps and NOAA geoelectric time encodings require explicit timezone/epoch checks.
- The V1, V2, and V3 grids are not interchangeable. Eagle-I's V2 gridded products remain pending reprocessing on V3.
- Terrestrial-weather definitions and data products are still being revised. Treat the older full-period 2024-2025 catalogue as out of date and unvalidated; the June V3 experiment is a bounded test, not a release.
- The 2024-2025 wildfire, terrestrial-weather, and space-weather daily inventories were reported complete in the updated audit, but completeness does not validate field semantics, event definitions, or derived products.
- Legacy database output cleanup is needed. Inventory and label artifacts before archiving or deleting them; preserve provenance and dependencies, and do not remove source data as part of routine cleanup.

## Documentation Maintenance

Update this file when a data flow, interface, dependency, or ownership boundary becomes stable. Record the decision and its status in [decisions.md](decisions.md), and update [copilot.md](copilot.md) when the working conventions change. Treat notebook conclusions as provisional until their inputs, execution state, and validation are recorded.

