"""The hourly run end to end, on the real answers recorded on 2026-11-28 (tests/recorded.py). The spots of Taiwan's
northern tip carry the attributes the production code computed on the runner; every other spot has none and must not
be forecast."""
from __future__ import annotations

import json

from recorded import NORTH_TIP, RecordedTransport
from skyglow import db, pipeline, publish, runner, timeutil

NOW = "2026-11-28T09:17:00+08:00"


def run_hourly(settings, conn, monkeypatch, when: str):
    monkeypatch.setenv("SKYGLOW_NOW", when)
    ctx = pipeline.Context(settings, conn, timeutil.parse_iso(when), RecordedTransport())
    pipeline.hourly(ctx)
    return ctx


def test_hourly_end_to_end(settings, conn, monkeypatch):
    ctx = run_hourly(settings, conn, monkeypatch, NOW)
    assert all(v["ok"] for v in ctx.steps.values()), ctx.steps
    sites = {r[0] for r in conn.execute("SELECT DISTINCT site_id FROM prediction")}
    assert sites and sites <= set(NORTH_TIP)
    # the north tip has sunset, cloud-sea and glaze spots in the sheet, no sunrise spot
    phen = {r[0] for r in conn.execute("SELECT DISTINCT phenomenon FROM prediction")}
    assert phen == {"FIRE_SS", "SEA", "GLAZE"}
    assert conn.execute("SELECT COUNT(DISTINCT model) FROM feature_snapshot").fetchone()[0] == 3
    # per-model requests, light paths for all models in one request, aerosol at the cells
    kinds = {r[0] for r in conn.execute("SELECT kind FROM nwp_run WHERE status='ok'")}
    assert {"site_p:ecmwf_ifs025", "site_f:ncep_gfs_seamless", "path", "aq"} <= kinds

    export = settings.home / "export"
    ss = json.loads((export / "FIRE_SS.json").read_text(encoding="utf-8"))
    assert [r["region"] for r in ss["regions"]] == ["北部", "中部", "南部", "東部"]
    north = {sp["site_id"]: sp for sp in ss["regions"][0]["spots"]}
    tamsui = north["s25183_121415"]                       # 淡水漁人碼頭, 3.6 m from the terrain tiles
    assert tamsui["active"] and tamsui["elev_m"] == 3.6 and tamsui["windows"]
    w = tamsui["windows"][0]
    assert w["stage"] == "index" and w["p"] is None
    assert w["ref"] < w["peak"] < w["light_edge"]
    assert set(w["components"]) == {"canvas", "path", "overhead", "clarity", "geom"}
    assert w["members"] == ["ecmwf_ifs025", "ncep_gfs_seamless", "dwd_icon_seamless"]
    off = [sp for r in ss["regions"] for sp in r["spots"] if not sp["active"]]
    assert off and all(not sp.get("windows") for sp in off) and set(ss["no_terrain"]) >= {sp["name"] for sp in off}
    glaze = json.loads((export / "GLAZE.json").read_text(encoding="utf-8"))
    datun = next(sp for r in glaze["regions"] for sp in r["spots"] if sp["site_id"] == "s25177_121521")
    assert datun["light_index"] == 0.72 and datun["days"]
    ov = json.loads((export / "overview.json").read_text(encoding="utf-8"))
    assert set(ov["phenomena"]) == {"FIRE_SR", "FIRE_SS", "SEA", "GLAZE"}

    out = publish.build_site(settings)
    pages = ["index.html", "fire-sunrise.html", "fire-sunset.html", "sea.html", "glaze.html", "ops.html"]
    for page in pages:
        html = (out / page).read_text(encoding="utf-8")
        assert 'class="menu"' in html, page           # the drop-down menu at the top right of every page
        for target in pages[:5]:
            assert f'href="{target}"' in html, (page, target)
    assert (out / "data" / "SEA.json").exists() and (out / "data" / "overview.json").exists()

    # the next hour reuses the fetched model runs: nothing new is requested
    weights = [r[0] for r in conn.execute("SELECT weight FROM nwp_run WHERE kind NOT LIKE 'hc_%' ORDER BY fetch_id")]
    run_hourly(settings, conn, monkeypatch, "2026-11-28T10:17:00+08:00")
    assert [r[0] for r in conn.execute("SELECT weight FROM nwp_run WHERE kind NOT LIKE 'hc_%' ORDER BY fetch_id")] \
        == weights


