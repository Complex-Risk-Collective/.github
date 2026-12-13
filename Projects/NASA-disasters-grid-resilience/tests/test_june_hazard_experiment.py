import numpy as np

import pandas as pd
import xarray as xr

from data_processing.june_hazard_experiment import (
    compare_objects, link_events, process_geoe_day, retain_runs, roster_transition_mask,
    shared_cell_gap, track_objects,
)


def test_persistence_retains_exact_run_without_extending():
    mask = np.array([False, True, True, True, False, True, False])[:, None, None]
    expected = np.array([False, True, True, True, False, False, False])[:, None, None]
    np.testing.assert_array_equal(retain_runs(mask, 3), expected)


def test_short_wind_exceedance_is_retained():
    mask = np.array([False, True, False])[:, None, None]
    np.testing.assert_array_equal(retain_runs(mask, 1), mask)


def test_ordered_links_require_same_cell_at_allowed_lag():
    first = np.zeros((8, 2, 2), dtype=bool)
    second = first.copy()
    first[0, 0, 0] = True
    second[3, 1, 1] = True
    assert shared_cell_gap(first, second, 6) is None
    second[3, 0, 0] = True
    assert shared_cell_gap(first, second, 2) is None
    assert shared_cell_gap(first, second, 3) == 3
    assert shared_cell_gap(second, first, 6) is None


def test_persistence_longer_than_series_is_empty():
    assert not retain_runs(np.ones((2, 1, 1), dtype=bool), 5).any()


def test_merge_does_not_union_two_preceding_events():
    mask = np.zeros((2, 3, 5), dtype=bool)
    mask[0, 1, 0] = mask[0, 1, 4] = True
    mask[1, 1, :] = True
    labels, branches = track_objects(mask, 'wind')
    assert labels[0, 1, 0] != labels[0, 1, 4]
    assert len({labels[1, 1, 0], labels[1, 1, 4]}) == 1
    assert sum(row['continued'] for row in branches) == 1


def test_compounding_requires_simultaneous_actual_cell_overlap():
    slices = (slice(0, 3), slice(0, 1), slice(0, 1))
    first = np.array([True, False, False])[:, None, None]
    second = np.array([False, False, True])[:, None, None]
    assert compare_objects((slices, first), (slices, second), 'compound', 0)[0] == 0
    assert compare_objects((slices, first), (slices, second), 'candidate_cascade', 2)[0] == 1


def test_no_fallback_space_weather_cascade():
    events = pd.DataFrame([
        dict(event_id='space', hazard='space_weather', first_hour=0, last_hour=0),
        dict(event_id='fire', hazard='wildfire', first_hour=1, last_hour=1),
    ])
    objects = {'space': ((slice(0, 1), slice(0, 1), slice(0, 1)), np.ones((1, 1, 1), dtype=bool)),
               'fire': ((slice(1, 2), slice(0, 1), slice(0, 1)), np.ones((1, 1, 1), dtype=bool))}
    assert link_events(events, objects).empty
    assert len(link_events(events, objects, strict=False)) == 1


def test_roster_changes_flag_neighbors_not_high_amplitudes():
    assert roster_transition_mask(np.array(['a', 'a', 'b', 'b', 'b']), radius=1).tolist() == [False, True, True, True, False]


def test_invalid_geoe_timestamp_filters_values_and_support_together(tmp_path):
    path = tmp_path / '20240603-empirical.nc'
    source = xr.Dataset({
        'Ex': (('time', 'gridpt'), np.full((4, 3), 200., dtype='float32')),
        'Ey': (('time', 'gridpt'), np.zeros((4, 3), dtype='float32')),
        'distance': ('gridpt', [100., 100., 100.]),
        'nobs': ('time', [17., 17., 17., 17.]),
        'obslist': ('time', ['same', 'same', 'same', 'same']),
        'Quality': (('time', 'gridpt'), np.full((4, 3), 3.)),
    }, coords={'time': [30., 90., 1e30, 150.], 'gridpt': [0, 1, 2]})
    source.time.attrs['REFTIME'] = '2024-06-03T00:00:00'
    source.to_netcdf(path)
    geometry = (np.array([True]), np.array([[0, 1, 2]]), np.full((1, 3), 1/3))
    output, audit = process_geoe_day(path, None, geometry)
    assert audit['minute_labels_present'] == 3
    assert audit['raw_max_mV_km'] == 200
    assert not output['raw'][1].any()
    assert not output['raw'][2].any()
    assert np.isnan(output['raw'][0]).all()