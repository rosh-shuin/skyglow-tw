from __future__ import annotations

import json

from skyglow.geo import sun
from skyglow import db, pipeline, publish, runner, timeutil
from synthetic import SyntheticTransport
from skyglow.models import registry
from skyglow.verify import backtest


def iso(ts: int) -> str:
    return timeutil.to_local(ts).isoformat()


def run_hourly(settings, conn, monkeypatch, when: str):
    monkeypatch.setenv("SKYGLOW_NOW", when)
    ctx = pipeline.Context(settings, conn, timeutil.parse_iso(when), SyntheticTransport())
    pipeline.hourly(ctx)
    return ctx


def test_hourly_end_to_end(settings, conn, monkeypatch):
    ctx = run_hourly(settings, conn, monkeypatch, "2026-11-18T09:17:00+08:00")
    assert all(v["ok"] for v in ctx.steps.values()), ctx.steps
    assert conn.execute("SELECT COUNT(*) FROM prediction").fetchone()[0] > 50
    phen = {r[0] for r in conn.execute("SELECT DISTINCT phenomenon FROM prediction")}
    assert phen == {"FIRE_SS", "FIRE_SR", "SEA", "GLAZE"}
    snaps = conn.execute("SELECT COUNT(DISTINCT model) FROM feature_snapshot").fetchone()[0]
    assert snaps == 3
    f = json.loads((settings.home / "export" / "forecast.json").read_text(encoding="utf-8"))
    assert {s["site_id"] for s in f["sites"]} == {"bali_ferry", "sanxiantai", "taiping_skybridge", "wuling", "datun"}
    bali = next(s for s in f["sites"] if s["site_id"] == "bali_ferry")
    item = bali["fire"][0]
    assert item["stage"] == "index" and item["p"] is None
    assert item["ref"] < item["peak"] < item["light_edge"]
    assert set(item["components"]) == {"canvas", "path", "overhead", "clarity", "geom"}
    sanxiantai = next(s for s in f["sites"] if s["site_id"] == "sanxiantai")
    sr = sanxiantai["fire"][0]
    assert sr["light_edge"] < sr["peak"] < sr["ref"]
    plan = json.loads((settings.home / "capture_plan.json").read_text(encoding="utf-8"))["entries"]
    assert plan and {e["camera_id"] for e in plan} == {"wuling_pavilion"}
    assert {e["phenomenon"] for e in plan} <= {"FIRE_SR", "FIRE_SS", "SEA"}
    for e in plan:
        if e["phenomenon"] == "SEA":
            mid = (e["start_ts"] + e["end_ts"]) // 2
            assert sun.geometric_elevation(24.137212, 121.275711, mid) >= -3
            assert e["interval_s"] == 600
    out = publish.build_site(settings)
    assert (out / "data" / "forecast.json").exists() and (out / "index.html").exists() and (out / "ops.html").exists()
    index = (out / "index.html").read_text(encoding="utf-8")
    ops = (out / "ops.html").read_text(encoding="utf-8")
    assert 'href="ops.html"' in index and 'src="app.js"' in index and 'src="ops.js"' not in index
    assert 'href="index.html"' in ops and 'src="ops.js"' in ops
    weights = [r[0] for r in conn.execute("SELECT weight FROM nwp_run ORDER BY fetch_id")]
    run_hourly(settings, conn, monkeypatch, "2026-11-18T10:17:00+08:00")
    assert [r[0] for r in conn.execute("SELECT weight FROM nwp_run ORDER BY fetch_id")] == weights
    run_hourly(settings, conn, monkeypatch, "2026-11-18T12:17:00+08:00")
    assert conn.execute("SELECT COUNT(*) FROM nwp_run WHERE kind='site'").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM nwp_run WHERE kind='aq'").fetchone()[0] == 1


def test_runner_logs_and_heartbeat(settings):
    assert runner.run("hourly", pipeline.hourly) == 0
    c = db.connect(settings.db_path)
    row = c.execute("SELECT status, steps FROM run_log").fetchone()
    assert row["status"] == "ok" and "score" in json.loads(row["steps"])
    hb = json.loads((settings.home / "heartbeat.json").read_text(encoding="utf-8"))
    assert hb["status"] == "ok"
    m = json.loads((settings.home / "export" / "metrics.json").read_text(encoding="utf-8"))
    assert m["health"]["expected_hours_7d"] == 1
    assert m["budget"]["weighted_calls_24h"] > 0
    c.close()


