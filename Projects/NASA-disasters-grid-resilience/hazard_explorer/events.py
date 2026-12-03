"""Events the hazard explorer can show, and which data and hazard definition each variable uses.

Each variable names
- key / label / short: how the app refers to it (short is the name in legends, chips and the timeline)
- dataset: a key in ../data_catalog.yaml (where the data lives), plus `opts` for the loader (var, offset, ...)
- definition: a pinned version from ../hazard_definitions (e.g. "damaging_gust@v1"). Threshold, units,
  direction, time window, merge gap and minimum duration all come from it. To try a new version, add it to
  the registry and change the pin here; the app shows which version each threshold came from.
- color_slot: categorical palette slot 1-8, fixed per hazard so it keeps its colour in every view;
  0 = ink (used for disruption data, drawn dashed, so it never competes with hazard colours)
- ramp: "sequential" or "diverging" for the background field

A variable whose input is missing on this machine is skipped at build time and listed under `missing` in the
manifest, so the app can say so.
"""

# Every event is built on each of these grids (keys in ../data_catalog.yaml); the app has a selector to switch.
# Until the team settles on one grid for all products, each option trades something:
GRIDS = {
    "conus_50km_weather": {
        "label": "Weather grid (104×55)",
        "note": "The terrestrial weather's own grid: weather values are exact. Eagle-I is re-aggregated onto it by "
                "area. Southern Florida and the southern tip of Texas are outside the grid.",
    },
    "conus_50km_v1": {
        "label": "v1 grid (107×67)",
        "note": "The team's v1 grid, covering all of CONUS: Eagle-I is native. Weather is moved to the nearest v1 "
                "cell (up to about 20 km) and has no data south of about 28° N in Texas and Florida.",
    },
}
DEFAULT_GRID = "conus_50km_weather"

# Per weather product: (cell statistic, MESH variable, definition version for the cell-max-sensitive hazards).
# v1 grids hold cell means; v2.1 holds cell maxima for MRMS and gust, so those hazards use the v2 definitions.
WEATHER_PRODUCTS = {
    "v1": {"mesh": "MESH_00.50", "defs": "v1", "tag": "cell mean"},
    "v2.1": {"mesh": "MESH_Max_60min_00.50", "defs": "v2", "tag": "cell max"},
}


def terrestrial_vars(weather, fires, product="v1"):
    """Variables from the team's MRMS/RTMA and FRP daily grids (data_processing/get_aggregate_*_data.py)."""
    p = WEATHER_PRODUCTS[product]
    d, tag = p["defs"], p["tag"]
    return [
        {"key": "precip_1h", "label": f"1-h gauge-corrected precipitation ({tag})", "short": "Precip",
         "dataset": weather, "opts": {"var": "MultiSensor_QPE_01H_Pass2_00.00"},
         "definition": f"heavy_rain_1h@{d}", "color_slot": 1, "ramp": "sequential"},
        {"key": "gust", "label": f"10-m wind gust ({tag})", "short": "Gust",
         "dataset": weather, "opts": {"var": "i10fg"},
         "definition": f"damaging_gust@{d}", "color_slot": 2, "ramp": "sequential"},
        {"key": "t2m", "label": "2-m temperature (cell mean)", "short": "Temp",
         "dataset": weather, "opts": {"var": "t2m", "offset": -273.15},
         "definition": "extreme_heat@v1", "color_slot": 8, "ramp": "diverging"},
        {"key": "hail", "label": f"Estimated hail size (MRMS MESH, {tag})", "short": "Hail (MESH)",
         "dataset": weather, "opts": {"var": p["mesh"], "negative_is_zero": True},
         "definition": f"large_hail_mesh@{d}", "color_slot": 3, "ramp": "sequential"},
        {"key": "rotation", "label": f"Rotation track, 60 min (MRMS, {tag})", "short": "Rotation",
         "dataset": weather, "opts": {"var": "RotationTrackML60min_00.50", "negative_is_zero": True},
         "definition": f"rotation_track@{d}", "color_slot": 5, "ramp": "sequential"},
        {"key": "flash_ari", "label": f"Rainfall recurrence interval (FLASH ARI max, {tag})", "short": "Rain ARI",
         "dataset": weather, "opts": {"var": "FLASH_QPE_ARIMAX_00.00", "negative_is_zero": True},
         "definition": f"extreme_rain_ari@{d}", "color_slot": 6, "ramp": "sequential"},
        {"key": "frp", "label": "Active fire (fire radiative power)", "short": "Fire (FRP)",
         "dataset": fires, "opts": {"var": "frp"},
         "definition": "active_fire_frp@v1", "color_slot": 4, "ramp": "sequential"},
    ]


