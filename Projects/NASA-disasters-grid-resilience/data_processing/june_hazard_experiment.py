"""Bounded, versioned June hazard-definition experiment; source data stay untouched."""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import warnings
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import pyproj
import xarray as xr
from scipy import ndimage
from scipy.interpolate import RegularGridInterpolator
from scipy.spatial import Delaunay, cKDTree
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from shapely.geometry import box

from .geoe_data import _decode_daily_time


ROOT = Path('/Users/ryanmc/Documents/NASA_JPL/Projects/NaturalHazards/NASA ROSES Disasters 2025-2027/data')
REPO = Path(__file__).resolve().parents[1]
PRECIP = 'MultiSensor_QPE_01H_Pass2_00.00'
HOURS = pd.date_range('2024-06-01', '2024-06-30 23:00', freq='h')
VERSION = 'june2024_v3_empirical_20261201'
HAZARDS = ['space_weather', 'wind', 'precipitation', 'heat', 'cold', 'wildfire']
RULES = {
    'version': VERSION,
    'status': 'Empirical candidate definitions, not independently validated production standards',
    'support_fraction': 0.8,
    'precipitation': {'variable': PRECIP, 'cell_statistic': 'max', 'wet_hour_mm': 0.1,
                      'wet_percentile': 95, 'absolute_floor_mm': 25, 'minimum_reference_wet_hours': 20,
                      'reference': 'V3 June 2024; in-sample wet-hour sensitivity, not climatology',
                      'minimum_hours': 1},
    'wind': {'variable': 'i10fg', 'cell_statistic': 'max', 'threshold_m_s': 25.7,
             'minimum_hours': 1, 'sustained_tag_m_s': 17.5, 'sustained_tag_hours': 6},
    'temperature': {'variable': 't2m', 'cell_statistic': 'mean', 'heat_percentile': 99,
                    'cold_percentile': 1, 'minimum_hours': 3,
                    'reference': 'Legacy mean RTMA June 2024 + June 2025; short two-year reference, not mature climatology; bilinear interpolation inside old grid only',
                    'heatwave_daily_max_percentile': 95, 'coldwave_daily_min_percentile': 5,
                    'wave_minimum_days': 3, 'minimum_daily_hours': 24},
    'space_weather': {'threshold_mV_km': 100, 'minimum_native_minutes': 5,
                      'hourly_minimum_minute_fraction': 0.9,
                      'screened_branch': {'maximum_observatory_distance_km': 500,
                                          'minimum_nobs_fraction_of_daily_p90': 0.8,
                                          'roster_transition_guard_minutes': 10},
                      'caveat': 'Distance/roster gates are support sensitivities, not proof of artifact. Unknown legacy Quality codes are not used to reject data. No amplitude clipping.',
                      'model': 'Uniform legacy EMTF 2022.12 month; cleaned 2024.07 compared separately on available days'},
    'wildfire': {'source': 'wildfire/fire_events.gpkg events layer', 'minimum_final_area_km2': 5,
                 'mapping': 'polygon/cell positive-area intersection on V3 grid; preserve inventory IDs',
                 'temporal_support': 'daily start/end dates repeated hourly; final footprint, not hourly fire progression'},
    'objects': {'spatial_connectivity': 8, 'tracking': 'one-to-one maximum overlap, minimum intersection/minimum-object-area 0.25',
                'gap_bridging': False, 'minimum_cells': 1, 'duration_cap': None,
                'caveat': 'splits/merges recorded; no automatic union of all branches; single-cell detections retained at 50 km'},
    'compound': 'different physical hazard families active in the same cell in the same UTC hour',
    'candidate_cascade_lags_hours': {'wind->precipitation': 3, 'precipitation->wind': 3,
                                     'wind->wildfire': 6, 'heat->wildfire': 6,
                                     'cold->wind': 3, 'wind->cold': 3},
    'cascade_caveat': 'End-to-start ordered, non-overlapping events with actual same-cell evidence within lag; no fallback or space-weather causal edge. Fire dates too coarse: fire-directed pairs flagged daily-time-uncertain.',
    'causality': 'Neither compound co-exposure nor candidate cascade establishes physical interaction or causality',
}


def log(message):
    print(message, flush=True)


def retain_runs(mask, minimum_steps):
    flags = np.asarray(mask, dtype=bool)
    if minimum_steps <= 1:
        return flags.copy()
    if minimum_steps > len(flags):
        return np.zeros_like(flags)
    hits = np.zeros_like(flags, dtype=np.int16)
    for offset in range(minimum_steps):
        hits[offset:] += flags[:len(flags) - offset]
    ends = hits >= minimum_steps
    result = np.zeros_like(flags)
    for offset in range(minimum_steps):
        if offset:
            result[:-offset] |= ends[offset:]
        else:
            result |= ends
    return result


def spatial_objects(mask):
    return ndimage.label(np.asarray(mask, dtype=bool), np.ones((3, 3), dtype=bool))


