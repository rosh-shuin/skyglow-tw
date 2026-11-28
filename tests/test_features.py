from __future__ import annotations

import math
from datetime import date

import pytest

from skyglow.features import fire, glaze, profile, sea
from skyglow.geo import sun
from skyglow.ingest.openmeteo import Series
from skyglow.windows import Window

LEVELS = [1000, 975, 950, 925, 900, 850, 800, 700, 600]


def make_series(t0: int, values: dict, levels: dict | None = None) -> Series:
    times = [t0 - 7200 + 3600 * i for i in range(6)]
    data = {k: [v] * len(times) for k, v in values.items()}
    for p, (z, t, rh, ws) in (levels or {}).items():
        data[f"geopotential_height_{p}hPa"] = [z] * len(times)
        data[f"temperature_{p}hPa"] = [t] * len(times)
        data[f"relative_humidity_{p}hPa"] = [rh] * len(times)
        data[f"wind_speed_{p}hPa"] = [ws] * len(times)
    return Series(times, data)


def deck_profile(top_m: float, inversion: bool) -> dict:
    out = {}
    for p in LEVELS:
        z = 44330.8 * (1 - (p / 1013.25) ** 0.190263)
        t = 20 - 6.5 * z / 1000 + (6.0 if inversion and z > top_m else 0.0)
        rh = 98.0 if z <= top_m else 50.0
        out[p] = (z, t, rh, 4.0)
    return out


def test_canvas_curve():
    pts = [[0.05, 0.0], [0.30, 1.0], [0.70, 1.0], [1.00, 0.25]]
    assert fire.canvas_curve(0.0, pts) == 0.0
    assert fire.canvas_curve(0.175, pts) == pytest.approx(0.5)
    assert fire.canvas_curve(0.5, pts) == 1.0
    assert fire.canvas_curve(0.85, pts) == pytest.approx(0.625)
    assert fire.canvas_curve(1.0, pts) == pytest.approx(0.25)


def test_terrain_factor_follows_the_horizon_toward_the_sun(settings):
    g = settings.scoring["fire"]["geom"]
    assert (g["free_deg"], g["blocked_deg"], g["blocked_factor"]) == (1.0, 6.0, 0.5)
    assert fire.terrain_factor(0.0, g) == 1.0 and fire.terrain_factor(1.0, g) == 1.0
    assert fire.terrain_factor(3.5, g) == pytest.approx(0.75)
    assert fire.terrain_factor(6.0, g) == 0.5 and fire.terrain_factor(20.0, g) == 0.5
    # horizons computed from the terrain tiles: 八里左岸 has 觀音山 at 195 deg (11.6 deg high), the 林口 plateau toward the
    # late-November sunset (about 245 deg, 2.6 deg at 240) and open sea to the west; 淡水漁人碼頭 sees the sea at 245 deg
    bali, tamsui = settings.site("s25160_121433"), settings.site("s25183_121415")
    assert max(bali.horizon) == pytest.approx(11.64) and bali.horizon_at(195) == pytest.approx(11.64)
    assert bali.horizon_at(285) < 1.0 < bali.horizon_at(240)
    assert abs(tamsui.horizon_at(245)) < 0.1
    assert fire.terrain_factor(tamsui.horizon_at(245), g) == 1.0 > fire.terrain_factor(bali.horizon_at(240), g)


def test_transmittance_blocks_only_low_rays():
    path = [{"dist_km": d, "spacing_km": 50.0, "low": 100.0, "precip": 0.0} for d in (200, 250, 300)]
    late = sun.theta_max_rad(5.5, 1.0)
    blocked, n = fire.transmittance(path, 5.5, 0.0, late, 2.0, 50.0, 0.5, 0.3)
    assert n > 0 and blocked == 0.0
    clear, n0 = fire.transmittance(path, 5.5, 0.0, math.radians(0.5), 2.0, 50.0, 0.5, 0.3)
    assert n0 == 0 and clear == 1.0


def test_saturated_layers_interpolate_edges():
    rows = [{"z": 0, "rh": 90}, {"z": 500, "rh": 100}, {"z": 1000, "rh": 100}, {"z": 1500, "rh": 80}]
    layers = profile.saturated_layers(rows, 95)
    assert layers == [(pytest.approx(250.0), pytest.approx(1125.0))]


def test_sea_scores_deck_below_with_inversion():
    class S:
        elev_m = 1400.0
        light_index = 0.8

    good = make_series(0, {"cloud_cover_mid": 10, "cloud_cover_high": 10, "cloud_cover_low": 90}, deck_profile(900, True))
    fog = make_series(0, {"cloud_cover_mid": 10, "cloud_cover_high": 10, "cloud_cover_low": 90}, deck_profile(2500, False))
    cfg = {"saturated_rh": 95, "layer": [92, 2], "top_low": [50, 50], "top_high": [800, 300],
           "inversion": [-3.0, 1.0], "wind": [7.0, 1.5], "view": [80, 5]}
    r_good = sea.compute(S, good, LEVELS, cfg, 0)
    r_fog = sea.compute(S, fog, LEVELS, cfg, 0)
    assert r_good["features"]["dz_m"] > 0
    assert r_good["score"] > 40
    assert r_fog["features"]["dz_m"] < 0
    assert r_fog["score"] < 1
    gcfg = {"dark": [-12, -18, 0.8], "thick_low": [150, 50], "thick_high": [1500, 300], "default_light_index": 0.5}
    g_night = glaze.compute(S, good, LEVELS, cfg, gcfg, 0, -20.0, (10.0, 0.5))
    g_dusk = glaze.compute(S, good, LEVELS, cfg, gcfg, 0, -12.0, (10.0, 0.5))
    assert g_night["components"]["dark"] == 1.0
    assert g_dusk["components"]["dark"] == pytest.approx(0.8)
    assert g_night["score"] > g_dusk["score"] > 0


def test_fire_compute_clear_path(settings):
    site = settings.site("s25160_121433")
    ref = sun.sun_event(site.lat, site.lon, 0, date(2026, 11, 18), "sunset")
    win = Window("w", site, "FIRE_SS", "2026-11-18", ref - 1200, ref + 1800, ref, sun.sun_azimuth(site.lat, site.lon, ref))
    series = make_series(ref, {"cloud_cover_low": 0, "cloud_cover_mid": 50, "cloud_cover_high": 20,
                               "relative_humidity_2m": 70, "precipitation": 0}, deck_profile(-100, False))
    path = [{"dist_km": float(d), "spacing_km": s, "grid_lat": 0, "grid_lon": 0, "low": 0.0, "mid": 50.0,
             "high": 20.0, "precip": 0.0}
            for d, s in zip([25, 50, 100, 150, 200, 250, 300, 350, 400], [25, 25, 50, 50, 50, 50, 50, 50, 50])]
    r = fire.compute(win, series, path, None, [], settings.scoring["fire"], LEVELS, 0.7)
    assert r["components"]["path"] == 1.0
    assert r["components"]["canvas"] == 1.0
    assert r["components"]["overhead"] == 1.0
    assert 50 < r["score"] <= 100
    assert ref < r["peak_ts"] < r["light_edge_ts"]
    blocked = [dict(p, low=100.0) for p in path]
    rb = fire.compute(win, series, blocked, None, [], settings.scoring["fire"], LEVELS, 0.7)
    assert rb["components"]["path"] < r["components"]["path"]