EAGLEI = {"key": "outage", "label": "Power outages (Eagle-I customers out, estimated per cell)", "short": "Outages",
          "dataset": "eaglei_2024", "opts": {"var": "customers_out"},
          "definition": "power_outage_eaglei@v1", "color_slot": 0, "ramp": "sequential"}

EVENTS = {
    "june_2024": {
        "title": "June 2024 proving ground",
        "start": "2024-06-01 00:00",
        "end": "2024-06-30 23:00",
        "variables": [
            {"key": "space_weather", "label": "Geoelectric field |E| (NOAA SWPC)", "short": "Space weather",
             "dataset": "geoe_noaa_2024_jun", "opts": {"match_km": 75},
             "definition": "geoelectric_noaa@v1", "color_slot": 7, "ramp": "sequential"},
            {"key": "fire", "label": "Active fire events (identified polygons)", "short": "Fire",
             "dataset": "fire_events", "opts": {},
             "definition": "wildfire_event_area@v1", "color_slot": 4, "ramp": "sequential"},
            EAGLEI,
            # Terrestrial weather v2.1 (cell max for MRMS and gust), delivered 2026-12-02
            *[v for v in terrestrial_vars("weather_2024_jun", None, product="v2.1") if v["key"] != "frp"],
        ],
    },
    "marapr_2023": {
        "title": "March–April 2023 multi-hazard event",
        "start": "2023-03-26 00:00",
        "end": "2023-04-08 23:00",
        "variables": [
            {"key": "space_weather", "label": "Geoelectric Eh (McGranaghan site product)", "short": "Space weather",
             "dataset": "geoe_site_mcgranaghan", "opts": {"var": "Eh", "match_km": 75},
             "definition": "geoelectric_site_eh@v1", "color_slot": 7, "ramp": "sequential"},
            *terrestrial_vars("weather_2023_marapr", "fires_2023_marapr"),
        ],
    },
    "gannon_2024": {
        "title": "Gannon geomagnetic storm, May 2024",
        "start": "2024-05-08 00:00",
        "end": "2024-05-15 23:00",
        "variables": [
            {"key": "space_weather", "label": "Geoelectric field |E| (NOAA SWPC)", "short": "Space weather",
             "dataset": "geoe_noaa_2024_may", "opts": {"match_km": 75},
             "definition": "geoelectric_noaa@v1", "color_slot": 7, "ramp": "sequential"},
            # Radar point detections from NOAA SWDI, used while the May 2024 MRMS/RTMA grids aren't on this machine
            {"key": "hail_swdi", "label": "Radar hail size (NEXRAD level 3)", "short": "Hail (radar)",
             "dataset": "swdi_2024_may_hail", "opts": {"field": "MAXSIZE", "stat": "max"},
             "definition": "large_hail_radar@v1", "color_slot": 3, "ramp": "sequential"},
            {"key": "tvs", "label": "Tornado vortex signatures (NEXRAD level 3)", "short": "Tornado sig.",
             "dataset": "swdi_2024_may_tvs", "opts": {"stat": "count"},
             "definition": "tornado_signature@v1", "color_slot": 5, "ramp": "sequential"},
            EAGLEI,
            *[v for v in terrestrial_vars("weather_2024_may", "fires_2024_may") if v["key"] not in ("rotation", "hail")],
        ],
    },
}