def shared_cell_gap(first_mask, second_mask, maximum_hours):
    first = np.asarray(first_mask, dtype=bool)
    second = np.asarray(second_mask, dtype=bool)
    for gap in range(1, maximum_hours + 1):
        if np.any(first[:-gap] & second[gap:]):
            return gap
    return None


def load_weather():
    folder = ROOT / 'terrestrial_weather/V3/daily'
    parts = []
    paths = []
    for day in pd.date_range('2024-06-01', '2024-06-30'):
        path = folder / f'weather_CONUS_{day:%Y%m%d}.nc'
        with xr.open_dataset(path) as raw:
            names = [PRECIP, PRECIP + '_valid_frac', 'i10fg', 't2m', 'rtma_valid_frac', 'lat', 'lon']
            part = raw[names].load()
            for name in [PRECIP, 'i10fg', 't2m']:
                if part[name].attrs.get('cell_statistic') != ('mean' if name == 't2m' else 'max'):
                    raise ValueError(f'Unexpected cell statistic for {name} in {path}')
            parts.append(part)
            paths.append(path)
    for part in parts[1:]:
        for coordinate in ['x', 'y']:
            np.testing.assert_array_equal(part[coordinate], parts[0][coordinate])
    dataset = xr.concat(parts, dim='time', data_vars='minimal', coords='minimal', compat='equals').sortby('time')
    np.testing.assert_array_equal(dataset.time.values, HOURS.values)
    return dataset, paths


def grid_cells(dataset):
    return gpd.GeoDataFrame({'cell': np.arange(dataset.sizes['x'] * dataset.sizes['y'])},
                            geometry=[box(xx - 25000, yy - 25000, xx + 25000, yy + 25000)
                                      for yy in dataset.y.values for xx in dataset.x.values], crs='EPSG:5070')


def conus_mask(dataset):
    states = gpd.read_file(REPO / 'data/cb_2023_us_state_20m.geojson').to_crs('EPSG:5070')
    states = states.loc[~states.STUSPS.isin(['AK', 'HI', 'PR', 'VI', 'GU', 'MP', 'AS', 'UM'])]
    outline = states.geometry.unary_union
    cells = grid_cells(dataset)
    selected = cells.intersects(outline).to_numpy()
    for position in np.flatnonzero(selected):
        selected[position] = cells.geometry.iloc[position].intersection(outline).area > 0
    return selected.reshape(dataset.sizes['y'], dataset.sizes['x'])


def temperature_reference(dataset):
    pieces, paths = [], []
    for year in [2024, 2025]:
        for day in pd.date_range(f'{year}-06-01', f'{year}-06-30'):
            path = ROOT / 'terrestrial_weather' / f'weather_CONUS_{day:%Y%m%d}.nc'
            with xr.open_dataset(path) as raw:
                field = raw.t2m.transpose('time', 'y', 'x').load()
                if pieces:
                    np.testing.assert_array_equal(field.x, pieces[0].x)
                    np.testing.assert_array_equal(field.y, pieces[0].y)
                pieces.append(field)
                paths.append(path)
    reference = xr.concat(pieces, dim='time').values.astype('float32')
    reference[(reference < 180) | (reference > 340)] = np.nan
    old_y, old_x = pieces[0].y.values, pieces[0].x.values
    yy, xx = np.meshgrid(dataset.y.values, dataset.x.values, indexing='ij')
    points = np.column_stack([yy.ravel(), xx.ravel()])
    mapped = {}
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        daily = reference.reshape(60, 24, len(old_y), len(old_x))
        for key, values, percentile in [
            ('heat', reference, 99), ('cold', reference, 1),
            ('heatwave', np.max(daily, axis=1), 95), ('coldwave', np.min(daily, axis=1), 5),
        ]:
            threshold = np.nanpercentile(values, percentile, axis=0)
            threshold[np.isfinite(values).mean(axis=0) < .9] = np.nan
            mapped[key] = RegularGridInterpolator((old_y, old_x), threshold, bounds_error=False, fill_value=np.nan)(points).reshape(yy.shape)
    return mapped, paths


def interpolation_geometry(raw, dataset):
    lat, lon = raw.latitude.values.astype(float), raw.longitude.values.astype(float)
    lon = (lon + 180) % 360 - 180
    finite = np.isfinite(lat) & np.isfinite(lon) & (abs(lat) <= 90) & (abs(lon) <= 180)
    indices = np.flatnonzero(finite)
    source = np.column_stack([lon[finite], lat[finite]])
    target = np.column_stack([dataset.lon.values.ravel(), dataset.lat.values.ravel()])
    triangulation = Delaunay(source)
    simplex = triangulation.find_simplex(target)
    inside = simplex >= 0
    transform = triangulation.transform[simplex[inside]]
    delta = target[inside] - transform[:, 2]
    barycentric = np.einsum('ijk,ik->ij', transform[:, :2], delta)
    weights = np.column_stack([barycentric, 1 - barycentric.sum(axis=1)])
    vertices = indices[triangulation.simplices[simplex[inside]]]
    return inside, vertices, weights


