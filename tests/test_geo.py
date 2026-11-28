from __future__ import annotations

import math
from datetime import date

from skyglow.geo import lightpath, sun
from skyglow.mathutil import destination, haversine_km
from skyglow.timeutil import parse_iso, to_local

BALI = (25.158831, 121.435192)


def test_destination_keeps_distance():
    for az in (0, 90, 249, 300):
        lat, lon = destination(*BALI, az, 300)
        assert abs(haversine_km(*BALI, lat, lon) - 300) < 0.01


def test_bali_sunset_time_and_azimuth():
    ts = sun.sun_event(*BALI, 0, date(2026, 11, 18), "sunset")
    assert to_local(ts).strftime("%H:%M") in {"17:05", "17:06"}
    assert 248.0 < sun.sun_azimuth(*BALI, ts) < 250.0


def test_observer_elevation_delays_sunset():
    low = sun.sun_event(24.137212, 121.275711, 0, date(2026, 11, 18), "sunset")
    high = sun.sun_event(24.137212, 121.275711, 3275, date(2026, 11, 18), "sunset")
    assert 5 * 60 < high - low < 10 * 60


def test_theta_max_matches_closed_form():
    assert abs(math.degrees(sun.theta_max_rad(12.0, 1.0)) - 3.364) < 0.005
    assert abs(math.degrees(sun.theta_max_rad(5.5, 1.0)) - 2.153) < 0.005
    extra = math.degrees(sun.theta_max_rad(12.0, 1.0, 100.0)) - math.degrees(sun.theta_max_rad(12.0, 1.0))
    assert abs(extra - math.degrees(100.0 / 6371.0)) < 1e-9


def test_ray_grazes_block_height_at_theta_max():
    theta = sun.theta_max_rad(12.0, 1.0)
    lowest = min(sun.ray_height_km(12.0, x, theta) for x in range(0, 800))
    assert abs(lowest - 1.0) < 0.01


def test_time_at_depression_hits_target():
    ref = sun.sun_event(*BALI, 0, date(2026, 11, 18), "sunset")
    t = sun.time_at_depression(*BALI, ref, 3.364, True)
    assert abs(sun.depression_at(*BALI, t) - 3.364) < 0.01
    minutes = (t - sun.time_at_depression(*BALI, ref, 0.833, True)) / 60
    assert 11.0 < minutes < 13.0


def test_sunrise_depression_is_before_sunrise():
    ref = sun.sun_event(23.1247713, 121.416521, 0, date(2026, 11, 19), "sunrise")
    t = sun.time_at_depression(23.1247713, 121.416521, ref, 2.0, False)
    assert t < ref


def test_lightpath_points_spacing_and_distance():
    pts = lightpath.points(*BALI, 249.0, [25, 50, 100, 400], 0.05)
    assert [p["spacing_km"] for p in pts] == [25.0, 25.0, 50.0, 300.0]
    for p in pts:
        assert abs(haversine_km(*BALI, p["lat"], p["lon"]) - p["dist_km"]) < 0.01
        assert abs(p["grid_lat"] - p["lat"]) <= 0.025 + 1e-9


def test_moon_state_uses_utc():
    alt, illum = sun.moon_state(25.17611, 121.52139, parse_iso("2026-11-18T20:00:00+08:00"))
    assert alt > 30
    assert 0.3 < illum < 0.8
