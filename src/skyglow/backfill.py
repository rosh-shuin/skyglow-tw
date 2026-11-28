from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta

from . import db, pipeline, preflight, redact, settings as settings_mod, timeutil, windows as winmod
from .ingest import openmeteo as om
from .ingest import transport as net
from .models import registry


def fetch_archived(ctx, budget: om.Budget, kind: str, url: str, points: list[om.Point], variables: list[str],
                   models: list[str], extra: dict, date_range: tuple[str, str], init: int, use_range: bool = True):
    m = ctx.settings.models
    attempts = [(date_range, 3), (None, 0)] if use_range else [(None, 0)]
    last_error = None
    for rng, days in attempts:
        try:
            payloads, weight = om.fetch(ctx.transport, budget, url, points, variables, models, days,
                                        int(m["locations_per_request"]), extra, rng)
        except om.FetchError as exc:
            om.record(ctx.conn, ctx.settings.home, kind, url, models, variables, days, points, None, timeutil.now_ts(),
                      exc.weight, "error", None, init, str(exc)[:500])
            budget.commit(exc.weight)
            last_error = exc
            if "HTTP 400" not in str(exc):
                break
            continue
        parsed = om.parse(payloads, points, variables, models)
        om.record(ctx.conn, ctx.settings.home, kind, url, models, variables, days, points, payloads, timeutil.now_ts(),
                  weight, "ok", None, init)
        budget.commit(weight)
        return parsed
    raise RuntimeError(f"{kind}: {last_error}")


def backfill_day(ctx, budget: om.Budget, day: date, issue_hhmm: str, models: list[str], use_range: bool = True) -> dict:
    s = ctx.settings
    m = s.models
    hc = m["hindcast"]
    issue = timeutil.local_datetime_ts(day.isoformat(), issue_hhmm)
    if ctx.conn.execute("SELECT 1 FROM prediction WHERE issue_time=? AND origin='hindcast' LIMIT 1", (issue,)).fetchone():
        return {"date": day.isoformat(), "skipped": "exists"}
    if ctx.conn.execute("SELECT 1 FROM prediction WHERE origin='live' AND issue_time BETWEEN ? AND ? LIMIT 1",
                        (issue - 43200, issue + 43200)).fetchone():
        return {"date": day.isoformat(), "skipped": "live predictions exist"}
    lag = float(hc["availability_lag_hours"])
    init = om.archived_run(issue, lag, hc["run_hours"])
    ctx.now = issue
    wins = winmod.build(s.active_sites, issue, m["horizon_hours"], s.scoring)
    winmod.save(ctx.conn, wins, issue)
    lp = pipeline.lightpaths(s, wins)
    pipeline.save_lightpaths(ctx.conn, lp)
    ctx.conn.commit()
    rng = (day.isoformat(), (day + timedelta(days=2)).isoformat())
    extra = {"run": om.run_param(init), "wind_speed_unit": "ms"}
    ppts = pipeline.path_points(lp)
    data = {"models": models, "meteoblue": {}, "meteoblue_age": {}}
    data["site"] = fetch_archived(ctx, budget, "hc_site", m["single_runs_api"], pipeline.site_points(s),
                                  pipeline.site_variables(s), models, extra, rng, init, use_range)
    if ppts:
        data["path"] = fetch_archived(ctx, budget, "hc_path", m["single_runs_api"], ppts, list(m["path_hourly"]),
                                      models, {**extra, "cell_selection": "nearest"}, rng, init, use_range)
    try:
        data["aq"] = fetch_archived(ctx, budget, "hc_aq", m["air_quality_api"], pipeline.site_points(s, False) + ppts,
                                    list(m["air_quality_hourly"]), [], {"cell_selection": "nearest"}, rng, init)
    except RuntimeError as exc:
        ctx.note(f"{day}: air quality unavailable ({exc})")
    ages = {"site": round((issue - init) / 3600.0 - lag, 2)}
    n = pipeline.score(ctx, wins, lp, data, ages, origin="hindcast", calibrated=False)
    return {"date": day.isoformat(), "issue": timeutil.iso_local(issue), "run": om.run_param(init), "predictions": n}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m skyglow.backfill")
    ap.add_argument("--days", type=int, default=None)
    ap.add_argument("--start")
    ap.add_argument("--end")
    ap.add_argument("--issue", default=None)
    args = ap.parse_args(argv)
    s = settings_mod.load()
    conn = db.connect(s.db_path)
    now = timeutil.now_ts()
    registry.ensure_defaults(conn, s, now)
    db.sync_sites(conn, s.sites, now)
    conn.commit()
    hc = s.models["hindcast"]
    today = timeutil.local_date(now)
    end = date.fromisoformat(args.end) if args.end else today - timedelta(days=1)
    start = date.fromisoformat(args.start) if args.start else end - timedelta(days=(args.days or hc["default_days"]) - 1)
    ctx = pipeline.Context(s, conn, now, net.make_transport())
    models = preflight.models_in_use(conn, s)
    probe = (preflight.latest(conn) or {}).get("single_runs") or {}
    use_range = probe.get("date_range", True) is not False
    limits = s.models.get("budget") or {}
    budget = om.Budget(conn, limits, reserve_hour=float(limits.get("backfill_reserve_hour", 600)),
                       reserve_day=float(limits.get("backfill_reserve_day", 3500)))
    results = []
    day = start
    while day <= end:
        try:
            results.append(backfill_day(ctx, budget, day, args.issue or hc["issue_local"], models, use_range))
        except om.BudgetExceeded as exc:
            results.append({"date": day.isoformat(), "stopped": redact.text(str(exc))})
            break
        except Exception as exc:
            conn.rollback()
            results.append({"date": day.isoformat(), "error": redact.text(str(exc))[:300]})
        day += timedelta(days=1)
    conn.close()
    print(json.dumps({"range": [start.isoformat(), end.isoformat()], "results": results, "notes": ctx.notes},
                     ensure_ascii=False, indent=1))
    failed = [r for r in results if "error" in r]
    return 1 if failed and not any("predictions" in r for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