def roster_transition_mask(values, radius=10):
    rows = np.asarray(values)
    changed = np.zeros(len(rows), dtype=bool)
    if rows.ndim == 1:
        changed[1:] = rows[1:] != rows[:-1]
    else:
        changed[1:] = np.any(rows[1:] != rows[:-1], axis=tuple(range(1, rows.ndim)))
    return ndimage.binary_dilation(changed, structure=np.ones(2 * radius + 1, dtype=bool))


def process_geoe_day(path, dataset, geometry):
    with xr.open_dataset(path, decode_times=False) as raw:
        decoded = _decode_daily_time(raw, path)
        if decoded is None:
            raise ValueError(f'Cannot decode {path}')
        day = pd.Timestamp(decoded.time.values[0]).normalize()
        minute_index = pd.date_range(day, periods=1440, freq='min')
        observed_minutes = pd.DatetimeIndex(decoded.time.values).floor('min')
        if observed_minutes.has_duplicates:
            raise ValueError(f'Duplicate GeoE minute in {path}')
        positions = minute_index.get_indexer(observed_minutes)
        if np.any(positions < 0):
            raise ValueError(f'Out-of-day GeoE timestamps in {path}')
        inside, vertices, weights = geometry
        components = []
        for name in ['Ex', 'Ey']:
            values = decoded[name].values.astype('float32')
            values[~np.isfinite(values) | (abs(values) > 1e20)] = np.nan
            components.append(np.einsum('tcv,cv->tc', values[:, vertices], weights).astype('float32'))
        magnitude = np.hypot(*components)
        minute_values = np.full((1440, len(inside)), np.nan, dtype='float32')
        minute_values[np.ix_(positions, np.flatnonzero(inside))] = magnitude
        distance = decoded.distance.values.astype(float)
        if distance.ndim == 1:
            distance_support = np.all(np.isfinite(distance[vertices]) & (distance[vertices] <= 500), axis=1)
        else:
            distance_support = np.all(np.isfinite(distance[:, vertices]) & (distance[:, vertices] <= 500), axis=2)
        nobs = decoded.nobs.values.astype(float)
        roster_bad = roster_transition_mask(decoded.obslist.values)
        time_support = np.isfinite(nobs) & (nobs >= .8 * np.nanpercentile(nobs, 90)) & ~roster_bad
        support = np.zeros_like(minute_values, dtype=bool)
        support[np.ix_(positions, np.flatnonzero(inside))] = time_support[:, None] & distance_support
        screened = np.where(support, minute_values, np.nan)
        output = {}
        for key, values in [('raw', minute_values), ('screened', screened)]:
            finite = np.isfinite(values)
            valid_hours = finite.reshape(24, 60, -1).mean(axis=1) >= .9
            active = retain_runs(finite & (values >= 100), 5)
            hourly_active = active.reshape(24, 60, -1).any(axis=1) & valid_hours
            with warnings.catch_warnings():
                warnings.simplefilter('ignore', RuntimeWarning)
                maximum = np.nanmax(values.reshape(24, 60, -1), axis=1)
            maximum[~valid_hours] = np.nan
            output[key] = (maximum, hourly_active, valid_hours)
        quality = decoded.Quality.values
        record = dict(day=str(day.date()), model=raw.attrs.get('MODEL_VERSION'), source=str(path),
                      minute_labels_present=len(positions), input_roster_transition_guard_minutes=int(roster_bad.sum()),
                      minimum_nobs=float(np.nanmin(nobs)), maximum_nobs=float(np.nanmax(nobs)),
                      raw_max_mV_km=float(np.nanmax(minute_values)), screened_max_mV_km=float(np.nanmax(screened)) if np.isfinite(screened).any() else None,
                      raw_active_cell_hours=int(output['raw'][1].sum()), screened_active_cell_hours=int(output['screened'][1].sum()),
                      raw_valid_cell_hours=int(output['raw'][2].sum()), screened_valid_cell_hours=int(output['screened'][2].sum()),
                      quality_units=raw.Quality.attrs.get('units', raw.Quality.attrs.get('UNITS')),
                      quality_min=float(np.nanmin(quality)), quality_max=float(np.nanmax(quality)))
    return output, record


