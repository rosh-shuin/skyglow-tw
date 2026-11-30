"""Run reports (skyglow.runreport): every workflow run ends with goals, what succeeded or failed, what it spent and what
is left. The Open-Meteo figures come from nwp_run rows written here by hand; the hourly run uses the recorded
Open-Meteo answers (tests/data/recorded)."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from skyglow import capture, intake, pipeline, runner, runreport, timeutil
from skyglow import cameras as cammod
from skyglow.ingest import openmeteo as om
from skyglow.label import reports

NOW = "2026-11-28T09:17:00+08:00"


def _rec(conn, home, kind, ts, w):
    om.record(conn, home, kind, "u", [], [], 0, [om.Point(1, 1)], None, int(ts), w, "ok", None)


def test_openmeteo_status_counts_and_outlook(settings, conn):
    now = timeutil.parse_iso(NOW)
    _rec(conn, settings.home, "site_p:ecmwf_ifs025", now - 7200, 300.0)
    _rec(conn, settings.home, "path", now - 1800, 100.0)
    _rec(conn, settings.home, "hc_site_f", now - 3 * 3600, 500.0)
    _rec(conn, settings.home, "preflight", now - 20 * 3600, 7.8)
    _rec(conn, settings.home, "site_p:ecmwf_ifs025", now - 25 * 3600, 999.0)       # older than a day: not counted
    for k in (1, 2):
        conn.execute("INSERT INTO run_log(run_id, kind, trigger, started_at, status) VALUES (?, 'hourly', 'schedule', ?, 'ok')",
                     (f"r{k}", now - k * 3600))
    conn.commit()
    st = runreport.openmeteo_status(conn, settings, now, since=now - 3600)
    assert st["used_24h"] == pytest.approx(907.8) and st["used_1h"] == pytest.approx(100.0)
    assert st["by_kind_24h"] == {"live": 400.0, "replay": 500.0, "other": 7.8}
    assert st["left_24h_cap"] == pytest.approx(8000 - 907.8) and st["left_24h_free"] == pytest.approx(10000 - 907.8)
    assert st["left_1h_cap"] == pytest.approx(3900.0) and st["left_1h_free"] == pytest.approx(4900.0)
    assert st["hourly_runs_24h"] == 2 and st["live_per_run"] == pytest.approx(200.0)
    # the replay keeps max(3,500, 1.2 x live) away from the live forecasts; nothing says what it still needs: all of it
    assert st["replay_per_day"] == pytest.approx(4500.0) and st["replay_need"] is None
    assert st["next_24h"]["total"] == pytest.approx(400 + 4500 + 7.8)
    assert st["next_24h"]["left_free"] == pytest.approx(10000 - 4907.8)
    assert st["used_run"] == {"live": 100.0, "replay": 0.0, "other": 0.0}
    # once the backfill says nothing is missing, no replay is expected
    (settings.home / "backfill_report.json").write_text(json.dumps({"last": {"outlook": {"days_missing": 0}}}))
    assert runreport.openmeteo_status(conn, settings, now)["next_24h"]["replay"] == 0.0


def _part(name, **kw):
    p = runreport.Part(name)
    for g in kw.get("goals", []):
        p.goal(g)
    for status, target, detail in kw.get("results", []):
        p._add(status, target, detail)
    p.skipped_run = kw.get("skipped_run", False)
    return p.to_dict()


def test_compose_decides_the_outcome_and_writes_four_sections():
    a = _part("a", goals=["做 A", "做 A"], results=[("ok", "A", "好"), ("failed", "B", "壞了")])
    rep = runreport.compose("capture", [a], {"擷取": "success"}, started=0, finished=75, env={})
    assert rep["goals"] == ["做 A"] and rep["counts"] == {"ok": 1, "failed": 1, "skipped": 0} and rep["status"] == "partial"
    assert runreport.compose("capture", [a], {"擷取": "failure"}, env={})["status"] == "failed"
    assert runreport.compose("capture", [_part("a", results=[("ok", "A", "")])], env={})["status"] == "ok"
    skip = _part("g", results=[("skipped", "這個小時的預報", "已有")], skipped_run=True)
    assert runreport.compose("hourly", [skip], env={})["status"] == "skipped"
    om_status = {"as_of": "2026-11-30T07:40+08:00", "used_24h": 6921.9, "used_1h": 120.0, "cap": {"per_day": 8000, "per_hour": 4000},
                 "free": runreport.FREE_TIER, "left_24h_cap": 1078.1, "left_24h_free": 3078.1, "left_1h_cap": 3880.0,
                 "left_1h_free": 4880.0, "hourly_runs_24h": 20, "live_per_run": 214.0,
                 "next_24h": {"live": 4279.0, "replay": 2865.3, "other": 20.0, "total": 7164.3, "left_cap": 835.7,
                              "left_free": 2835.7}, "used_run": {"live": 210.5, "replay": 0.0, "other": 7.8},
                 "used_run_total": 218.3}
    gh1 = {"limit": 1000, "remaining": 976, "used": 24, "reset": 1795950000}
    env = {"GITHUB_REPOSITORY": "o/r", "GITHUB_RUN_ID": "42", "GITHUB_EVENT_NAME": "schedule", "GITHUB_ACTIONS": "true"}
    rep = runreport.compose("hourly", [a], {"預報工作": "success"}, started=0, finished=75, openmeteo=om_status,
                            github=gh1, github_used=14, env=env)
    md = runreport.markdown(rep)
    for head in ("### 本輪目標", "### 成功與失敗（成功 1、失敗 1、略過 0）", "### 消耗的額度", "### 預計剩下的額度"):
        assert head in md
    assert "- B：壞了" in md and "觸發：GitHub 排程" in md and "耗時 1 分 15 秒" in md and "/o/r/actions/runs/42" in md
    assert "Open-Meteo：本輪 218.3 次加權呼叫（即時預報 210.5、回溯 0、其他 7.8）" in md
    assert "本專案上限 8,000 內剩 1,078.1，免費版 10,000 內剩 3,078.1" in md
    assert "未來 24 小時預計用掉約 7,164.3" in md and "免費版內預計剩約 2,835.7" in md
    assert "GitHub API：本輪程式發出 14 次請求" in md and "這一小時剩 976 / 1,000" in md and "不計費" in md


def test_hourly_run_skipped_by_the_guard_still_reports(bare_settings, tmp_path):
    env = {"GUARD_SKIP": "true", "GUARD_REASON": "這個小時（07 時）已有 1 個成功或執行中的預報", "GUARD_RESULT": "success",
           "DEPLOY_RESULT": "skipped"}
    folder = tmp_path / "rep"
    rep = runreport.finish("hourly", {"判斷是否要跑": "success", "預報工作": "skipped", "發布網頁": "skipped"},
                           extra_parts=runreport.hourly_parts(env), folder=folder, upload=False, settings=bare_settings)
    assert rep["status"] == "skipped" and rep["counts"]["skipped"] == 1
    md = (folder / "report.json").read_text(encoding="utf-8")
    assert "已有 1 個成功或執行中的預報" in md
    text = runreport.markdown(rep)
    assert "Open-Meteo：本輪 0（這一輪沒有下載）" in text and "還沒有額度快照" in text


def test_every_python_run_leaves_its_report_piece(settings, conn):
    """The recorded hourly run: goals with the spot count, step results with counts, spending and what is left."""
    assert runner.run("hourly", pipeline.hourly) == 0
    folder = Path(os.environ["SKYGLOW_REPORT_DIR"])
    part = json.loads((folder / "part-hourly.json").read_text(encoding="utf-8"))
    assert part["goals"][0].startswith(f"為 {len(settings.active_sites)} 個攝影點更新")
    targets = {r["target"]: r for r in part["results"]}
    assert targets["計分"]["status"] == "ok" and targets["計分"]["detail"].endswith("筆預報")
    assert targets["下載資料"]["status"] == "ok" and "DWD ICON" in targets["下載資料"]["detail"]
    assert part["quota"]["used_run_total"] > 0 and part["quota"]["used_24h"] >= part["quota"]["used_run_total"]
    rep = runreport.finish("hourly", {"預報工作": "success"}, folder=folder, upload=False, settings=settings)
    md = runreport.markdown(rep)
    assert rep["status"] in ("ok", "partial") and f"本輪 {runreport._num(part['quota']['used_run_total'])} 次加權呼叫" in md
    assert "未來 24 小時預計用掉約" in md


def test_test_results_become_a_report_piece(tmp_path):
    xml = tmp_path / "junit.xml"
    xml.write_text("""<testsuites><testsuite name="pytest" tests="4">
