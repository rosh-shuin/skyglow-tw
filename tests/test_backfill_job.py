"""The backfill workflow's bookkeeping: what is already in the database is skipped per day and per spot, the report
says which days were added and what they cost. The Single Runs archive is not recorded, so the day replay itself is
replaced here by a stand-in that writes one forecast per missing spot and books 436 weighted calls (the measured cost
of one day on 2026-11-29); the statistics test uses constructed errors."""
from __future__ import annotations

import math
from datetime import date

import pytest

from recorded import RecordedTransport
from skyglow import backfill, backfill_job, db, pipeline, timeutil
from skyglow.ingest import openmeteo as om
from skyglow.models import physics

NOW = "2026-11-28T09:17:00+08:00"


def _stand_in(calls):
    def day(ctx, budget, d, issue_hhmm, models, site_ids):
        issue = timeutil.local_datetime_ts(d.isoformat(), issue_hhmm)
        todo = backfill.missing_sites(ctx.conn, issue, site_ids)
        if not todo:
            return {"date": d.isoformat(), "skipped": "exists"}
        need = 436.0
        if need > budget.room():
            raise om.BudgetExceeded(f"replaying {d} needs {need:.0f} weighted calls, {budget.room():.0f} left")
        calls.append((d, sorted(todo)))
        om.record(ctx.conn, ctx.settings.home, "hc_site_f", "u", models, [], 0, [om.Point(1, 1)], None,
                  timeutil.now_ts(), need, "ok", None)
        for sid in todo:
            ctx.conn.execute("""INSERT INTO prediction(issue_time, window_id, site_id, phenomenon, target_key, lead_h,
                score, spread, n_models, p_index, p_source, confidence, physics_version, calib_version, origin)
                VALUES (?,?,?,'FIRE_SS',?,8,40,5,3,0.4,'index','medium','physics-0','fire-index-0','hindcast')""",
                             (issue, f"{sid}|FIRE_SS|{d}", sid, d.isoformat()))
        ctx.conn.commit()
        return {"date": d.isoformat(), "predictions": len(todo), "spots": len(todo), "windows": len(todo),
                "weight": need}
    return day


def test_backfill_skips_what_is_there_and_reports_cost(settings, conn, monkeypatch):
    calls = []
    monkeypatch.setattr(backfill, "backfill_day", _stand_in(calls))
    ctx = pipeline.Context(settings, conn, timeutil.parse_iso(NOW), RecordedTransport())
    spots = backfill.replay_site_ids(ctx)          # from the recorded IEM airport table
    assert spots == {"s25160_121433", "s25183_121415", "s25282_121539"}

    first = backfill.run(ctx, days_back=10, max_days=3)
    assert [d["date"] for d in first["added"]] == ["2026-11-27", "2026-11-26", "2026-11-25"]
    assert first["weight"] == pytest.approx(3 * 436) and first["already"] == 0 and len(first["pending"]) == 7
    assert first["range"] == ["2026-11-18", "2026-11-27"]

    second = backfill.run(ctx, days_back=10, max_days=2)    # newest missing days next, nothing fetched twice
    assert [d["date"] for d in second["added"]] == ["2026-11-24", "2026-11-23"] and second["already"] == 3
    assert [d for d, _ in calls].count(date(2026, 11, 27)) == 1

    # a spot added later is replayed alone on the days the others already have
    monkeypatch.setattr(backfill, "replay_site_ids", lambda c: spots | {"s25177_121521"})
    calls.clear()
    third = backfill.run(ctx, days_back=10, max_days=1)
    assert calls == [(date(2026, 11, 27), ["s25177_121521"])] and third["added"][0]["spots"] == 1


def test_backfill_stops_at_the_budget_and_says_how_much_is_left(settings, conn, monkeypatch):
    monkeypatch.setattr(backfill, "backfill_day", _stand_in([]))
    now = timeutil.parse_iso(NOW)
    # the live forecasts used 3,000 today: the replay keeps 8,000 - max(3,500, 3,600) = 4,400, minus the hour's limit
    om.record(conn, settings.home, "site_p:ecmwf_ifs025", "u", [], [], 0, [om.Point(1, 1)], None, now - 7200, 3000.0,
              "ok", None)
    ctx = pipeline.Context(settings, conn, now, RecordedTransport())
    out = backfill.run(ctx, days_back=30, max_days=0)
    q = backfill.quota(conn, settings, timeutil.now_ts())
    assert out["stopped"] and "needs 436" in out["stopped"]
    assert len(out["added"]) == 7                          # 7 x 436 = 3,052 fits the hour (4,000 - 600 - 0)
    assert q["replay_24h"] == pytest.approx(7 * 436) and q["live_24h"] == 3000.0
    assert q["left_24h_cap"] == pytest.approx(8000 - 3000 - 7 * 436) and q["free_tier"]["per_day"] == 10000


def test_job_report_lists_days_quota_and_learning(settings, conn, monkeypatch):
    monkeypatch.setattr(backfill, "backfill_day", _stand_in([]))
    ctx = pipeline.Context(settings, conn, timeutil.parse_iso(NOW), RecordedTransport())
    rep = backfill_job.job(ctx, days_back=5, max_days=2, learn=True)
    assert [d["date"] for d in rep["replay"]["added"]] == ["2026-11-27", "2026-11-26"]
    assert rep["outlook"]["days_missing"] == 3 and rep["outlook"]["weight_per_day"] == 436.0
    assert set(rep["calibration"]) == {"FIRE", "SEA", "GLAZE"} and "weights_after" in rep
    md = backfill_job.markdown(rep)
    assert "| 2026-11-27 |" in md and "這次用掉：872.0" in md and "還缺 3 天" in md and "免費版上限 10000" in md
    saved = db.loads((settings.home / backfill_job.REPORT_FILE).read_text(encoding="utf-8"))
    assert saved["last"]["started"] == rep["started"] and len(saved["runs"]) == 1


def test_weights_move_only_by_what_the_data_support():
    # 12 days, 4 windows a day; B is as good as A give or take noise, C is worse by 0.1 every day
    per_window, days = [], []
    for d in range(12):
        for k in range(4):
            noise = 0.02 * (1 if (d + k) % 2 else -1)
            per_window.append({"A": 0.10, "B": 0.10 + noise, "C": 0.20})
            days.append(f"2026-11-{d + 1:02d}")
    briers, _ = physics.paired_briers(per_window, 30)
    gaps = physics.weight_gaps(per_window, days, briers, n_boot=500)
    assert gaps["A"] == [0.0, 0.0, 0.0]
    assert gaps["B"][1] <= 0 <= gaps["B"][2]               # within noise: no weight change
    assert gaps["C"][1] == pytest.approx(0.1)              # worse every day: loses weight by the supported gap
    w = {m: math.exp(-max(0.0, gaps[m][1]) / 0.02) for m in briers}
    assert w["A"] == w["B"] == 1.0 and w["C"] == pytest.approx(math.exp(-5))
    # one morning's windows are one sample: resampling days gives no interval wider than that day
    one = physics.weight_gaps(per_window[:4], days[:4], physics.paired_briers(per_window[:4], 1)[0], n_boot=200)
    assert one["C"][1] == one["C"][2]


def test_weights_stay_when_the_windows_come_from_too_few_days(settings, conn):
    from skyglow.models import registry

    notes = []
    registry.ensure_defaults(conn, settings, timeutil.parse_iso(NOW))
    physics.learn(conn, settings, timeutil.parse_iso(NOW), notes)
    assert not any("更新" in n for n in notes)              # nothing labelled yet: no change