def load_geoe(dataset, output_dir):
    root = ROOT / 'space_weather/NOAA_geoE'
    fields = {key: [] for key in ['raw', 'screened']}
    active = {key: [] for key in fields}
    valid = {key: [] for key in fields}
    audit, comparisons, paths = [], [], []
    geometry = None
    source_coordinates = None
    for day in pd.date_range('2024-06-01', '2024-06-30'):
        path = root / f'{day:%Y%m%d}-empirical-EMTF-2022.12-2022.12.nc'
        with xr.open_dataset(path, decode_times=False) as raw:
            coordinates = np.column_stack([raw.latitude.values, raw.longitude.values])
            if geometry is None:
                geometry = interpolation_geometry(raw, dataset)
                source_coordinates = coordinates
            else:
                np.testing.assert_array_equal(coordinates, source_coordinates)
        result, record = process_geoe_day(path, dataset, geometry)
        for key in fields:
            fields[key].append(result[key][0])
            active[key].append(result[key][1])
            valid[key].append(result[key][2])
        audit.append(record)
        paths.append(path)
        cleaned_paths = sorted((root / '2024-2025').glob(f'*{day:%Y%m%d}*.nc'))
        for cleaned_path in cleaned_paths:
            with xr.open_dataset(cleaned_path, decode_times=False) as raw:
                clean_geometry = interpolation_geometry(raw, dataset)
            clean_result, clean_record = process_geoe_day(cleaned_path, dataset, clean_geometry)
            pairs = np.isfinite(result['raw'][0]) & np.isfinite(clean_result['raw'][0])
            clean_record['matched_cell_hours'] = int(pairs.sum())
            clean_record['matched_median_absolute_difference_mV_km'] = float(np.median(abs(result['raw'][0][pairs] - clean_result['raw'][0][pairs]))) if pairs.any() else None
            comparisons.append(clean_record)
            paths.append(cleaned_path)
        log(f'GeoE {day:%Y-%m-%d}: raw/screened active cell-hours {record["raw_active_cell_hours"]}/{record["screened_active_cell_hours"]}')
    shape = (720, dataset.sizes['y'], dataset.sizes['x'])
    pd.DataFrame(audit).to_csv(output_dir / 'geoe_support_audit.csv', index=False)
    pd.DataFrame(comparisons).to_csv(output_dir / 'geoe_cleaned_comparison.csv', index=False)
    return ({key: np.concatenate(value).reshape(shape) for key, value in fields.items()},
            {key: np.concatenate(value).reshape(shape) for key, value in active.items()},
            {key: np.concatenate(value).reshape(shape) for key, value in valid.items()}, paths)


def track_objects(mask, hazard, minimum_overlap=.25):
    labels = np.zeros(np.shape(mask), dtype='int32')
    previous = np.zeros(np.shape(mask)[1:], dtype='int32')
    next_id = 1
    transitions = []
    for hour, frame in enumerate(mask):
        local, count = spatial_objects(frame)
        sizes = np.bincount(local.ravel())
        previous_sizes = np.bincount(previous.ravel(), minlength=next_id)
        candidates = []
        overlap = (previous > 0) & (local > 0)
        if overlap.any():
            codes, intersections = np.unique(previous[overlap].astype('int64') * (count + 1) + local[overlap], return_counts=True)
            for code, intersection in zip(codes, intersections):
                old_id, local_id = divmod(int(code), count + 1)
                fraction = intersection / min(previous_sizes[old_id], sizes[local_id])
                if fraction >= minimum_overlap:
                    candidates.append((fraction, int(intersection), old_id, local_id))
        mapping = np.zeros(count + 1, dtype='int32')
        used = set()
        for fraction, intersection, old_id, local_id in sorted(candidates, reverse=True):
            accepted = old_id not in used and mapping[local_id] == 0
            transitions.append(dict(hazard=hazard, hour=hour, previous_id=old_id,
                                    local_object=local_id, overlap_fraction=fraction, continued=accepted))
            if accepted:
                mapping[local_id] = old_id
                used.add(old_id)
        for local_id in range(1, count + 1):
            if mapping[local_id] == 0:
                mapping[local_id] = next_id
                next_id += 1
        previous = mapping[local]
        labels[hour] = previous
    return labels, transitions


def inventory_fires(dataset):
    path = ROOT / 'wildfire/fire_events.gpkg'
    frame = gpd.read_file(path, layer='events')
    frame['start_date'] = pd.to_datetime(frame.start_date)
    frame['end_date'] = pd.to_datetime(frame.end_date)
    frame = frame.loc[(frame.final_area_km2 >= 5) & (frame.start_date <= HOURS[-1]) & (frame.end_date >= HOURS[0])].to_crs('EPSG:5070').copy()
    xvalues, yvalues = dataset.x.values, dataset.y.values
    cells = grid_cells(dataset)
    masks, records = {}, []
    for _, event in frame.iterrows():
        candidate = np.flatnonzero(cells.intersects(event.geometry).to_numpy())
        indices = np.array([position for position in candidate if cells.geometry.iloc[position].intersection(event.geometry).area > 0], dtype=int)
        mask = np.zeros((720, len(yvalues), len(xvalues)), dtype=bool)
        hours = np.flatnonzero((HOURS >= event.start_date.normalize()) & (HOURS < event.end_date.normalize() + pd.Timedelta(days=1)))
        mask.reshape(720, -1)[np.ix_(hours, indices)] = True
        if mask.any():
            identifier = f'wildfire_{event.event_id}'
            masks[identifier] = mask
            records.append(dict(event_id=identifier, inventory_event_id=str(event.event_id), final_area_km2=float(event.final_area_km2),
                                start_date=str(event.start_date), end_date=str(event.end_date), mapped_cells=len(indices),
                                temporal_precision='day', spatial_precision='final inventory footprint'))
    return masks, pd.DataFrame(records), path


