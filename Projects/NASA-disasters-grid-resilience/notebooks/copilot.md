
# Working Guide for Copilot

> **Original purpose of this file**
>
> This file should establish what the project is and how to work in it: its foundation, style guide, and the durable context Copilot should read at the start of new sessions.

## Project Foundation

This is the NASA Disasters 2025-2027 project *Enhancing Power Grid Resilience through Multi-Hazard Analyses and Dynamic Responses*. The work quantifies risk to the electric grid from compounding space weather, terrestrial weather, and wildfire hazards, then develops decision-support products with utility, regional, and national grid partners.

The implementation combines tested processing pipelines, graph-based power-grid analysis, xarray datasets, and notebook-led experiments. Multihazard database development, space-weather/grid-impact analysis, and Whisker Labs analyses are concurrent activities. Do not describe a candidate definition, scaffold, diagnostic, or notebook output as a validated operational result without evidence.

## Start-of-Session Routine

1. Read [architecture.md](architecture.md) for the current data flow and external dependencies.
2. Read [decisions.md](decisions.md) before changing a hazard definition, grid representation, input source, time aggregation, or validation approach.
3. Inspect the target notebook or module locally before proposing changes. Preserve the user's current notebook edits and outputs.
4. Check the actual input files, dates, coordinate names, execution state, and output paths. State uncertainty when a conclusion depends on retained notebook output.
5. Use the user's locally maintained `spwxr_network_new` conda environment when running Python or notebooks. The root `environment.yml` is the GitHub-facing reproducibility specification and defaults to an independent environment named `nasa-grid-resilience`; the names do not need to match. Treat `src/environment.yml` and `data_processing/multi-haz.yml` as older records, not interchangeable current environments.
6. Confirm the grid version for every input and derived product. Current analysis uses V3 (68 x 110); V1 (55 x 104) and V2 (67 x 107) are legacy. Do not infer the version from filenames. Eagle-I gridded products use V2 and need reprocessing before spatial combination with V3 hazards.

## Working Conventions

- Prefer small, reversible changes that match existing notebook and module patterns.
- Keep exploratory work in notebooks; move stable, reusable ingestion or transformation logic into `data_processing/` only when the interface is clear.
- Use canonical grid V3 (68 x 110, EPSG:5070, 50 km) for current spatial analysis. Record grid version, dimensions, and preferably coordinate fingerprint in every derived product and manifest.
- Normalize shared dimensions and coordinates before xarray merges. The intended common names are `time`, `y`, and `x`; inspect source metadata rather than assuming.
- Normalize Eagle-I county FIPS and Census/TIGER GEOID as strings, zero-padded to five characters, before merging.
- Treat timestamps as a scientific input. Check UTC versus local time, epoch decoding, daylight-saving transitions, and the time window used by each source.
- Avoid loading long MRMS/RTMA periods into memory at once. Prefer daily processing, chunking, or incremental outputs and report resource implications.
- When extracting descriptors or features via long loops over large dask-backed caches (GeoE now; extreme wind/temperature/precipitation later), use a checkpointed/resumable pattern that flushes partial results to disk at a fixed interval. A full pass can run for hours; assume interruption is the normal case, not the exception. Delete or rename the checkpoint file before changing subsample size, cap, or random seed -- resuming is implemented by counting already-written rows, not by validating that those rows match the current run's parameters, so a stale checkpoint will silently produce a mismatched file.
- Do not delete raw or cached data to make a workflow pass. Explain cleanup behavior when a processing function removes downloaded files.
- Use absolute external paths exactly as documented when working on this machine, but identify them as non-portable and do not invent replacements.
- Do not run long downloads, full-year generation, or expensive tuning sweeps without confirming the intended date range and input coverage.
- Treat the older full-period 2024-2025 MYRIAD catalogue as out of date and unvalidated. The June 2024 V3 run is a bounded candidate-definition test, not a validated replacement catalogue.
- Preserve source data. For legacy derived-output cleanup, inventory provenance and dependencies first; do not delete broad sets of outputs without an explicit retention decision.
- `hazard_explorer` is being developed on another GitHub branch and is not available here unless and until merged. Do not assume its files or interfaces exist in this branch.