<testcase classname="tests.test_a" name="test_ok1"/><testcase classname="tests.test_a" name="test_ok2"/>
<testcase classname="tests.test_b" name="test_bad"><failure message="assert 1 == 2">long trace</failure></testcase>
<testcase classname="tests.test_b" name="test_skip"><skipped message="no data"/></testcase>
</testsuite></testsuites>""", encoding="utf-8")
    p = runreport.junit_part(xml, "abcdef1234")
    got = {(r["status"], r["target"], r["detail"]) for r in p.results}
    assert ("failed", "test_b::test_bad", "assert 1 == 2") in got and ("ok", "測試通過", "2 項") in got
    assert ("skipped", "略過的測試", "1 項") in got and p.goals == ["在程式版本 abcdef1 跑全部離線測試"]


class _Sink:
    def __init__(self):
        self.files, self.lines, self.key = [Path("b1"), Path("b2")], 0, None

    def last(self):
        return {}

    def saved(self, *a):
        self.lines += 1

    def failed(self, *a):
        self.lines += 1

    def flush(self):
        pass


def test_capture_report_counts_each_camera(settings):
    cams = [c for c in cammod.load_all(settings) if cammod.active(c)][:3]
    t0 = timeutil.parse_iso("2026-11-29T20:00:00+08:00")
    plan = {"entries": [{"camera_id": c["id"], "window_id": f"{c['site_id']}|GLAZE|2026-11-29T20", "phenomenon": "GLAZE",
                         "start_ts": t0, "end_ts": t0 + 3600, "interval_s": 300} for c in cams]}
    tally = capture.Tally(_Sink())
    e = plan["entries"]
    tally.saved(cams[0], e[:1], t0, b"x")
    tally.saved(cams[0], e[:1], t0 + 300, b"x")
    tally.failed(cams[1], e[1:2], t0, RuntimeError("HTTP 404"))
    p = capture.report_part(settings, plan, t0 - 60, t0 + 3600, tally, ["2026-11-29T13:05:00Z"])
    st = [r["status"] for r in p.results]
    assert st == ["ok", "failed", "skipped"] or sorted(st) == ["failed", "ok", "skipped"]
    ok = next(r for r in p.results if r["status"] == "ok")
    assert ok["detail"] == "2 張" and "HTTP 404" in next(r for r in p.results if r["status"] == "failed")["detail"]
    assert any(ev.startswith("21:05 啟動每小時預報") for ev in p.events)   # 13:05 UTC is 21:05 in Taipei
    n_win = len({x["window_id"] for x in e})                          # cameras of one spot share its window
    assert p.used == {"thb": 3.0} and f"3 支鏡頭在 {n_win} 個事件窗" in p.goals[0]


def test_intake_marks_every_sent_row_as_reviewed(settings, tmp_path):
    path = tmp_path / "labels" / "reports.csv"
    lines = intake.parse("[skyglow] review 2026-11-30", """```csv
site_id,phenomenon,date,hour,grade,peak_time,positive_only,annotator,note
s24140_121275,GLAZE,2026-11-29,20,1,,0,web,spot check
s24140_121275,GLAZE,2026-11-29,21,,,0,web,spot check: unsure
wuling,FIRE_SS,2026-11-28,,0,,0,web,spot check
too,few
```""")[1]
    res = intake.apply_review(settings, lines, path, issue="9", now=timeutil.parse_iso(NOW))
    assert (res["added"], res["unsure"], res["rejected"], res["recorded"]) == (1, 1, 1, 3) and len(res["errors"]) == 2
    assert path.read_text(encoding="utf-8").count("\n") == 2          # header + the answered row only
    seen = reports.reviewed_ids(path.parent)
    assert seen == {"s24140_121275|GLAZE|2026-11-29T20", "s24140_121275|GLAZE|2026-11-29T21", "wuling|FIRE_SS|2026-11-28"}
    rows = (path.parent / reports.REVIEWED_FILE).read_text(encoding="utf-8").splitlines()
    assert rows[0] == ",".join(reports.REVIEWED_HEADER) and ",unsure,,9," in rows[2] and ",rejected,0,9," in rows[3]
    text = intake.summary({"action": "review", **res})
    assert "看不出來：1 筆" in text and "記為抽查過、不再列出：3 筆" in text
    p = intake.report_part({"action": "review", **res}, "9")
    assert p.goals[0].startswith("處理 Issue #9") and sum(r["status"] == "failed" for r in p.results) == 2


def test_discovery_report_per_spot(settings):
    out = {"radius_km": 3.0, "candidates": 5, "by_site": {
        "s24140_121275": {"n": 3, "ok": 2, "sky": 1, "error": ""},
        "s25160_121433": {"n": 2, "ok": 0, "sky": 0, "error": "HTTP 500"},
        "s23125_121406": {"n": 0, "ok": 0, "sky": 0, "error": ""}}}
    p = cammod.discover_part(settings, out)
    got = {r["status"]: r for r in p.results}
    assert got["ok"]["detail"] == "3 支候選，2 支抓得到畫面，1 支看得到天空" and "HTTP 500" in got["failed"]["detail"]
    assert got["skipped"]["detail"] == "附近沒有公路局鏡頭" and p.used == {"thb": 5.0}


def test_parts_keep_the_run_order_and_api_counts_stay_per_token(tmp_path):
    folder = tmp_path / "rep"
    fc = runreport.Part("hourly").goal("更新預報")
    fc.github_used = 12
    fc.save(folder)
    for p in runreport.hourly_parts({"GUARD_SKIP": "false", "GUARD_REASON": "這個小時（08 時）還沒有預報",
                                     "GUARD_RESULT": "success", "DEPLOY_RESULT": "success", "PAGE_URL": "https://x/"}):
        p.save(folder)                                           # written last, shown first and last
    parts = runreport.load_parts(folder)
    assert [p["name"] for p in parts] == ["guard", "hourly", "deploy"]
    rep = runreport.compose("hourly", parts, github={"limit": 5000, "remaining": 4990, "used": 10, "reset": 9},
                            github_used=3, env={})
    assert rep["goals"][0].startswith("判斷這個小時") and rep["goals"][-1].startswith("把新的預報發布")
    assert rep["github_used"] == 15                              # the report job's 3 + the forecast job's 12


def test_our_github_requests_are_counted_per_job(monkeypatch, tmp_path):
    monkeypatch.setenv("SKYGLOW_REPORT_DIR", str(tmp_path / "rep"))
    monkeypatch.setenv("GITHUB_JOB", "forecast")
    for url in ("https://api.github.com/repos/o/r/releases/tags/x", "https://uploads.github.com/repos/o/r/releases/1/assets",
                "https://api.github.com/rate_limit", "https://objects.githubusercontent.com/x", "https://example.org/"):
        runreport.count_github_call(url)
    assert runreport.github_calls(tmp_path / "rep") == 2         # rate_limit and other hosts are not counted
    from skyglow import state

    class _S:
        def __init__(self):
            self.headers, self.hooks = {}, {"response": []}
    gh = state.GitHub("o/r", "t", session=_S())

    class _R:
        url = "https://api.github.com/repos/o/r/releases/assets/5"
    for hook in gh.s.hooks["response"]:
        hook(_R())
    assert runreport.github_calls(tmp_path / "rep") == 3