def summarize_labels(labels, hazard, values):
    records, objects = [], {}
    for local_id, slices in enumerate(ndimage.find_objects(labels), 1):
        if slices is None:
            continue
        local_mask = labels[slices] == local_id
        hour_positions = np.flatnonzero(local_mask.any(axis=(1, 2))) + slices[0].start
        footprint = local_mask.any(axis=0)
        identifier = f'{hazard}_{local_id:05d}'
        samples = values[slices][local_mask]
        record = dict(event_id=identifier, hazard=hazard, first_hour=int(hour_positions[0]), last_hour=int(hour_positions[-1]),
                      start_time=HOURS[hour_positions[0]].isoformat(), end_time_exclusive=(HOURS[hour_positions[-1]] + pd.Timedelta(hours=1)).isoformat(),
                      duration_hours=int(hour_positions[-1] - hour_positions[0] + 1), active_cell_hours=int(local_mask.sum()),
                      footprint_cells=int(footprint.sum()), footprint_km2=int(footprint.sum()) * 2500,
                      peak_active_cells=int(local_mask.sum(axis=(1, 2)).max()), peak_intensity=float(np.nanmax(samples)),
                      start_censored=bool(hour_positions[0] == 0), end_censored=bool(hour_positions[-1] == 719), temporal_precision='hour')
        records.append(record)
        objects[identifier] = (slices, local_mask)
    return records, objects


def compare_objects(first, second, relation, lag):
    slices_a, mask_a = first
    slices_b, mask_b = second
    ystart, ystop = max(slices_a[1].start, slices_b[1].start), min(slices_a[1].stop, slices_b[1].stop)
    xstart, xstop = max(slices_a[2].start, slices_b[2].start), min(slices_a[2].stop, slices_b[2].stop)
    if ystart >= ystop or xstart >= xstop:
        return 0, None, None
    spatial_a = mask_a[:, ystart-slices_a[1].start:ystop-slices_a[1].start, xstart-slices_a[2].start:xstop-slices_a[2].start]
    spatial_b = mask_b[:, ystart-slices_b[1].start:ystop-slices_b[1].start, xstart-slices_b[2].start:xstop-slices_b[2].start]
    start, stop = min(slices_a[0].start, slices_b[0].start), max(slices_a[0].stop, slices_b[0].stop)
    array_a = np.zeros((stop-start, ystop-ystart, xstop-xstart), dtype=bool)
    array_b = array_a.copy()
    array_a[slices_a[0].start-start:slices_a[0].stop-start] = spatial_a
    array_b[slices_b[0].start-start:slices_b[0].stop-start] = spatial_b
    evidence = np.zeros_like(array_a)
    actual_gap = 0
    if relation == 'compound':
        evidence = array_a & array_b
    else:
        actual_gap = None
        for offset in range(1, lag + 1):
            if offset >= len(array_a):
                continue
            hits = array_a[:-offset] & array_b[offset:]
            evidence[offset:] |= hits
            if hits.any() and actual_gap is None:
                actual_gap = offset
    return int(evidence.sum()), actual_gap, (start, ystart, xstart, evidence)