def test_runner_logs_the_run(settings):
    assert runner.run("hourly", pipeline.hourly) == 0
    c = db.connect(settings.db_path)
    row = c.execute("SELECT status, steps FROM run_log").fetchone()
    assert row["status"] == "ok" and "score" in json.loads(row["steps"])
    m = json.loads((settings.home / "export" / "metrics.json").read_text(encoding="utf-8"))
    assert m["health"]["expected_hours_7d"] == 1
    assert m["sites_total"] == 96 and m["sites_active"] == len(NORTH_TIP)
    c.close()


def test_hourly_replays_only_when_a_whole_day_fits(settings, conn, monkeypatch):
    """The hourly run calls the nightly's replay (backfill.run, at most 2 days) only when the next missing day fits
    the budget, so on most hours its report has no replay lines."""
    from recorded import RecordedTransport
    from skyglow import backfill
    from skyglow.ingest import openmeteo as om

    calls = []
    monkeypatch.setattr(backfill, "run", lambda ctx, days_back=None, max_days=0: calls.append(max_days) or {})
    now = timeutil.parse_iso("2026-11-28T09:17:00+08:00")
    ctx = pipeline.Context(settings, conn, now, RecordedTransport())
    db.set_meta(conn, "replay_status", db.dumps({"at": now, "pending": [{"date": "2026-11-20", "weight": 437.0}]}))
    assert backfill.day_fits(ctx)                                     # nothing spent yet: 4,500 of room
    om.record(conn, settings.home, "hc_site_f", "u", [], [], 0, [om.Point(1, 1)], None, now - 7200, 4200.0, "ok", None)
    assert not backfill.day_fits(ctx)                                 # 300 of the day's 4,500 left: the day waits
    db.set_meta(conn, "replay_status", db.dumps({"at": now, "pending": []}))
    assert not backfill.day_fits(ctx)                                 # nothing missing
    conn.commit()
    rc = runner.run("hourly", pipeline.hourly)
    row = conn.execute("SELECT steps, error FROM run_log ORDER BY started_at DESC LIMIT 1").fetchone()
    assert rc == 0, row["error"]
    steps = json.loads(row["steps"])
    assert calls == [] and "replay" not in steps and "score" in steps


def test_no_terrain_means_no_forecast(bare_settings):
    """Without terrain data a spot is not forecast, and the run says so instead of inventing values. Only four zoom-12
    tiles are recorded and no zoom-10 tile (the horizon), so every spot fails its attributes."""
    import pytest

    conn = db.connect(bare_settings.db_path)
    ctx = pipeline.Context(bare_settings, conn, timeutil.parse_iso(NOW), RecordedTransport())
    with pytest.raises(RuntimeError, match="沒有任何地點有地形資料"):
        pipeline.hourly(ctx)
    st = db.loads(db.get_meta(conn, "terrain_status"))
    assert st["computed"] and st["sites"] == 0 and len(st["errors"]) == 96
    assert all("not recorded" in e for e in st["errors"].values())
    assert "tile 10/" in st["errors"]["s25183_121415"]   # its zoom-12 tile is recorded, the horizon's zoom 10 is not
    assert ctx.settings.active_sites == []
    assert conn.execute("SELECT COUNT(*) FROM prediction").fetchone()[0] == 0
    conn.close()


def test_requests_carry_units_and_cell_selection(settings, conn, monkeypatch):
    monkeypatch.setenv("SKYGLOW_NOW", NOW)
    t = RecordedTransport()
    ctx = pipeline.Context(settings, conn, timeutil.parse_iso(NOW), t)
    pipeline.hourly(ctx)
    forecast = [p for u, p in t.calls if u == settings.models["forecast_api"]]
    air = [p for u, p in t.calls if u == settings.models["air_quality_api"]]
    assert forecast and all(p["wind_speed_unit"] == "ms" for p in forecast)
    assert all(p["timeformat"] == "unixtime" and p["timezone"] == "GMT" for p in forecast + air)
    assert any("elevation" in p for p in forecast)
    assert air and all("models" not in p and "wind_speed_unit" not in p for p in air)
    assert all(p.get("cell_selection") == "nearest" for p in air)
    paths = [p for p in forecast if p.get("cell_selection") == "nearest"]
    assert paths and all(len(p["models"].split(",")) == 3 for p in paths)   # one request for all models