## Analysis Standards

- Separate confirmed observations, provisional interpretations, and open design questions.
- For hazard thresholds, state the variable, temporal aggregation, spatial baseline, threshold rule, and reason for selection.
- When a descriptor set includes both threshold-independent summary statistics (e.g. max/p95/mean) and threshold-dependent statistics (e.g. duration-above-threshold, integrated exposure, active-area fraction), extract the threshold-independent ones once per window and sweep candidate thresholds cheaply afterward in pure numpy, rather than re-extracting from the cache for every candidate threshold.
- For network impacts, distinguish a hazard mask, a projection onto network elements, an impact observation, and a causal or predictive score. These are different objects.
- Validate joins and alignment with counts, date ranges, coordinate shapes, missingness, and a small visual or tabular spot check.
- Preserve provenance: cite the source file or URL, local path, date window, execution state, and output artifact where practical.
- Do not silently overwrite user work, broaden the scope, or “fix” unrelated notebook cells.

## Observable-Chain Analysis

Organize the emerging analysis around `Hazard -> Stress propagation -> Localized fault -> Outage / swell response -> Restoration`, while treating it as a hypothesis framework rather than an established causal chain.

- Use hazard-specific physical transforms before cross-hazard normalization: engineering exceedance for wind or shear, operational intensity thresholds for reflectivity or precipitation, FRP/proximity weighting for wildfire, and local quiet-time anomaly or exceedance for space weather.
- Use regional and seasonal conditioning where appropriate. A percentile or empirical-CDF rarity scale makes variables commensurate but does not by itself establish physical equivalence.
- Begin terrestrial-weather selection with mechanism groups such as wind, convection, precipitation/flooding, icing, and thermal stress. Control redundancy and retain variables that are stable across counties and bootstrap samples.
- Evaluate lag windows explicitly, including 0-15 minutes, 15-60 minutes, 1-3 hours, and 3-6 hours, rather than assuming one universal lead time.
- Use Whisker as a finer-grained stress proxy and Eagle-I as a coarser disruption proxy, but account for common hazard forcing before interpreting their relationship as propagation.
- Prefer county-by-15-minute panels for the primary statistical work. Include event phase, network neighbors, rolling-baseline residuals, and data-quality fields.
- Keep models stratified by hazard type, county or topology, and ramp-up, peak, and recovery phase when aggregation would otherwise swamp the signal.
- Validate with leave-county-out or leave-region-out tests, time-shuffled permutation baselines, confidence intervals, and sensitivity to temporal, spatial, and binning windows.
- Treat a near-miss as an event that may include substantial disruption but not a large-scale collapse of the grid, or as an observable approach toward a critical transition followed by return to a normal-operation basin of attraction. This is a dataset-independent scientific hypothesis; do not define it using one dataset alone.
- Treat swell as a possible phase marker with multiple processes, including automatic actions and restoration, not as a single-process label.
- Do not claim that Whisker-to-Eagle-I co-movement proves distribution-to-transmission propagation. Common weather forcing is an alternative explanation that must be tested.

## Information Inventory

When proposing a risk surface for voltage/frequency instability, outage, islanding, cascades, or restoration, first classify the outcome as directly observed, quantitatively modeled from proxies, qualitatively characterized, or fundamentally unobserved. Record which dataset supports the classification and what additional data would change it.

## Current Boundaries

Grid V3 is the current canonical spatial basis; Eagle-I gridded products remain on V2 pending reprocessing. Terrestrial-weather hazard definitions and derived data continue to evolve. The older 2024-2025 multihazard catalogue is out of date and unvalidated; the June V3 experiment is a bounded test. Whisker analyses remain active in parallel. See [architecture.md](architecture.md), [decisions.md](decisions.md), and [multihazard_database_plan.md](multihazard_database_plan.md) for current state and task details.

## Natural Breakpoints

When a design decision is reached, a problem is diagnosed, or a direction is chosen, summarize the result in the conversation and propose an entry for [decisions.md](decisions.md). Update [architecture.md](architecture.md) when the change affects the system structure or data flow. Update this guide only when the durable working rules change.





