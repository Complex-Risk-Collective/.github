"""Render June experiment evidence from saved outputs, without reprocessing sources."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import geopandas as gpd
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.animation import FFMpegWriter
from matplotlib.colors import BoundaryNorm, LogNorm
from matplotlib.lines import Line2D
import numpy as np
import pandas as pd
import xarray as xr

from .june_hazard_experiment import HAZARDS, HOURS, REPO, VERSION


PANELS = [
    ('space_weather', 'GeoE |E|', 'mV/km', 'viridis', LogNorm(1, 1000)),
    ('wind', 'Wind gust', 'm/s', 'YlOrBr', plt.Normalize(0, 40)),
    ('precipitation', '1-hour precipitation', 'mm', 'Blues', plt.Normalize(0, 60)),
    ('heat', 'Mean 2 m temperature', 'C', 'coolwarm', plt.Normalize(-10, 45)),
    ('wildfire', 'Wildfire inventory', 'occurrence', 'Greens', plt.Normalize(0, 1)),
]


def state_boundaries():
    states = gpd.read_file(REPO / 'data/cb_2023_us_state_20m.geojson').to_crs('EPSG:5070')
    states = states.loc[~states.STUSPS.isin(['AK', 'HI', 'PR', 'VI', 'GU', 'MP', 'AS', 'UM'])].copy()
    return states


def map_axes(axes, states, dataset):
    xmin, ymin, xmax, ymax = states.total_bounds / 1000
    for axis in np.ravel(axes):
        axis.set_facecolor('#e4e6e5')
        states.boundary.scale(xfact=.001, yfact=.001, origin=(0, 0)).plot(ax=axis, color='#353b3a', linewidth=.35, zorder=4)
        axis.set_xlim(xmin-40, xmax+40)
        axis.set_ylim(ymin-40, ymax+40)
        axis.set_aspect('equal')
        axis.set_xticks([])
        axis.set_yticks([])


def contour_mask(axis, dataset, mask, color):
    if not mask.any():
        return None
    return axis.contour(dataset.x.values/1000, dataset.y.values/1000, mask.astype(float),
                        levels=[.5], colors=[color], linewidths=.9, zorder=5)


def hazard_figure(dataset, states):
    figure, axes = plt.subplots(1, 5, figsize=(24, 6))
    figure.subplots_adjust(left=.01, right=.99, top=.80, bottom=.16, wspace=.06)
    map_axes(axes, states, dataset)
    meshes = []
    for axis, (key, title, units, palette, norm) in zip(axes, PANELS):
        values = dataset[key].isel(time=0).values
        mesh = axis.pcolormesh(dataset.x.values/1000, dataset.y.values/1000,
                               np.ma.masked_invalid(values), shading='nearest', cmap=palette, norm=norm, zorder=1)
        figure.colorbar(mesh, ax=axis, orientation='horizontal', pad=.04, fraction=.045, label=units, extend='max' if key not in ['wildfire'] else 'neither')
        axis.set_title(title, fontsize=11)
        meshes.append(mesh)
    figure.legend(handles=[Line2D([0], [0], color='#e51730', label='Identified hazard boundary'),
                           Line2D([0], [0], color='#075dde', label='Cold boundary')],
                  loc='lower center', ncol=2, frameon=False, fontsize=10)
    title = figure.suptitle('', fontsize=14, y=.96)
    contours = []

    def update(position):
        for artist in contours:
            artist.remove()
        contours.clear()
        for axis, mesh, (key, name, units, palette, norm) in zip(axes, meshes, PANELS):
            values = dataset[key].isel(time=position).values
            mesh.set_array(np.ma.masked_invalid(values).ravel())
            mask = dataset[key+'_mask'].isel(time=position).values.astype(bool)
            artist = contour_mask(axis, dataset, mask, '#e51730')
            if artist is not None:
                contours.append(artist)
            suffix = ''
            if key == 'heat':
                cold = dataset.cold_mask.isel(time=position).values.astype(bool)
                artist = contour_mask(axis, dataset, cold, '#075dde')
                if artist is not None:
                    contours.append(artist)
                suffix = f'; cold {int(cold.sum())}'
            axis.set_title(f'{name}\n{int(mask.sum())} active cells{suffix}', fontsize=10)
        title.set_text(f'June 2024 | {HOURS[position]:%d %b %H:%M UTC} | V3 candidate hazard identification\n'
                       'GeoE support-screened; grey = unavailable. Fire = daily inventory footprint, not hourly progression.')
    return figure, update


def interaction_figure(dataset, states):
    figure, axes = plt.subplots(1, 2, figsize=(14, 6))
    figure.subplots_adjust(left=.02, right=.98, bottom=.13, top=.82, wspace=.12)
    map_axes(axes, states, dataset)
    palettes = [plt.get_cmap('YlOrRd', 4), plt.get_cmap('PuBuGn', 4)]
    norms = [BoundaryNorm(np.arange(1.5, 6.5), 4), BoundaryNorm(np.arange(.5, 5.5), 4)]
    meshes = []
    for axis, palette, norm, label in zip(axes, palettes, norms, ['Observed concurrent hazard families', 'Directional pair evidence count']):
        mesh = axis.pcolormesh(dataset.x.values/1000, dataset.y.values/1000,
                               np.ma.masked_all((dataset.sizes['y'], dataset.sizes['x'])),
                               shading='nearest', cmap=palette, norm=norm)
        figure.colorbar(mesh, ax=axis, orientation='horizontal', pad=.04, fraction=.045, label=label,
                        ticks=[2, 3, 4, 5] if len(meshes) == 0 else [1, 2, 3, 4], extend='max')
        meshes.append(mesh)
    title = figure.suptitle('', fontsize=13)

    def update(position):
        compound = dataset.compound_hazard_count.isel(time=position).values
        cascade = dataset.candidate_cascade_count.isel(time=position).values
        meshes[0].set_array(np.ma.masked_where(compound < 2, compound).ravel())
        meshes[1].set_array(np.ma.masked_where(cascade < 1, cascade).ravel())
        axes[0].set_title(f'Compounding indicator: concurrent shared-cell exposure\n{int((compound>=2).sum())} cells', fontsize=10)
        axes[1].set_title(f'Cascading indicator: ordered shared-cell candidates\n{int((cascade>0).sum())} cells; not causal attribution', fontsize=10)
        title.set_text(f'{HOURS[position]:%d %b %Y %H:%M UTC}\n'
                       'No spatial halo or fallback lag. Counts are observed lower bounds where coverage is incomplete.')
    return figure, update


def save_movie(path, figure, update, frames, fps=8):
    if path.exists():
        raise FileExistsError(path)
    writer = FFMpegWriter(fps=fps, codec='libx264', bitrate=3000,
                          extra_args=['-pix_fmt', 'yuv420p', '-movflags', '+faststart',
                                      '-vf', 'pad=ceil(iw/2)*2:ceil(ih/2)*2'])
    with writer.saving(figure, str(path), dpi=100):
        for position in range(frames):
            update(position)
            writer.grab_frame()
            if position % 120 == 0:
                print(f'{path.name}: frame {position}/{frames}', flush=True)


def matrices(dataset, edges, output):
    labels = ['GeoE', 'Wind', 'Precip', 'Heat', 'Cold', 'Fire']
    matrix_hours = np.zeros((6, 6), dtype=int)
    compound_pairs = np.zeros_like(matrix_hours)
    cascade_pairs = np.zeros_like(matrix_hours)
    for row, first in enumerate(HAZARDS):
        for column, second in enumerate(HAZARDS):
            if row != column:
                matrix_hours[row, column] = int(((dataset[first+'_mask'] > 0) & (dataset[second+'_mask'] > 0)).sum())
    for edge in edges.itertuples():
        row, column = HAZARDS.index(edge.source_hazard), HAZARDS.index(edge.target_hazard)
        if edge.relation == 'compound':
            compound_pairs[row, column] += 1
            compound_pairs[column, row] += 1
        else:
            cascade_pairs[row, column] += 1
    figure, axes = plt.subplots(1, 3, figsize=(17, 6))
    for axis, matrix, title, name in zip(axes, [matrix_hours, compound_pairs, cascade_pairs],
                                         ['Concurrent shared-cell hours', 'Compound event-pair counts', 'Candidate cascade event-pair counts\nrow leads column'],
                                         ['concurrent_cell_hours', 'compound_event_pairs', 'candidate_cascade_event_pairs']):
        maximum = max(int(matrix.max()), 1)
        image = axis.imshow(matrix, cmap='YlGnBu', norm=LogNorm(vmin=1, vmax=max(maximum, 2)))
        axis.set_xticks(range(6), labels, rotation=45, ha='right')
        axis.set_yticks(range(6), labels)
        axis.set_title(title, fontsize=11)
        for row in range(6):
            for column in range(6):
                axis.text(column, row, '-' if row == column else str(matrix[row, column]), ha='center', va='center',
                          fontsize=9, color='white' if matrix[row, column] > max(2, maximum**.6) else 'black')
        figure.colorbar(image, ax=axis, shrink=.65)
        pd.DataFrame(matrix, index=HAZARDS, columns=HAZARDS).to_csv(output / f'matrix_{name}.csv')
    figure.suptitle('June 2024 interactions: co-exposure and ordered candidates, not demonstrated causality\nFire timestamps have daily precision; heat/cold remain separate', fontsize=12)
    figure.tight_layout(rect=(0, 0, 1, .90))
    figure.savefig(output / 'interaction_matrices.png', dpi=160)
    plt.close(figure)


def diagnostic_plots(dataset, output):
    coverage = pd.read_csv(output / 'hourly_coverage_and_activity.csv', parse_dates=['time'])
    figure, axes = plt.subplots(3, 1, figsize=(15, 10), sharex=True)
    for hazard, rows in coverage.groupby('hazard'):
        axes[0].plot(rows.time, rows.active_cells, label=hazard, linewidth=.9)
        axes[1].plot(rows.time, rows.valid_cells, label=hazard, linewidth=.9)
    axes[0].set_ylabel('Active cells')
    axes[0].legend(ncol=6, fontsize=8)
    axes[1].set_ylabel('Usable cells')
    raw = dataset.space_weather_unscreened.max(('y', 'x')).values
    screened = dataset.space_weather.max(('y', 'x')).values
    axes[2].plot(HOURS, raw, label='Unscreened GeoE', color='#9b242c', linewidth=.8)
    axes[2].plot(HOURS, screened, label='Support-screened GeoE', color='#087d74', linewidth=.9)
    axes[2].set_yscale('log')
    axes[2].set_ylabel('Hourly max |E|\n(mV/km)')
    axes[2].legend()
    for axis in axes:
        axis.grid(alpha=.2)
    figure.suptitle('Coverage and source sensitivity: removed GeoE exposure is unknown, not zero')
    figure.tight_layout()
    figure.savefig(output / 'coverage_and_geoe_sensitivity.png', dpi=150)
    plt.close(figure)
    events = pd.read_csv(output / 'events.csv')
    figure, axes = plt.subplots(1, 2, figsize=(13, 5))
    groups = [events.loc[events.hazard.eq(hazard), 'duration_hours'].values for hazard in HAZARDS]
    axes[0].boxplot(groups, labels=HAZARDS, showfliers=True)
    axes[0].set_yscale('log')
    axes[0].tick_params(axis='x', labelrotation=35)
    axes[0].set_ylabel('Event span (hours)')
    comparison = pd.read_csv(output / 'link_sensitivity.csv')
    axes[1].bar(['Strict evidence', 'Permissive 24/48h'], comparison.largest_component_events, color=['#087d74', '#a84030'])
    axes[1].set_ylabel('Largest uncapped component (events)')
    figure.suptitle('Object-duration review and controlled linkage sensitivity on identical event objects')
    figure.tight_layout()
    figure.savefig(output / 'event_and_graph_diagnostics.png', dpi=150)
    plt.close(figure)


def write_report(dataset, output):
    events = pd.read_csv(output / 'events.csv')
    edges = pd.read_csv(output / 'pair_evidence.csv')
    sensitivity = pd.read_csv(output / 'definition_activity_sensitivity.csv')
    graph = pd.read_csv(output / 'link_sensitivity.csv')
    audit = pd.read_csv(output / 'geoe_support_audit.csv')
    waves = pd.read_csv(output / 'supplemental_wave_and_sustained_events.csv')
    rules = json.loads((output / 'definitions.json').read_text())
    manifest = json.loads((output / 'manifest.json').read_text())
    lines = ['# June 2024 V3 Multihazard Experiment', '',
             'A completed 720-hour candidate production experiment, not a validated hazard catalogue. Raw inputs and the legacy production pipeline were not modified.', '',
             '## Applied Definitions', '',
             '- Precipitation: V3 cell-maximum hourly QPE >= max(25 mm, June wet-hour p95); wet >=0.1 mm, >=20 supported wet reference hours. One-hour bursts retained; threshold reference is in-sample, not a climatology.',
             '- Gust: V3 cell maximum i10fg >=25.7 m/s, one-hour exceedances retained. Sustained >=17.5 m/s for >=6 consecutive analyses is a separate tag.',
             '- Heat/cold: V3 cell-mean t2m > local June p99 / <p1 of June 2024+2025 mean RTMA, >=3 consecutive hours. Reference thresholds interpolated only inside the legacy grid; no extrapolation into southern V3-only cells. Two years is a short reference, not mature climatology.',
             '- Heatwave/coldwave: daily maximum/minimum of cell-mean temperature beyond reference daily p95/p5 for >=3 days, all 24 daily hours required. Supplemental tags/events, not duplicate MH graph hazards.',
             '- GeoE: interpolated native-minute Ex/Ey magnitude >=100 mV/km for >=5 consecutive minutes; hourly detection also requires >=54 valid minutes. No component-wise max-before-magnitude artifact and no amplitude clipping.',
             '- GeoE support sensitivity: all interpolation vertices have reported observatory distance <=500 km, nobs >=80% of daily p90, no input-roster transition within +/-10 sampled minutes. These provisional gates may remove genuine hazards. Unknown legacy Quality codes are not interpreted as good/bad.',
             '- Wildfire: inventory events >=5 km2 final area, actual positive polygon-cell intersection; source IDs retained. Daily dates/final footprints repeated hourly are not hourly spread observations.',
             '- Weather objects: 8-neighbor hourly patches, one-to-one overlap tracking >=0.25 of smaller patch; branches recorded, no gap bridging, minimum one 50-km cell, no duration cap. Multi-day storm-system aggregation is not substituted for the burst catalogue.',
             '- Compound pairs: actual concurrent same-cell exposure. Candidate cascades: actual same-cell evidence within 3 hours for wind/precip and cold/wind, 6 hours for wind->fire and heat->fire, event intervals non-overlapping. Lag is measured between hourly sample labels; no unlisted-pair fallback and no space-weather cascade assertion.', '',
             '## Results', '', '| Hazard | Events | Longest Span (h) | Active Cell-Hours |', '| --- | ---: | ---: | ---: |']
    for hazard in HAZARDS:
        subset = events.loc[events.hazard.eq(hazard)]
        lines.append(f'| {hazard} | {len(subset)} | {int(subset.duration_hours.max()) if len(subset) else 0} | {int(dataset[hazard+"_mask"].sum())} |')
    lines += ['', f'Compound event pairs: {int(edges.relation.eq("compound").sum())}. Candidate directional pairs: {int(edges.relation.eq("candidate_cascade").sum())}.', '',
              '| Link Policy (Same Objects) | Edges | Largest Component | Share |', '| --- | ---: | ---: | ---: |']
    for row in graph.itertuples():
        lines.append(f'| {row.variant} | {row.n_edges} | {row.largest_component_events} | {row.largest_component_fraction:.2%} |')
    lines += ['', 'No group-span cap was used. This is a controlled link-policy comparison, not a reproduction of the legacy full-period catalogue; threshold effects and object-tracking sensitivity are exported separately.', '',
              '## Activity Sensitivity', '', '| Hazard | Comparator Cell-Hours | Candidate Cell-Hours |', '| --- | ---: | ---: |']
    for row in sensitivity.itertuples():
        lines.append(f'| {row.hazard} | {row.old_style_cell_hours} | {row.candidate_cell_hours} |')
    domain = int(dataset.conus_domain.sum())
    screened = int(((dataset.space_weather_valid > 0) & (dataset.conus_domain > 0)).sum())
    lines += ['', 'Weather comparators apply old-style percentiles to the same V3 June data with corrected persistence; GeoE comparator is the unscreened branch with the same 100 mV/km threshold.', '',
              '## Coverage and Scientific Limitations', '',
              f'- V3 contains all 720 June hours on {dataset.sizes["y"]} x {dataset.sizes["x"]} cells; {domain} cells have positive CONUS overlap.',
              f'- Support-screened GeoE usable cell-hours: {screened:,} / {720*domain:,} ({screened/(720*domain):.1%}). Reduced detections partly reflect lost support, not improved physical accuracy.',
              f'- CONUS hourly peak GeoE is {float(dataset.space_weather_unscreened.max()):.1f} mV/km unscreened and {float(dataset.space_weather.max()):.1f} mV/km screened. The largest value survives: these gates do not establish or solve the largest-pulse validity question.',
              f'- Native GeoE input has {43200-int(audit.minute_labels_present.sum())} absent/invalid minute labels across June. Roster guards are evaluated within daily files; cross-midnight changes are not flagged. Persistence is also broken at midnight (up to four minutes affected).',
              f'- Seasonal temperature reference covers {manifest["reference_valid_cells"]["heat"]}/{domain} domain cells. Southern cells without the old-grid reference remain unclassified, not non-extreme.',
              '- Legacy GeoE EMTF 2022.12 is used uniformly. Cleaned EMTF 2024.07 exists for only June 28-29 and is compared in geoe_cleaned_comparison.csv, never stitched into the month.',
              '- Observatory-distance metadata are a static proxy, not reconstructed time-varying magnetic support. Roster changes and distance do not establish that a pulse is spurious. The earlier July 8 source issue is outside this June run.',
              '- Fire-directed cascade candidates have daily timestamp uncertainty larger than their six-hour lag. Do not interpret them as resolved causal sequences.',
              '- Heat and cold are local relative anomalies, not automatically damaging heat/cold. No independent known-event truth is loaded, so no precision/recall or causal claims are made.',
              '- Many single-cell/short objects remain; stricter thresholds can fragment events. Review the longest objects and split/merge records before deciding fewer/larger/smaller is better.',
              '- Objects at June boundaries are explicitly censored. Compounding is hourly co-exposure, not necessarily native-time simultaneity; counts are lower bounds under incomplete support.', '',
              '## Artifacts', '',
              '- [Five-panel hazard movie](hazards_five_panel.mp4)',
              '- [Two-panel compounding/cascade-indicator movie](multihazards_two_panel.mp4)',
              '- [Interaction matrices](interaction_matrices.png)',
              '- [Coverage and GeoE sensitivity](coverage_and_geoe_sensitivity.png)',
              '- [Event and graph diagnostics](event_and_graph_diagnostics.png)',
              '- snapshots/ contains fixed-date and hazard-peak maps; events.csv and longest_events.csv contain boundary-review candidates.', '',
              '## Reproduce', '', '```bash',
              f'python -m data_processing.june_hazard_experiment --output output/production/{VERSION}_new_run',
              f'python -m data_processing.plot_june_hazard_experiment --output output/production/{VERSION}_new_run',
              '```', '', 'Definitions, source sizes/mtimes, code hash, temporal precision, reference limitations, masks, and labels are saved with the run. All numerical cutoffs are project sensitivity choices pending independent event validation.', '']
    (output / 'REPORT.md').write_text('\n'.join(lines))
    events.sort_values(['hazard', 'duration_hours'], ascending=[True, False]).groupby('hazard').head(10).to_csv(output / 'longest_events.csv', index=False)
    print(waves.groupby('hazard').size().to_string(), flush=True)


def run(output, movies=True):
    import imageio_ffmpeg
    plt.rcParams['animation.ffmpeg_path'] = imageio_ffmpeg.get_ffmpeg_exe()
    dataset = xr.open_dataset(output / 'june_hazards.nc').load()
    states = state_boundaries()
    snapshots = output / 'snapshots'
    snapshots.mkdir(exist_ok=True)
    figure, update = hazard_figure(dataset, states)
    positions = {0, 24*6+18, 24*11+18, 24*17+18, 24*22+18, 24*27+18, 719}
    for key in ['space_weather', 'wind', 'precipitation', 'heat', 'cold']:
        positions.add(int(dataset[key+'_mask'].sum(('y', 'x')).argmax()))
    for position in sorted(positions):
        update(position)
        figure.savefig(snapshots / f'hazards_{HOURS[position]:%Y%m%dT%H%M}.png', dpi=130)
    if movies:
        save_movie(output / 'hazards_five_panel.mp4', figure, update, 720)
    plt.close(figure)
    figure, update = interaction_figure(dataset, states)
    for key in ['compound_hazard_count', 'candidate_cascade_count']:
        position = int((dataset[key] >= (2 if key.startswith('compound') else 1)).sum(('y', 'x')).argmax())
        update(position)
        figure.savefig(snapshots / f'interactions_{key}_peak.png', dpi=140)
    if movies:
        save_movie(output / 'multihazards_two_panel.mp4', figure, update, 720)
    plt.close(figure)
    matrices(dataset, pd.read_csv(output / 'pair_evidence.csv'), output)
    diagnostic_plots(dataset, output)
    write_report(dataset, output)
    print(f'Rendered {output}', flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=REPO / 'output/production' / (VERSION+'_run02'))
    parser.add_argument('--no-movies', action='store_true')
    arguments = parser.parse_args()
    run(arguments.output, movies=not arguments.no_movies)