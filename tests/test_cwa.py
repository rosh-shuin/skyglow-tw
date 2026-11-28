from __future__ import annotations

import random
import shutil
from pathlib import Path

import pytest

from skyglow import db, timeutil
from skyglow.features import background as aux
from skyglow.ingest import cwa
from skyglow.models import physics
from skyglow.verify import backtest

eccodes = pytest.importorskip("eccodes")

LAT0, LON0, LAT1, LON1, STEP = 27.0, 118.0, 21.0, 124.0, 0.05


def _msg(sample: str, code: tuple, tofs: int, level: int, values, valid_ts: int, init_ts: int):
    import eccodes as ec

    g = ec.codes_grib_new_from_samples(sample)
    ni, nj = int(round((LON1 - LON0) / STEP)) + 1, int(round((LAT0 - LAT1) / STEP)) + 1
    for k, v in (("Ni", ni), ("Nj", nj)):
        ec.codes_set(g, k, v)
    for k, v in (("latitudeOfFirstGridPointInDegrees", LAT0), ("longitudeOfFirstGridPointInDegrees", LON0),
                 ("latitudeOfLastGridPointInDegrees", LAT1), ("longitudeOfLastGridPointInDegrees", LON1),
                 ("iDirectionIncrementInDegrees", STEP), ("jDirectionIncrementInDegrees", STEP)):
        ec.codes_set(g, k, v)
    init = timeutil.to_utc(init_ts)
    ec.codes_set(g, "dataDate", int(init.strftime("%Y%m%d")))
    ec.codes_set(g, "dataTime", int(init.strftime("%H%M")))
    ec.codes_set(g, "forecastTime", (valid_ts - init_ts) // 3600)
    ec.codes_set(g, "discipline", code[0])
    ec.codes_set(g, "parameterCategory", code[1])
    ec.codes_set(g, "parameterNumber", code[2])
    ec.codes_set(g, "typeOfFirstFixedSurface", tofs)
    if tofs == 100:
        ec.codes_set(g, "level", level)
    elif tofs == 103:
        ec.codes_set(g, "scaleFactorOfFirstFixedSurface", 0)
        ec.codes_set(g, "scaledValueOfFirstFixedSurface", level)
    n = ni * nj
    vals = [values] * n if not callable(values) else [values(i % ni, i // ni) for i in range(n)]
    ec.codes_set_values(g, vals)
    return g


def write_grib(path: Path, init_ts: int, fh: int, with_cloud: bool = True, humid_low: float = 97.0) -> Path:
    import eccodes as ec

    valid = init_ts + fh * 3600
    msgs = []
    for p, rh in ((925, humid_low), (850, humid_low), (700, 40.0), (500, 30.0), (300, 70.0)):
        msgs.append(_msg("regular_ll_pl_grib2", (0, 1, 1), 100, p, rh, valid, init_ts))
        msgs.append(_msg("regular_ll_pl_grib2", (0, 0, 0), 100, p, 273.15 + (15 - (1000 - p) / 50.0), valid, init_ts))
        msgs.append(_msg("regular_ll_pl_grib2", (0, 3, 5), 100, p, (1000 - p) * 10.0, valid, init_ts))
        msgs.append(_msg("regular_ll_pl_grib2", (0, 2, 2), 100, p, 3.0, valid, init_ts))
        msgs.append(_msg("regular_ll_pl_grib2", (0, 2, 3), 100, p, 4.0, valid, init_ts))
    msgs.append(_msg("regular_ll_sfc_grib2", (0, 0, 0), 103, 2, 280.15, valid, init_ts))
    msgs.append(_msg("regular_ll_sfc_grib2", (0, 1, 1), 103, 2, 88.0, valid, init_ts))
    msgs.append(_msg("regular_ll_sfc_grib2", (0, 1, 8), 1, 0, 1.5 * fh, valid, init_ts))
    if with_cloud:
        msgs.append(_msg("regular_ll_sfc_grib2", (0, 6, 3), 214, 0, lambda i, j: 80.0 if i < 60 else 10.0, valid, init_ts))
        msgs.append(_msg("regular_ll_sfc_grib2", (0, 6, 4), 224, 0, 20.0, valid, init_ts))
        msgs.append(_msg("regular_ll_sfc_grib2", (0, 6, 5), 234, 0, 55.0, valid, init_ts))
    with path.open("wb") as f:
        for g in msgs:
            ec.codes_write(g, f)
            ec.codes_release(g)
    return path


def test_run_info_and_hours():
    raw = {"cwaopendata": {"dataset": {"datasetInfo": {"InitialTime": "202611230000", "GridResolution": "3km",
                                                       "GridDimensionX": "1158", "GridDimensionY": "673"}}}}
    info = cwa.run_info(lambda url, params: raw, "https://x", "M-A0064")
    assert info["init_ts"] == timeutil.parse_iso("2026-11-23T00:00:00+00:00") and info["nx"] == "1158"
    assert cwa.parse_init("2026112306") == timeutil.parse_iso("2026-11-23T06:00:00+00:00")
    init = info["init_ts"]
    now = init + 7 * 3600
    assert cwa.hours_needed(init, now, 24) == [6, 12, 18, 24, 30, 36]
    assert cwa.wrf_url("https://b/", "M-A0064", 6, "grb2") == "https://b/Model/M-A0064-006.grb2"


def test_extract_with_cloud_fields(tmp_path):
    init = timeutil.parse_iso("2026-11-23T00:00:00+00:00")
    files = [write_grib(tmp_path / f"{fh}.grb2", init, fh) for fh in (6, 12)]
    site = (24.1372, 121.2757)
    body = cwa.extract(files, [site], [21.5, 118.5, 26.5, 123.5], 0.05, {925, 850, 700, 500, 300})
    assert body["times"] == [init + 6 * 3600, init + 12 * 3600]
    assert body["cloud_source"] == "model"
    sv = body["sites"]["24.1372,121.2757"]
    assert sv["relative_humidity_850hPa"] == [97.0, 97.0] and sv["temperature_2m"] == [7.0, 7.0]
    assert sv["wind_speed_850hPa"] == [5.0, 5.0] and sv["cloud_cover_high"] == [55.0, 55.0]
    assert sv["precipitation"][1] == pytest.approx(1.5)
    sites, paths = cwa.load_wrf(body, [site], [(24.15, 121.3), (25.0, 119.5), (30.0, 121.0)])
    s = sites[site]
    assert s.at("cloud_cover_high", init + 9 * 3600) == pytest.approx(55.0)
    assert s.at("cloud_cover_high", init + 30 * 3600) is None
    assert set(paths) == {(24.15, 121.3), (25.0, 119.5)}
    assert paths[(25.0, 119.5)].at("cloud_cover_low", init + 6 * 3600) == pytest.approx(80.0)
    assert paths[(24.15, 121.3)].at("cloud_cover_low", init + 6 * 3600) == pytest.approx(10.0)
    assert any(row[:3] == [0, 6, 3] for row in body["inventory"])


def test_extract_derives_clouds_from_humidity(tmp_path):
    init = timeutil.parse_iso("2026-11-23T00:00:00+00:00")
    files = [write_grib(tmp_path / "6.grb2", init, 6, with_cloud=False, humid_low=96.0)]
    body = cwa.extract(files, [(24.1372, 121.2757)], [21.5, 118.5, 26.5, 123.5], 0.05)
    assert body["cloud_source"].startswith("derived")
    sv = body["sites"]["24.1372,121.2757"]
    assert sv["cloud_cover_low"][0] == pytest.approx(100 * (1 - (0.04 / 0.2) ** 0.5), abs=0.01)
    assert sv["cloud_cover_mid"][0] == 0.0
    assert sv["cloud_cover_high"][0] == pytest.approx(100 * (1 - (0.3 / 0.4) ** 0.5), abs=0.01)
    assert body["grid"]["vars"]["cloud_cover_low"][0][0] == pytest.approx(55.3, abs=0.1)


def test_station_parsing_and_selection(settings):
    payload = {"success": "true", "records": {"Station": [
        {"StationName": "合歡山", "StationId": "C0H9A0", "ObsTime": {"DateTime": "2026-11-23T16:00:00+08:00"},
         "GeoInfo": {"Coordinates": [{"CoordinateName": "TWD67", "StationLatitude": 24.0, "StationLongitude": 121.0},
                                     {"CoordinateName": "WGS84", "StationLatitude": 24.14, "StationLongitude": 121.27}],
                     "StationAltitude": "3150", "CountyName": "南投縣", "TownName": "仁愛鄉"},
         "WeatherElement": {"Weather": "晴", "VisibilityDescription": "大於30", "SunshineDuration": "0.8",
                            "AirTemperature": "3.2", "RelativeHumidity": "45"}},
        {"StationName": "清境", "StationId": "C0I460", "ObsTime": {"DateTime": "2026-11-23T16:00:00+08:00"},
         "GeoInfo": {"Coordinates": [{"CoordinateName": "WGS84", "StationLatitude": 24.06, "StationLongitude": 121.16}],
                     "StationAltitude": "1750"},
         "WeatherElement": {"Weather": "-99", "VisibilityDescription": "<1", "AirTemperature": "9.0",
                            "RelativeHumidity": "100"}},
        {"StationName": "遠方", "StationId": "X", "GeoInfo": {"Coordinates": [{"StationLatitude": 22.0, "StationLongitude": 120.0}]},
         "WeatherElement": {"RelativeHumidity": "-99"}}]}}
    st = cwa.parse_stations(payload, "O-A0003-001")
    assert [s["station_id"] for s in st] == ["C0H9A0", "C0I460", "X"]
    assert st[0]["lat"] == 24.14 and st[0]["data"]["vis_km"] == 30.0 and st[1]["data"]["vis_km"] == 0.5
    assert st[1]["data"]["weather"] is None and st[2]["data"]["rh"] is None
    sel = cwa.nearby_stations(st, settings.site("wuling"), 20)
    assert sel["near"]["station_id"] == "C0H9A0" and sel["up"]["station_id"] == "C0H9A0"
    assert sel["down"]["station_id"] == "C0I460"
    assert cwa.visibility_km("10-15") == 10.0 and cwa.visibility_km(None) is None


def test_township_parsing_and_aux(settings):
    t0 = "2026-11-23T15:00:00+08:00"
    payload = {"records": {"Locations": [{"LocationsName": "南投縣", "Location": [
        {"LocationName": "仁愛鄉", "Latitude": "24.02", "Longitude": "121.13", "WeatherElement": [
            {"ElementName": "3小時降雨機率", "Time": [{"StartTime": t0, "EndTime": "2026-11-23T18:00:00+08:00",
                                                   "ElementValue": [{"ProbabilityOfPrecipitation": "20"}]}]},
            {"ElementName": "天氣現象", "Time": [{"StartTime": t0, "EndTime": "2026-11-23T18:00:00+08:00",
                                              "ElementValue": [{"Weather": "多雲時陰", "WeatherCode": "05"}]}]},
            {"ElementName": "相對濕度", "Time": [{"DataTime": t0, "ElementValue": [{"RelativeHumidity": "85"}]}]}]},
        {"LocationName": "埔里鎮", "Latitude": "23.97", "Longitude": "120.96", "WeatherElement": []}]}]}}
    towns = cwa.parse_township(payload)
    assert set(towns) == {("南投縣", "仁愛鄉"), ("南投縣", "埔里鎮")}
    rows = towns[("南投縣", "仁愛鄉")]["series"]
    assert rows["pop"][0][2] == 20.0 and rows["wx"][0][2] == "多雲時陰" and rows["rh"][0][2] == 85.0
    site = settings.site("wuling")
    assert cwa.township_for(towns, site, {"county": "南投縣", "town": "仁愛鄉"}) == ("南投縣", "仁愛鄉")
    assert cwa.township_for(towns, site, None) == ("南投縣", "仁愛鄉")

    from skyglow import windows as winmod
    now = timeutil.parse_iso("2026-11-23T15:10:00+08:00")
    win = next(w for w in winmod.build([site], now, 24, settings.scoring) if w.phenomenon == "FIRE_SS")
    obs = {"up": {"rh": 45.0}, "down": {"rh": 100.0}}
    a = aux.compute(win, now, towns[("南投縣", "仁愛鄉")], obs, 3.0)
    assert a["cwa_pop"] == 0.2 and a["cwa_cloud"] == 0.75 and a["cwa_rain"] == 0.0 and a["cwa_missing"] == 0.0
    assert a["obs_rh_up"] == 0.45 and a["obs_rh_down"] == 1.0 and a["obs_missing"] == 0.0
    far = aux.compute(win, now - 6 * 3600, None, obs, 3.0)
    assert far["cwa_missing"] == 1.0 and far["obs_missing"] == 1.0
    assert aux.cloudiness("陰短暫雨") == (1.0, 1) and aux.cloudiness("晴時多雲") == (0.25, 0)


def test_shadow_member_needs_proof():
    class Cal:
        def eval_prob(self, row):
            return row["score"] / 100.0

    rnd = random.Random(1)
    scored_good, scored_bad = [], []
    for _ in range(80):
        y = rnd.random() < 0.4
        base = {"lead_h": 6, "spread": 0, "phenomenon": "SEA", "ref_ts": 0, "site_type": "x"}
        noisy = 50.0 + rnd.uniform(-30, 30)
        sharp = 90.0 if y else 10.0
        scored_good.append((base, {"om": noisy, "wrf": sharp}, int(y), Cal()))
        scored_bad.append((base, {"om": sharp, "wrf": 100.0 - sharp}, int(y), Cal()))
    good = physics.evaluate_shadows(scored_good, {"wrf"}, {"om": 1.0, "wrf": 1.0}, {}, 30, 500, 0)
    bad = physics.evaluate_shadows(scored_bad, {"wrf"}, {"om": 1.0, "wrf": 1.0}, {}, 30, 500, 0)
    assert good["wrf"]["active"] and good["wrf"]["diff_ci"][1] < 0
    assert not bad["wrf"]["active"] and bad["wrf"]["diff_mean"] > 0
    few = physics.evaluate_shadows(scored_good[:10], {"wrf"}, {"om": 1.0, "wrf": 1.0}, {}, 30, 500, 0)
    assert few["wrf"]["n"] == 10 and not few["wrf"]["active"]


def test_background_variant_only_when_it_helps():
    rnd = random.Random(7)
    cfg = {"ridge": 1.0, "bootstrap": 400, "aux": {"enabled": True, "min_windows": 60}}
    names = ["bias", "logit_s", "lead", "spread", "sin_doy", "cos_doy"]

    def rows(informative: bool):
        out = []
        for i in range(400):
            y = int(rnd.random() < 0.35)
            pop = (0.1 if y else 0.8) if informative else rnd.random()
            out.append({"window_id": f"w{i}", "issue_time": i, "ref_ts": 1_700_000_000 + i * 86400, "score": 40.0,
                        "lead_h": 6.0, "spread": 5.0, "phenomenon": "SEA", "site_type": "x", "y": y, "w": 1.0,
                        "w_window": 1.0, "aux": {"cwa_pop": pop, "cwa_cloud": 0.5, "cwa_rain": 0.0, "cwa_missing": 0.0}})
        return out

    from skyglow.models import calibrate
    r1 = rows(True)
    oos = calibrate.rolling_oos(r1, names, 1.0)
    n1, _, s1 = backtest.background_variant(r1, names, oos, cfg)
    assert s1["chosen"] and "aux:cwa_pop" in n1
    r2 = rows(False)
    oos2 = calibrate.rolling_oos(r2, names, 1.0)
    n2, _, s2 = backtest.background_variant(r2, names, oos2, cfg)
    assert not s2["chosen"] and n2 == names
    n3, _, s3 = backtest.background_variant(r2[:50], names, oos2, cfg)
    assert not s3["chosen"] and "need" in s3["reason"]


def test_hourly_pipeline_keeps_wrf_in_the_background(env, monkeypatch, tmp_path):
    from skyglow import pipeline, settings as settings_mod
    from synthetic import SyntheticTransport

    s = settings_mod.load()
    now = timeutil.now_ts()
    init = now - now % 21600 - 21600
    grib_dir = tmp_path / "gribs"
    grib_dir.mkdir()

    class T(SyntheticTransport):
        def get_json(self, url, params):
            if url.endswith("M-A0064-000.json"):
                self.calls.append((url, dict(params)))
                return {"cwaopendata": {"dataset": {"datasetInfo": {"InitialTime": timeutil.to_utc(init).strftime("%Y%m%d%H%M")}}}}
            return super().get_json(url, params)

    downloads = []

    def fake_download(url, dest, session=None, timeout=300.0, deadline=None):
        downloads.append(url)
        fh = int(url.rsplit("-", 1)[1].split(".")[0])
        src = grib_dir / f"{fh}.grb2"
        if not src.exists():
            write_grib(src, init, fh)
        shutil.copy(src, dest)
        return dest

    monkeypatch.setattr(cwa, "download", fake_download)
    conn = db.connect(s.db_path)
    ctx = pipeline.Context(s, conn, now, T())
    pipeline.hourly(ctx)
    assert ctx.steps["score"]["ok"], ctx.steps
    st = db.loads(db.get_meta(conn, "cwa_wrf_status"))
    assert st["cloud_source"] == "model" and st["init"] == init
    snaps = {r[0] for r in conn.execute("SELECT DISTINCT model FROM feature_snapshot")}
    assert "cwa_wrf3" in snaps
    pred = conn.execute("SELECT window_id, n_models FROM prediction WHERE window_id LIKE 'wuling|SEA%' LIMIT 1").fetchone()
    per = {r[0] for r in conn.execute("SELECT model FROM feature_snapshot WHERE window_id=?", (pred["window_id"],))}
    assert "cwa_wrf3" in per and pred["n_models"] == len(per) - 1
    calls = [u for u, _ in ctx.transport.calls if "M-A0064" in u]
    first = len(downloads)
    assert first >= 4 and len(calls) == 1
    ctx2 = pipeline.Context(s, conn, now + 3600, T())
    pipeline.hourly(ctx2)
    assert len([u for u, _ in ctx2.transport.calls if "M-A0064" in u]) == 1 and len(downloads) == first
    assert "cwa_wrf3" in {r[0] for r in conn.execute("SELECT model FROM feature_snapshot WHERE issue_time=?", (now + 3600,))}
    conn.close()


def _lambert_msg(sample: str, code: tuple, tofs: int, level: int, fn, valid_ts: int, init_ts: int,
                 nx: int = 300, ny: int = 250):
    """A Lambert conformal message (the usual WRF projection) over Taiwan, 3 km spacing; values = fn(lat, lon)."""
    import eccodes as ec

    g = ec.codes_grib_new_from_samples(sample)
    ec.codes_set(g, "gridDefinitionTemplateNumber", 30)
    for k, v in (("Nx", nx), ("Ny", ny), ("latitudeOfFirstGridPointInDegrees", 20.0),
                 ("longitudeOfFirstGridPointInDegrees", 116.5), ("LaDInDegrees", 23.5), ("LoVInDegrees", 121.0),
                 ("Latin1InDegrees", 10.0), ("Latin2InDegrees", 40.0), ("DxInMetres", 3000), ("DyInMetres", 3000)):
        ec.codes_set(g, k, v)
    init = timeutil.to_utc(init_ts)
    ec.codes_set(g, "dataDate", int(init.strftime("%Y%m%d")))
    ec.codes_set(g, "dataTime", int(init.strftime("%H%M")))
    ec.codes_set(g, "forecastTime", (valid_ts - init_ts) // 3600)
    for k, v in zip(("discipline", "parameterCategory", "parameterNumber"), code):
        ec.codes_set(g, k, v)
    ec.codes_set(g, "typeOfFirstFixedSurface", tofs)
    if tofs == 100:
        ec.codes_set(g, "level", level)
    elif tofs == 103:
        ec.codes_set(g, "scaleFactorOfFirstFixedSurface", 0)
        ec.codes_set(g, "scaledValueOfFirstFixedSurface", level)
    ec.codes_set_values(g, [0.0] * (nx * ny))  # size the data section before asking for coordinates
    lats = ec.codes_get_double_array(g, "latitudes")
    lons = ec.codes_get_double_array(g, "longitudes")
    ec.codes_set_values(g, fn(lats, lons))
    return g


def test_nearest_indices_match_brute_force_on_a_curved_grid():
    import numpy as np

    jj, ii = np.meshgrid(np.arange(220), np.arange(160), indexing="ij")
    lats = 20.0 + 0.03 * jj + 0.004 * ii
    lons = 117.0 + 0.033 * ii - 0.003 * jj + 0.00002 * jj * ii
    rng = np.random.default_rng(7)
    pts = [(float(a), float(b)) for a, b in zip(rng.uniform(21, 25, 400), rng.uniform(118, 121.5, 400))]
    pts += [(10.0, 100.0), (40.0, 150.0)]
    got = cwa.nearest_indices(lats, lons, pts)
    la, lo = lats.ravel(), lons.ravel()
    for (qa, qo), g in zip(pts, got):
        p1, p2 = np.radians(qa), np.radians(la)
        h = np.sin((p2 - p1) / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(np.radians(lo - qo) / 2) ** 2
        d = 2 * 6371.0 * np.arcsin(np.sqrt(h))
        assert g == (int(np.argmin(d)) if d.min() <= 12.0 else None)
    assert got[-2:] == [None, None]


def test_extract_on_a_lambert_grid_is_fast_and_right(tmp_path):
    """The production path: on a Lambert grid the old per-point lookup took about 3 minutes for the 10,201 light-path
    points of this 75,000-point grid (and most of an hour on the real 3 km grid)."""
    import time

    import eccodes as ec

    init = timeutil.parse_iso("2026-11-27T18:00:00+00:00")
    valid = init + 12 * 3600
    low = lambda la, lo: 100.0 * (la - 20.0) / 8.0  # noqa: E731 - cloud rises with latitude, easy to check
    msgs = []
    for p, rh in ((925, 95.0), (850, 95.0), (700, 40.0), (500, 30.0), (300, 70.0)):
        for code, value in (((0, 1, 1), rh), ((0, 0, 0), 280.0), ((0, 3, 5), (1000 - p) * 10.0), ((0, 2, 2), 3.0),
                            ((0, 2, 3), 4.0)):
            msgs.append(_lambert_msg("regular_ll_pl_grib2", code, 100, p, lambda la, lo, v=value: la * 0 + v, valid, init))
    msgs.append(_lambert_msg("regular_ll_sfc_grib2", (0, 6, 3), 214, 0, low, valid, init))
    msgs.append(_lambert_msg("regular_ll_sfc_grib2", (0, 6, 4), 224, 0, lambda la, lo: la * 0 + 20.0, valid, init))
    msgs.append(_lambert_msg("regular_ll_sfc_grib2", (0, 6, 5), 234, 0, lambda la, lo: la * 0 + 55.0, valid, init))
    path = tmp_path / "lambert.grb2"
    with path.open("wb") as f:
        for g in msgs:
            ec.codes_write(g, f)
            ec.codes_release(g)
    bbox = [21.5, 118.5, 26.5, 123.5]
    t0 = time.perf_counter()
    out = cwa.extract([path], [(24.137, 121.276), (25.155, 121.437)], bbox, 0.05, {925, 850, 700, 500, 300})
    took = time.perf_counter() - t0
    assert out["stats"]["grid_type"] == "lambert" and out["stats"]["grid_points"] == 75000
    assert took < 20, took
    assert out["cloud_source"] == "model"
    assert abs(out["sites"]["24.1370,121.2760"]["cloud_cover_low"][0] - low(24.137, 0)) < 1.0
    gpts, _ = cwa.grid_points(bbox, 0.05)
    vals = out["grid"]["vars"]["cloud_cover_low"][0]
    for k in (0, len(gpts) // 2, len(gpts) - 1):
        assert abs(vals[k] - low(gpts[k][0], 0)) < 1.0
    assert out["sites"]["25.1550,121.4370"]["relative_humidity_925hPa"][0] == 95.0


def test_failed_wrf_run_is_not_retried_every_hour(env, monkeypatch):
    from skyglow import pipeline, settings as settings_mod
    from synthetic import SyntheticTransport

    s = settings_mod.load()
    now = timeutil.now_ts()
    init = now - now % 21600 - 21600

    class T(SyntheticTransport):
        def get_json(self, url, params):
            if url.endswith("M-A0064-000.json"):
                return {"cwaopendata": {"dataset": {"datasetInfo": {"InitialTime": timeutil.to_utc(init).strftime("%Y%m%d%H%M")}}}}
            return super().get_json(url, params)

    tries = []

    def too_slow(url, dest, session=None, timeout=300.0, deadline=None):
        tries.append(url)
        raise TimeoutError(f"time limit reached while downloading {dest.name}")

    monkeypatch.setattr(cwa, "download", too_slow)
    conn = db.connect(s.db_path)
    ctx = pipeline.Context(s, conn, now, T())
    pipeline.hourly(ctx)
    assert ctx.steps["score"]["ok"] and ctx.background["cwa_wrf"]["ok"] is False
    assert "cwa_api" in ctx.background and "meteoblue" in ctx.background
    assert all(v["ok"] for v in ctx.steps.values())  # a background source never fails the run
    err = db.loads(db.get_meta(conn, "cwa_wrf_error"))
    assert err["init"] == init and "TimeoutError" in err["error"] and len(tries) == 1
    ctx2 = pipeline.Context(s, conn, now + 3600, T())
    pipeline.hourly(ctx2)
    assert len(tries) == 1 and "not retried" in ctx2.background["cwa_wrf"]["error"]
    conn.close()


def _county_payload(county: str, towns: list[tuple[str, float, float]]) -> dict:
    t0 = "2026-11-28T15:00:00+08:00"
    return {"records": {"Locations": [{"LocationsName": county, "Location": [
        {"LocationName": name, "Latitude": str(lat), "Longitude": str(lon), "WeatherElement": [
            {"ElementName": "3小時降雨機率", "Time": [{"StartTime": t0, "EndTime": "2026-11-28T18:00:00+08:00",
                                                   "ElementValue": [{"ProbabilityOfPrecipitation": "30"}]}]}]}
        for name, lat, lon in towns]}]}}


def test_township_forecast_comes_from_each_countys_own_dataset(env, monkeypatch):
    """F-D0047-089 turned out to be county level (22 locations); each county has its own township dataset, and a
    dataset that answers with another county must not be used."""
    from skyglow import pipeline, settings as settings_mod
    from skyglow.ingest.transport import TransportError

    s = settings_mod.load()
    answers = {
        "F-D0047-021": _county_payload("南投縣", [("埔里鎮", 23.97, 120.96), ("仁愛鄉", 24.03, 121.13)]),
        "F-D0047-069": _county_payload("新北市", [("八里區", 25.15, 121.40)]),
        "F-D0047-037": _county_payload("台東縣", [("成功鎮", 23.10, 121.38)]),   # spelled with 台
        "F-D0047-061": _county_payload("基隆市", [("仁愛區", 25.13, 121.74)]),   # a wrong dataset id
    }
    asked = []

    class T:
        calls: list = []

        def get_json(self, url, params):
            ds = url.rsplit("/", 1)[1]
            asked.append(ds)
            if ds not in answers:
                raise TransportError("HTTP 404")
            return answers[ds]

    cfg = s.models["providers"]["cwa"]
    ctx = pipeline.Context(s, db.connect(s.db_path), timeutil.now_ts(), T())
    mapped, status = pipeline.township_forecasts(ctx, cwa, cfg, "key")
    assert set(mapped) == {"wuling", "bali_ferry", "sanxiantai"}
    assert mapped["wuling"]["town"] == "仁愛鄉" and mapped["wuling"]["dataset"] == "F-D0047-021"
    assert mapped["wuling"]["distance_km"] > 10  # the township office, not the mountain top
    assert "預報點距" in status["sites"]["wuling"]
    assert "基隆市" in status["errors"]["datun"] and "F-D0047-029" in status["errors"]["taiping_skybridge"]
    assert sorted(asked) == sorted(set(asked)) and "F-D0047-089" not in asked

