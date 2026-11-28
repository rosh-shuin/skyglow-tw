from __future__ import annotations

import pytest

from skyglow import db
from skyglow.ingest import openmeteo as om
from synthetic import SyntheticTransport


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
    t = SyntheticTransport()
    pts = [om.Point(20 + i * 0.01, 120.0) for i in range(250)]
    b = om.Budget(conn, {"per_minute": 10000, "per_hour": 100000, "per_day": 100000})
    payloads, weight = om.fetch(t, b, "x", pts, ["cloud_cover_low"], ["m1", "m2"], 3, 100)
    assert len(t.calls) == 3
    assert weight == pytest.approx(250.0)
    parsed = om.parse(payloads, pts, ["cloud_cover_low"], ["m1", "m2"])
    assert len(parsed) == 250


def test_record_and_load_roundtrip(env):
    conn = db.connect(":memory:")
    t = SyntheticTransport()
    pts = [om.Point(25.0, 121.0, 10.0)]
    payloads = [t.get_json("x", om.forecast_params(pts, ["cloud_cover_low"], ["m1", "m2"], 3))]
    fid = om.record(conn, env, "site", "x", ["m1", "m2"], ["cloud_cover_low"], 3, pts, payloads, 1, 1.0, "ok", "h")
    row = conn.execute("SELECT path FROM nwp_run WHERE fetch_id=?", (fid,)).fetchone()
    assert not row[0].startswith("/")  # stored relative to the data folder, so the folder can move
    parsed, body = om.load(row[0], env)
    assert body["models"] == ["m1", "m2"]
    assert set(parsed[pts[0].key]) == {"m1", "m2"}
