from __future__ import annotations

import pytest

from skyglow import db
from skyglow.ingest import openmeteo as om
from recorded import RecordedTransport, load


def test_request_weight():
    assert om.request_weight(1, 10, 1, 3) == 1.0
    assert om.request_weight(5, 47, 3, 3) == pytest.approx(70.5)
    assert om.request_weight(100, 4, 3, 3) == pytest.approx(120.0)
    assert om.request_weight(1, 5, 1, 16) == pytest.approx(16 / 14)


def test_params_mark_missing_elevation_as_nan():
    p = om.forecast_params([om.Point(25.0, 121.0, 1000), om.Point(24.0, 120.0)], ["cloud_cover_low"], ["a", "b"], 3)
    assert p["elevation"] == "1000,nan"
    assert p["models"] == "a,b"
    assert p["timeformat"] == "unixtime"
    assert "wind_speed_unit" not in p


def test_parse_multi_model_suffix_and_missing_variable():
    payload = [{"hourly": {"time": [0, 3600], "cloud_cover_low_m1": [10, 20], "cloud_cover_low_m2": [30, None]}},
               {"hourly": {"time": [0, 3600], "cloud_cover_low_m1": [1, 2], "cloud_cover_low_m2": [3, 4]}}]
    pts = [om.Point(25.0, 121.0), om.Point(24.0, 120.0)]
    out = om.parse([payload], pts, ["cloud_cover_low", "cloud_cover_mid"], ["m1", "m2"])
    s = out[pts[0].key]["m1"]
    assert s.at("cloud_cover_low", 1800) == pytest.approx(15.0)
    assert out[pts[0].key]["m2"].at("cloud_cover_low", 1800) is None
    assert s.at("cloud_cover_mid", 0) is None


def test_parse_single_model_without_suffix():
    payload = {"hourly": {"time": [0, 3600], "cloud_cover_low": [10, 20]}}
    pt = om.Point(25.0, 121.0)
    out = om.parse([payload], [pt], ["cloud_cover_low"], ["only"])
    assert out[pt.key]["only"].at("cloud_cover_low", 3600) == 20


def test_parse_rejects_wrong_location_count_and_errors():
    with pytest.raises(ValueError):
        om.parse([{"hourly": {"time": []}}], [om.Point(1, 1), om.Point(2, 2)], ["x"], [])
    with pytest.raises(ValueError):
        om.parse([{"error": True, "reason": "bad"}], [om.Point(1, 1)], ["x"], [])


def test_budget_waits_for_minute_window(env):
    conn = db.connect(":memory:")
    clock = {"t": 0.0}
    sleeps = []

    def sleeper(s):
        sleeps.append(s)
        clock["t"] += s

    b = om.Budget(conn, {"per_minute": 100, "per_hour": 1000, "per_day": 2000}, sleeper=sleeper,
                  clock=lambda: clock["t"])
    b.acquire(60)
    b.acquire(60)
    assert sleeps and clock["t"] >= 60
    with pytest.raises(om.BudgetExceeded):
        b.acquire(150)


def test_budget_respects_daily_limit(env):
    conn = db.connect(":memory:")
    from skyglow import timeutil

    om.record(conn, env, "site", "u", [], [], 3, [om.Point(1, 1)], None, timeutil.now_ts(), 1990.0, "ok", None)
    b = om.Budget(conn, {"per_minute": 500, "per_hour": 5000, "per_day": 2000})
    with pytest.raises(om.BudgetExceeded):
        b.acquire(20)


def test_fetch_chunks_requests(env):
    conn = db.connect(":memory:")
    t = RecordedTransport()
    pts = [om.Point(25.0 + i * 0.01, 121.5) for i in range(250)]
    b = om.Budget(conn, {"per_minute": 10000, "per_hour": 100000, "per_day": 100000})
    url = "https://api.open-meteo.com/v1/forecast"
    payloads, weight = om.fetch(t, b, url, pts, ["cloud_cover_low"], ["ecmwf_ifs025", "dwd_icon_seamless"], 3, 100)
    assert len(t.calls) == 3
    assert weight == pytest.approx(250.0)
    parsed = om.parse(payloads, pts, ["cloud_cover_low"], ["ecmwf_ifs025", "dwd_icon_seamless"])
    assert len(parsed) == 250


def test_record_and_load_roundtrip(env):
    conn = db.connect(":memory:")
    t = RecordedTransport()
    pts = [om.Point(25.25, 121.5, 10.0)]
    models = ["ecmwf_ifs025", "ncep_gfs_seamless"]
    payloads = [t.get_json("https://api.open-meteo.com/v1/forecast",
                           om.forecast_params(pts, ["cloud_cover_low"], models, 3))]
    fid = om.record(conn, env, "site", "x", models, ["cloud_cover_low"], 3, pts, payloads, 1, 1.0, "ok", "h")
    row = conn.execute("SELECT path FROM nwp_run WHERE fetch_id=?", (fid,)).fetchone()
    assert not row[0].startswith("/")  # stored relative to the data folder, so the folder can move
    parsed, body = om.load(row[0], env)
    assert body["models"] == models
    assert set(parsed[pts[0].key]) == set(models)