def link_events(events, objects, strict=True):
    edges = []
    for first, second in itertools.combinations(events.to_dict('records'), 2):
        if first['hazard'] == second['hazard']:
            continue
        if max(first['first_hour'], second['first_hour']) <= min(first['last_hour'], second['last_hour']):
            relation, lag, source, target = 'compound', 0, first, second
        else:
            source, target = (first, second) if first['last_hour'] < second['first_hour'] else (second, first)
            key = source['hazard'] + '->' + target['hazard']
            lag = RULES['candidate_cascade_lags_hours'].get(key, 0) if strict else (24 if 'space_weather' in key else 48)
            if not lag or target['first_hour'] - source['last_hour'] > lag:
                continue
            relation = 'candidate_cascade'
        if strict:
            count, gap, _ = compare_objects(objects[source['event_id']], objects[target['event_id']], relation, lag)
        else:
            slices_a, mask_a = objects[source['event_id']]
            slices_b, mask_b = objects[target['event_id']]
            lower_y, upper_y = max(slices_a[1].start, slices_b[1].start), min(slices_a[1].stop, slices_b[1].stop)
            lower_x, upper_x = max(slices_a[2].start, slices_b[2].start), min(slices_a[2].stop, slices_b[2].stop)
            if lower_y >= upper_y or lower_x >= upper_x:
                continue
            footprint_a = mask_a.any(axis=0)[lower_y-slices_a[1].start:upper_y-slices_a[1].start, lower_x-slices_a[2].start:upper_x-slices_a[2].start]
            footprint_b = mask_b.any(axis=0)[lower_y-slices_b[1].start:upper_y-slices_b[1].start, lower_x-slices_b[2].start:upper_x-slices_b[2].start]
            count, gap = int((footprint_a & footprint_b).sum()), max(0, target['first_hour']-source['last_hour'])
        if count:
            edges.append(dict(source=source['event_id'], target=target['event_id'], source_hazard=source['hazard'], target_hazard=target['hazard'],
                              relation=relation, maximum_lag_hours=lag, minimum_shared_cell_lag_hours=gap,
                              evidence_cell_hours=count if strict else None, cumulative_shared_cells=count if not strict else None,
                              temporal_uncertainty='daily wildfire dates' if 'wildfire' in [source['hazard'], target['hazard']] else 'hourly weather; native-minute GeoE summarized hourly',
                              causal_status='not established'))
    return pd.DataFrame(edges, columns=['source', 'target', 'source_hazard', 'target_hazard', 'relation', 'maximum_lag_hours', 'minimum_shared_cell_lag_hours', 'evidence_cell_hours', 'cumulative_shared_cells', 'temporal_uncertainty', 'causal_status'])


def graph_diagnostics(events, edges, label):
    lookup = {identifier: position for position, identifier in enumerate(events.event_id)}
    source = [lookup[value] for value in edges.source]
    target = [lookup[value] for value in edges.target]
    graph = coo_matrix((np.ones(len(source)), (source, target)), shape=(len(events), len(events))).tocsr()
    count, membership = connected_components(graph, directed=False)
    sizes = np.bincount(membership)
    rows = []
    for component in range(count):
        subset = events.iloc[np.flatnonzero(membership == component)]
        members = set(subset.event_id)
        internal = edges.loc[edges.source.isin(members) & edges.target.isin(members)]
        rows.append(dict(component=component, n_events=len(subset), n_hazards=subset.hazard.nunique(),
                         span_hours=int(subset.last_hour.max()-subset.first_hour.min()+1), n_edges=len(internal),
                         direct_link_density=2*len(internal)/(len(subset)*(len(subset)-1)) if len(subset)>1 else 0))
    return dict(variant=label, n_events=len(events), n_edges=len(edges), n_components=count,
                largest_component_events=int(sizes.max()) if len(sizes) else 0,
                largest_component_fraction=float(sizes.max()/len(events)) if len(events) else 0), pd.DataFrame(rows), membership


def make_masks(dataset, thresholds, geoe_active, output_dir):
    support = np.asarray(dataset.rtma_valid_frac.values) >= .8
    temperature = dataset.t2m.values
    precip = np.where(dataset[PRECIP + '_valid_frac'].values >= .8, dataset[PRECIP].values, np.nan)
    wind = np.where(support, dataset.i10fg.values, np.nan)
    temperature = np.where(support & (temperature >= 180) & (temperature <= 340), temperature, np.nan)
    wet = np.where(precip >= .1, precip, np.nan)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        wet_threshold = np.nanpercentile(wet, 95, axis=0)
    wet_threshold[np.isfinite(wet).sum(axis=0) < 20] = np.nan
    threshold = np.maximum(25, wet_threshold)
    masks = {'space_weather': geoe_active['screened'], 'wind': wind >= 25.7,
             'precipitation': precip >= threshold,
             'heat': retain_runs(temperature > thresholds['heat'], 3),
             'cold': retain_runs(temperature < thresholds['cold'], 3)}
    supplemental = {'wind_sustained': retain_runs(wind >= 17.5, 6)}
    daily = temperature.reshape(30, 24, dataset.sizes['y'], dataset.sizes['x'])
    for key, operation, direction in [('heatwave', np.max, np.greater), ('coldwave', np.min, np.less)]:
        daily_value = operation(daily, axis=1)
        supplemental[key] = np.repeat(retain_runs(direction(daily_value, thresholds[key]), 3), 24, axis=0)
    threshold_dataset = xr.Dataset({key: (('y', 'x'), value) for key, value in dict(thresholds, precipitation=threshold, wet_reference_count=np.isfinite(wet).sum(axis=0)).items()}, coords={'x': dataset.x, 'y': dataset.y}, attrs={'reference_caveat': RULES['temperature']['reference']})
    threshold_dataset.to_netcdf(output_dir / 'thresholds.nc')
    return masks, supplemental, {'wind': wind, 'precipitation': precip, 'heat': temperature-273.15, 'cold': temperature-273.15}, threshold_dataset