def label_fire_windows(conn, now: int) -> int:
    rows = conn.execute(
        """SELECT w.* FROM event_window w WHERE w.phenomenon IN ('FIRE_SS','FIRE_SR') AND w.end_ts<?""",
        (now,)).fetchall()
    latest = []
    for w in rows:
        p = conn.execute("SELECT * FROM prediction WHERE window_id=? AND issue_time<=? ORDER BY issue_time DESC LIMIT 1",
                         (w["window_id"], w["start_ts"])).fetchone()
        if p is not None and p["peak_ts"] is not None:
            latest.append((w, p))
    cut = sorted(p["score"] for _, p in latest)[len(latest) // 2]
    for w, p in latest:
        y = int(p["score"] >= cut)
        shift = 120 if w["phenomenon"] == "FIRE_SS" else -120
        conn.execute(
            """INSERT OR REPLACE INTO label(window_id, source, site_id, phenomenon, target_key, occurred, grade, peak_ts,
            quality, positive_only, annotator, note, created_at) VALUES (?,?,?,?,?,?,?,?,1.0,0,'test',NULL,?)""",
            (w["window_id"], "report", w["site_id"], w["phenomenon"], w["target_key"], y, 2 if y else 0,
             p["peak_ts"] + shift if y else None, now))
    conn.commit()
    return len(latest)


def test_learning_loop_promotes_calibrator(settings, conn, monkeypatch):
    settings.scoring["calibration"].update({"min_windows": 30, "min_positives": 8, "first_promote_min_windows": 10,
                                            "publish_max_ece": 0.25})
    settings.scoring["learning"]["delta_min_events"] = 5
    settings.scoring["ensemble"]["weight_min_windows"] = 10
    start = timeutil.parse_iso("2026-11-08T00:17:00+08:00")
    for k in range(0, 10 * 24, 3):
        run_hourly(settings, conn, monkeypatch, iso(start + k * 3600))
    now = start + 240 * 3600
    assert label_fire_windows(conn, now) >= 40

    monkeypatch.setenv("SKYGLOW_NOW", iso(now))
    ctx = pipeline.Context(settings, conn, now, SyntheticTransport())
    pipeline.nightly(ctx)
    assert all(v["ok"] for v in ctx.steps.values()), ctx.steps
    champ = registry.champion(conn, "FIRE")
    assert champ["kind"] == "logistic", ctx.notes
    assert db.loads(champ["metrics"])["bss"] > 0
    assert registry.champion(conn, "SEA")["kind"] == "index"
    phys = registry.physics_params(conn)
    assert 0.05 < phys["peak_offset_deg"] < 0.5
    assert set(phys["model_weights"]) == {"ecmwf_ifs025", "ncep_gfs_seamless", "dwd_icon_seamless"}
    assert (settings.home / "review_queue.json").exists()
    assert list((settings.home / "backup").glob("skyglow-*.sqlite"))
    assert conn.execute("SELECT COUNT(*) FROM metric_rollup WHERE phenomenon='FIRE_SS' AND lead_bucket='all'").fetchone()[0] >= 1
    m = json.loads((settings.home / "export" / "metrics.json").read_text(encoding="utf-8"))
    fire_all = m["rollup"]["FIRE_SS"]["index"]["all"]
    assert fire_all["events"]["best"]["pss"] > 0 and 0 < fire_all["events"]["best"]["threshold"] < 1
    assert fire_all["timing"]["n"] > 0 and fire_all["timing"]["hit_rate"] == 1.0
    assert fire_all["strong"]["n_windows"] == fire_all["n_windows"]
    rows = backtest.dataset(conn, ["FIRE_SS"], ["report"])
    assert rows and all(r["issue_time"] <= r["start_ts"] for r in rows)
    assert {"system_index", "persistence", "rule:canvas_x_low", "member:ecmwf_ifs025"} <= set(m["baselines"]["FIRE_SS"])
    assert m["positive_only"] == {"n": 0}
    assert m["predictions_by_origin"]["live"]["issues"] == 80

    after = run_hourly(settings, conn, monkeypatch, iso(now + 3600))
    assert all(v["ok"] for v in after.steps.values()), after.steps
    f = json.loads((settings.home / "export" / "forecast.json").read_text(encoding="utf-8"))
    assert f["stages"] == {"FIRE": "calibrated", "SEA": "index", "GLAZE": "index"}
    fire_items = [i for s in f["sites"] for i in s["fire"]]
    assert fire_items and all(i["p"] is not None and 0.0 <= i["p"] <= 1.0 for i in fire_items)
    assert all(i["p"] is None for s in f["sites"] for i in s["sea"])

    notes: list[str] = []
    assert backtest.online_update(conn, settings, now + 3600, notes) == 1
    assert "+o" in registry.champion(conn, "FIRE")["model_version"]
    assert backtest.check_rollback(conn, settings, "FIRE", now + 3600, notes) is False


def test_requests_carry_units_and_cell_selection(settings, conn, monkeypatch):
    monkeypatch.setenv("SKYGLOW_NOW", "2026-11-18T09:17:00+08:00")
    t = SyntheticTransport()
    ctx = pipeline.Context(settings, conn, timeutil.parse_iso("2026-11-18T09:17:00+08:00"), t)
    pipeline.hourly(ctx)
    forecast = [p for u, p in t.calls if u == settings.models["forecast_api"]]
    air = [p for u, p in t.calls if u == settings.models["air_quality_api"]]
    assert forecast and all(p["wind_speed_unit"] == "ms" for p in forecast)
    assert all(p["timeformat"] == "unixtime" and p["timezone"] == "GMT" for p in forecast + air)
    assert any("elevation" in p for p in forecast)
    assert air and all("models" not in p and "wind_speed_unit" not in p for p in air)
    assert all(p.get("cell_selection") == "nearest" for p in air)