def test_recorded_ifs_answer_has_no_low_levels_and_gfs_has_them():
    """Real answers of 2026-11-28: ECMWF IFS 0.25 returns null for 975/950/900/800 hPa (hence missing_levels in
    config/models.yaml), GFS returns every level."""
    ifs = load("om_site_ecmwf_ifs025.json")[0]["hourly"]
    gfs = load("om_site_ncep_gfs_seamless.json")[0]["hourly"]
    for lev in (975, 950, 900, 800):
        assert all(v is None for v in ifs[f"relative_humidity_{lev}hPa"])
        assert any(v is not None for v in gfs[f"relative_humidity_{lev}hPa"])
    assert any(v is not None for v in ifs["relative_humidity_850hPa"])
    pt = om.Point(25.25, 121.5, 0.0)
    out = om.parse([load("om_site_ecmwf_ifs025.json")[0]], [pt], ["relative_humidity_850hPa", "relative_humidity_900hPa"],
                   ["ecmwf_ifs025"])
    series = out[pt.key]["ecmwf_ifs025"]
    t0 = series.times[0]
    assert series.at("relative_humidity_850hPa", t0) is not None
    assert series.at("relative_humidity_900hPa", t0) is None


def test_site_variables_leave_out_the_levels_a_model_lacks(settings):
    from skyglow import pipeline

    ifs = pipeline.site_variables(settings, "ecmwf_ifs025", True)
    gfs = pipeline.site_variables(settings, "ncep_gfs_seamless", True)
    assert "relative_humidity_900hPa" not in ifs and "relative_humidity_900hPa" in gfs
    assert "relative_humidity_850hPa" in ifs
    assert not any("_1000hPa" in v or "_850hPa" in v for v in pipeline.site_variables(settings, "ecmwf_ifs025", False))


def test_replay_budget_counts_only_replay_fetches(env):
    """The live fetches of the last 24 hours are not counted twice: the replay may spend per_day minus 1.2x them, minus
    what the replay itself spent."""
    from skyglow import timeutil

    conn = db.connect(":memory:")
    now = timeutil.now_ts()
    om.record(conn, env, "site_p:ecmwf_ifs025", "u", [], [], 0, [om.Point(1, 1)], None, now - 3600 * 5, 3000.0, "ok", None)
    om.record(conn, env, "hc_site_f", "u", [], [], 0, [om.Point(1, 1)], None, now - 3600 * 5, 1000.0, "ok", None)
    reserve = max(3500.0, 1.2 * 3000.0)
    b = om.Budget(conn, {"per_minute": 100000, "per_hour": 100000, "per_day": 8000}, reserve_day=reserve,
                  day_kinds=("hc_",))
    b.acquire(8000 - reserve - 1000 - 1)        # fits: 3,399 left after the replay's own 1,000
    with pytest.raises(om.BudgetExceeded):
        b.acquire(5)
    everything = om.Budget(conn, {"per_minute": 100000, "per_hour": 100000, "per_day": 8000}, reserve_day=reserve)
    with pytest.raises(om.BudgetExceeded):     # counting the live 3,000 as well would have left only 400
        everything.acquire(500)


def test_replay_starts_a_day_only_when_the_whole_day_fits(settings, conn, monkeypatch):
    """The first live run of 2026-11-28 stopped the replay half-way through a day (two of its three requests spent);
    now the day's weight is checked first."""
    from datetime import date

    from recorded import RecordedTransport
    from skyglow import backfill, pipeline, timeutil

    now = timeutil.parse_iso("2026-11-28T09:17:00+08:00")
    om.record(conn, settings.home, "hc_site_f", "u", [], [], 0, [om.Point(1, 1)], None, now - 3600 * 5, 4495.0, "ok",
              None)
    ctx = pipeline.Context(settings, conn, now, RecordedTransport())
    budget = backfill.budget_for_replay(ctx)
    assert budget.room() == pytest.approx(5.0)                 # 8,000 - 3,500 reserved - 4,495 already replayed
    with pytest.raises(om.BudgetExceeded, match="needs"):
        backfill.backfill_day(ctx, budget, date(2026, 11, 27), "09:17", list(settings.model_ids),
                              {"s25183_121415", "s25160_121433"})
    assert conn.execute("SELECT COUNT(*) FROM nwp_run WHERE kind LIKE 'hc_%'").fetchone()[0] == 1   # nothing fetched