def run(output_dir):
    output_dir.mkdir(parents=True, exist_ok=False)
    (output_dir / 'definitions.json').write_text(json.dumps(RULES, indent=2))
    log(json.dumps(RULES, indent=2))
    dataset, paths = load_weather()
    domain = conus_mask(dataset)
    for name in [PRECIP, PRECIP+'_valid_frac', 't2m', 'i10fg', 'rtma_valid_frac']:
        dataset[name] = dataset[name].where(xr.DataArray(domain, dims=('y', 'x')))
    thresholds, references = temperature_reference(dataset)
    for key in thresholds:
        thresholds[key][~domain] = np.nan
    log('V3 June loaded; short-reference seasonal temperature thresholds computed')
    geoe_fields, geoe_active, geoe_valid, geoe_paths = load_geoe(dataset, output_dir)
    for key in geoe_fields:
        geoe_fields[key][:, ~domain] = np.nan
        geoe_active[key] &= domain
        geoe_valid[key] &= domain
    masks, supplemental, fields, threshold_dataset = make_masks(dataset, thresholds, geoe_active, output_dir)
    fields['space_weather'] = geoe_fields['screened']
    fire_masks, fires, fire_path = inventory_fires(dataset)
    fires.to_csv(output_dir / 'wildfire_inventory.csv', index=False)
    masks['wildfire'] = np.logical_or.reduce(list(fire_masks.values())) if fire_masks else np.zeros_like(masks['wind'])
    fields['wildfire'] = masks['wildfire'].astype('float32')
    fields['wildfire'][:, ~domain] = np.nan
    sensitivity = []
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        baseline_masks = {
            'precipitation': fields['precipitation'] > np.nanpercentile(fields['precipitation'], 90, axis=0),
            'wind': retain_runs(fields['wind'] > np.nanpercentile(fields['wind'], 93, axis=0), 6),
            'heat': retain_runs(fields['heat'] > np.nanpercentile(fields['heat'], 95, axis=0), 3),
            'cold': retain_runs(fields['cold'] < np.nanpercentile(fields['cold'], 5, axis=0), 3),
        }
    for hazard, old_mask in baseline_masks.items():
        sensitivity.append(dict(hazard=hazard, old_style_cell_hours=int(old_mask.sum()), candidate_cell_hours=int(masks[hazard].sum()),
                                comparison='Old-style percentile policies on SAME V3 June data, corrected persistence; not legacy production reproduction'))
    sensitivity.append(dict(hazard='space_weather', old_style_cell_hours=int(geoe_active['raw'].sum()), candidate_cell_hours=int(geoe_active['screened'].sum()),
                            comparison='Same absolute threshold/persistence, unscreened vs support-screened GeoE; domain masked'))
    pd.DataFrame(sensitivity).to_csv(output_dir / 'definition_activity_sensitivity.csv', index=False)
    events, objects, label_arrays, transitions, baseline = [], {}, {}, [], []
    for hazard in HAZARDS[:-1]:
        labels, changes = track_objects(masks[hazard], hazard)
        records, local_objects = summarize_labels(labels, hazard, fields[hazard])
        events.extend(records)
        objects.update(local_objects)
        label_arrays[hazard] = labels
        transitions.extend(changes)
        baseline_labels, _ = ndimage.label(masks[hazard], structure=np.ones((3, 3, 3), dtype=bool))
        baseline_records, _ = summarize_labels(baseline_labels, hazard, fields[hazard])
        baseline.append(dict(hazard=hazard, one_to_one_events=len(records), unrestricted_3d_events=len(baseline_records),
                             longest_one_to_one_hours=max([row['duration_hours'] for row in records], default=0),
                             longest_3d_hours=max([row['duration_hours'] for row in baseline_records], default=0)))
        log(f'{hazard}: {len(records)} events')
    for identifier, mask in fire_masks.items():
        records, local_objects = summarize_labels(mask.astype('int32'), 'wildfire', fields['wildfire'])
        record = records[0]
        old_id = record['event_id']
        record['event_id'] = identifier
        record['temporal_precision'] = 'day'
        events.append(record)
        objects[identifier] = local_objects[old_id]
    events = pd.DataFrame(events)
    edges = link_events(events, objects)
    permissive = link_events(events, objects, strict=False)
    comparisons = []
    for name, links in [('strict_evidence', edges), ('permissive_24_48h_cumulative_footprints', permissive)]:
        summary, components, membership = graph_diagnostics(events, links, name)
        comparisons.append(summary)
        components.to_csv(output_dir / f'components_{name}.csv', index=False)
        pd.DataFrame({'event_id': events.event_id, 'component': membership}).to_csv(output_dir / f'membership_{name}.csv', index=False)
    compound = np.sum([masks[hazard].astype('uint8') for hazard in HAZARDS], axis=0)
    cascade = np.zeros_like(compound, dtype='uint16')
    for edge in edges.loc[edges.relation.eq('candidate_cascade')].itertuples():
        _, _, evidence = compare_objects(objects[edge.source], objects[edge.target], 'candidate_cascade', edge.maximum_lag_hours)
        start, yy, xx, active = evidence
        cascade[start:start+active.shape[0], yy:yy+active.shape[1], xx:xx+active.shape[2]] += active
    packed = {key: (('time', 'y', 'x'), value) for key, value in fields.items()}
    packed.update({key+'_mask': (('time', 'y', 'x'), value.astype('uint8')) for key, value in masks.items()})
    packed.update({key+'_tag': (('time', 'y', 'x'), value.astype('uint8')) for key, value in supplemental.items()})
    packed.update({key+'_labels': (('time', 'y', 'x'), value) for key, value in label_arrays.items()})
    packed.update({'space_weather_unscreened': (('time', 'y', 'x'), geoe_fields['raw']),
                   'space_weather_unscreened_mask': (('time', 'y', 'x'), geoe_active['raw'].astype('uint8')),
                   'space_weather_valid': (('time', 'y', 'x'), geoe_valid['screened'].astype('uint8')),
                   'compound_hazard_count': (('time', 'y', 'x'), compound),
                   'candidate_cascade_count': (('time', 'y', 'x'), cascade),
                   'conus_domain': (('y', 'x'), domain.astype('uint8')),
                   'lat': (('y', 'x'), dataset.lat.values), 'lon': (('y', 'x'), dataset.lon.values)})
    result = xr.Dataset(packed, coords={'time': HOURS, 'y': dataset.y, 'x': dataset.x}, attrs={'version': VERSION, 'proj': 'EPSG:5070', 'caveat': RULES['causality']})
    for hazard in ['heat', 'cold']:
        result[hazard].attrs['units'] = 'degree_Celsius'
    result.space_weather.attrs['units'] = 'mV/km'
    result.wind.attrs['units'] = 'm s-1'
    result.precipitation.attrs['units'] = 'mm per hour-window accumulation'
    result.wildfire.attrs['units'] = 'inventory occurrence (daily precision)'
    result.to_netcdf(output_dir / 'june_hazards.nc', encoding={key: {'zlib': True, 'complevel': 3} for key in result.data_vars})
    events.to_csv(output_dir / 'events.csv', index=False)
    edges.to_csv(output_dir / 'pair_evidence.csv', index=False)
    permissive.to_csv(output_dir / 'permissive_pair_sensitivity.csv', index=False)
    pd.DataFrame(transitions).to_csv(output_dir / 'object_tracking_branches.csv', index=False)
    pd.DataFrame(baseline).to_csv(output_dir / 'tracking_sensitivity.csv', index=False)
    pd.DataFrame(comparisons).to_csv(output_dir / 'link_sensitivity.csv', index=False)
    support_rows = []
    for hazard in HAZARDS:
        values = fields[hazard]
        for position, timestamp in enumerate(HOURS):
            valid = np.isfinite(values[position])
            if hazard in ['heat', 'cold']:
                valid &= np.isfinite(thresholds[hazard])
            support_rows.append(dict(time=timestamp.isoformat(), hazard=hazard, valid_cells=int(valid.sum()), active_cells=int(masks[hazard][position].sum())))
    pd.DataFrame(support_rows).to_csv(output_dir / 'hourly_coverage_and_activity.csv', index=False)
    wave_rows = []
    for key, mask in supplemental.items():
        labels, _ = track_objects(mask, key)
        records, _ = summarize_labels(labels, key, fields['wind'] if key == 'wind_sustained' else fields['heat'])
        wave_rows.extend(records)
    pd.DataFrame(wave_rows).to_csv(output_dir / 'supplemental_wave_and_sustained_events.csv', index=False)
    all_paths = paths + references + geoe_paths + [fire_path, Path(__file__)]
    manifest = dict(definitions=RULES, inputs=[dict(path=str(path), bytes=path.stat().st_size, mtime_ns=path.stat().st_mtime_ns) for path in all_paths],
                    code_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), graph_comparison=comparisons,
                    reference_valid_cells={key: int(np.isfinite(value).sum()) for key, value in thresholds.items()},
                    limitations=['June-only detection clips events at month boundaries; censor flags retained',
                                 'No independently verified event references or performance scores',
                                 'Legacy reference grid excludes portions of the expanded V3 southern domain',
                                 'Hourly compounding is co-exposure, not proof of subhour simultaneity',
                                 'Fire inventory final polygons and daily dates do not resolve hourly progression',
                                 'GeoE support screening can remove genuine events; unfiltered branch retained',
                                 'No native-minute persistence across midnight; at most four edge minutes affected per day'])
    (output_dir / 'manifest.json').write_text(json.dumps(manifest, indent=2))
    log(json.dumps(comparisons, indent=2))
    log(f'Completed {output_dir}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=REPO / 'output/production' / VERSION)
    arguments = parser.parse_args()
    run(arguments.output)