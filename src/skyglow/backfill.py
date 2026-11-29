"""History replay: what the forecast would have said on past days, from archived model runs (Open-Meteo Single Runs
API, `run=` = initialisation time). Used to score the index against airport observations before enough live
forecasts exist.

It runs inside the hourly job a little at a time (`hindcast.days_per_run` days), newest day first, only for the
sunrise/sunset spots that have an airport to check against, and only while the day's call budget leaves room for the
live forecasts. A first full replay done in one go spent the hourly budget and left the first live forecast without
data (bootstrap run of 2026-11-28 11:42); this layout cannot do that.

`run()` is the same replay without the per-hour day limit, for the backfill workflow (skyglow.backfill_job): it
works out, per day and per spot, what the database already holds, replays only what is missing, and reports the
days added and the calls spent.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date, timedelta

from . import db, pipeline, preflight, redact, settings as settings_mod, timeutil, windows as winmod
from .ingest import airports
from .ingest import openmeteo as om
from .ingest import transport as net
from .models import registry

LIVE_KINDS = ("site_p:", "site_f:", "path", "aq")


def fetch_archived(ctx, budget: om.Budget, kind: str, url: str, points: list[om.Point], variables: list[str],
                   models: list[str], extra: dict, init: int) -> dict:
    m = ctx.settings.models
    # Single Runs API refuses start_date/end_date ("Parameter 'start_date' must not be set", checked 2026-11-28),
    # so the whole run is fetched.
    try:
        payloads, weight = om.fetch(ctx.transport, budget, url, points, variables, models, 0,
                                    int(m["locations_per_request"]), extra)
    except om.FetchError as exc:
        om.record(ctx.conn, ctx.settings.home, kind, url, models, variables, 0, points, None, timeutil.now_ts(),
                  exc.weight, "error", None, init, str(exc)[:500])
        budget.commit(exc.weight)
        raise RuntimeError(f"{kind}: {exc}") from exc
    parsed = om.parse(payloads, points, variables, models)
    om.record(ctx.conn, ctx.settings.home, kind, url, models, variables, 0, points, payloads, timeutil.now_ts(),
              weight, "ok", None, init)
    budget.commit(weight)
    return parsed


def replay_site_ids(ctx) -> set[str]:
    s = ctx.settings
    cfg = s.scoring.get("observations") or {}
    use, _ = airports.assign(s.active_sites, airports.network(ctx.conn, ctx.transport, ctx.now),
                             float(cfg.get("airport_max_km", 60)), float(cfg.get("airport_max_dz_m", 1500)))
    return set(use)


def plan_day(ctx, day: date, issue_hhmm: str, models: list[str], site_ids: set[str]) -> dict:
    """What replaying `day` would fetch and cost, without fetching or writing anything: the spots of `site_ids` still
    missing that day, their sunrise/sunset windows and light paths, the request points and the weighted calls."""
    s = ctx.settings
    m = s.models
    issue = timeutil.local_datetime_ts(day.isoformat(), issue_hhmm)
    todo = missing_sites(ctx.conn, issue, site_ids)
    plan: dict = {"date": day.isoformat(), "issue": issue, "missing": len(todo), "need": 0.0}
    if not todo:
        return {**plan, "skipped": "exists"}
    sites = [x for x in s.active_sites if x.id in todo]
    if not sites:
        return {**plan, "skipped": "no spot with an airport"}
    wins = [w for w in winmod.build(sites, issue, m["horizon_hours"], s.scoring) if w.is_fire]
    lp = pipeline.lightpaths(s, wins)
    keys = {pipeline.cell_key(s, x) for x in sites}
    cs = {k: c for k, c in pipeline.cells(s).items() if k in keys}
    # as in the live fetch, only the cells of high spots get the full vertical profile (two requests, not one)
    jobs = []
    for kind, prof in (("hc_site_p", True), ("hc_site_f", False)):
        points = [om.Point(k[0], k[1], c["elev"]) for k, c in sorted(cs.items()) if c["profile"] == prof]
        if points:
            jobs.append((kind, points, pipeline.site_variables(s, None, prof)))
    ppts = pipeline.path_points(lp)
    need = sum(om.request_weight(len(p), len(v), len(models), 0) for _, p, v in jobs)
    need += om.request_weight(len(ppts), len(m["path_hourly"]), len(models), 0) if ppts else 0.0
    return {**plan, "sites": sites, "wins": wins, "lp": lp, "jobs": jobs, "ppts": ppts, "need": need}


def backfill_day(ctx, budget: om.Budget, day: date, issue_hhmm: str, models: list[str], site_ids: set[str]) -> dict:
    s = ctx.settings
    m = s.models
    hc = m["hindcast"]
    p = plan_day(ctx, day, issue_hhmm, models, site_ids)
    if p.get("skipped"):
        return {"date": p["date"], "skipped": p["skipped"]}
    issue, sites, wins, lp, jobs, ppts, need = (p[k] for k in ("issue", "sites", "wins", "lp", "jobs", "ppts", "need"))
    left = budget.room()
    if need > left:  # a day half fetched would be fetched again: start only when the whole day fits
        raise om.BudgetExceeded(f"補 {day.isoformat()} 需要 {need:.0f} 次加權呼叫，回溯現在只剩 {left:.0f}（其餘留給即時預報）")
    lag = float(hc["availability_lag_hours"])
    init = om.archived_run(issue, lag, hc["run_hours"])
    ctx.now = issue
    winmod.save(ctx.conn, wins, issue)
    pipeline.save_lightpaths(ctx.conn, lp)
    ctx.conn.commit()
    extra = {"run": om.run_param(init), "wind_speed_unit": "ms"}
    cell_data: dict = {}
    for kind, points, variables in jobs:
        cell_data.update(fetch_archived(ctx, budget, kind, m["single_runs_api"], points, variables, models, extra, init))
    data = {"models": models, "meteoblue": {}, "meteoblue_age": {}, "site": {}, "aq": {}}
    for x in sites:
        k = pipeline.cell_key(s, x)
        if k in cell_data:
            data["site"][x.key] = cell_data[k]
    if ppts:
        data["path"] = fetch_archived(ctx, budget, "hc_path", m["single_runs_api"], ppts, list(m["path_hourly"]),
                                      models, {**extra, "cell_selection": "nearest"}, init)
    ages = {"site": round((issue - init) / 3600.0 - lag, 2)}
    n = pipeline.score(ctx, wins, lp, data, ages, origin="hindcast", calibrated=False)
    return {"date": day.isoformat(), "issue": timeutil.iso_local(issue), "run": om.run_param(init), "predictions": n,
            "spots": len(sites), "windows": len(wins), "weight": round(need, 1)}


REPLAY_KINDS = ("hc_",)
# Open-Meteo Single Runs API: "Archival runs are available from 2nd of April 2026 for most models" (docs page,
# read 2026-11-29). Days before it cannot be replayed.
ARCHIVE_START = date(2026, 4, 2)
FREE_TIER = {"per_minute": 600, "per_hour": 5000, "per_day": 10000}   # Open-Meteo free API, non-commercial


def quota(conn, settings, now: int) -> dict:
    """Weighted Open-Meteo calls of the last hour and 24 hours, against this project's caps and the free tier, and
    what the replay may still spend now."""
    limits = settings.models.get("budget") or {}
    rows = conn.execute("SELECT kind, weight, fetched_at FROM nwp_run WHERE fetched_at>=?", (now - 86400,)).fetchall()
    day = sum(float(r["weight"] or 0) for r in rows)
    hour = sum(float(r["weight"] or 0) for r in rows if r["fetched_at"] >= now - 3600)
    replay = sum(float(r["weight"] or 0) for r in rows if str(r["kind"]).startswith(REPLAY_KINDS))
    live = sum(float(r["weight"] or 0) for r in rows if str(r["kind"]).startswith(LIVE_KINDS))
    reserve = max(float(limits.get("backfill_reserve_day", 3500)), 1.2 * live)
    per_day, per_hour = float(limits.get("per_day", 8000)), float(limits.get("per_hour", 4000))
    room_day = per_day - reserve - replay
    room_hour = per_hour - float(limits.get("backfill_reserve_hour", 600)) - hour
    return {"at": timeutil.iso_local(now), "used_24h": round(day, 1), "used_1h": round(hour, 1),
            "replay_24h": round(replay, 1), "live_24h": round(live, 1), "other_24h": round(day - replay - live, 1),
            "cap": {"per_day": per_day, "per_hour": per_hour}, "free_tier": FREE_TIER,
            "left_24h_cap": round(per_day - day, 1), "left_24h_free": round(FREE_TIER["per_day"] - day, 1),
            "live_reserve": round(reserve, 1), "replay_per_day": round(per_day - reserve, 1),
            "replay_room_now": round(max(0.0, min(room_day, room_hour)), 1)}


def pending_plan(ctx, site_ids: set[str], days_back: int, models: list[str]) -> list[dict]:
    """Each day still missing, newest first: how many spots it lacks and the weighted calls replaying them takes
    (the same count the replay checks before it starts a day)."""
    hc = ctx.settings.models["hindcast"]
    now = ctx.now
    out = []
    try:
        for d in pending_days(ctx.conn, ctx.settings, now, site_ids, days_back):
            p = plan_day(ctx, d, hc["issue_local"], models, site_ids)
            out.append({"date": p["date"], "missing": p["missing"], "weight": round(p["need"], 1)})
    finally:
        ctx.now = now
    return out


def next_room(conn, settings, now: int, need: float) -> int | None:
    """The earliest time, within the next 24 hours, at which the replay may spend `need` weighted calls: its own
    fetches of the last 24 hours and every fetch of the last hour age out of the two counts, and the replay may start a
    day once both leave room. Assumes the live forecasts keep their present use (their reserve stays where it is now)
    and fetch nothing more in the meantime, so a live run in between can push it back a little."""
    limits = settings.models.get("budget") or {}
    q = quota(conn, settings, now)
    hour_cap = float(limits.get("per_hour", 4000)) - float(limits.get("backfill_reserve_hour", 600))
    rows = [(int(r["fetched_at"]), float(r["weight"] or 0.0), str(r["kind"]).startswith(REPLAY_KINDS)) for r in
            conn.execute("SELECT kind, weight, fetched_at FROM nwp_run WHERE fetched_at>=?", (now - 86400,))]

    def fits(t: int) -> bool:
        day = sum(w for f, w, hc in rows if hc and f > t - 86400)
        hour = sum(w for f, w, _ in rows if f > t - 3600)
        return q["replay_per_day"] - day >= need and hour_cap - hour >= need

    for t in sorted({now} | {f + 86400 for f, _, hc in rows if hc} | {f + 3600 for f, _, _ in rows if f > now - 3600}):
        if t >= now and fits(t):
            return t
    return None


def run(ctx, days_back: int | None = None, max_days: int = 0) -> dict:
    """Replay every missing day of the last `days_back` days (all of them when `max_days` is 0) until the budget
    stops it; never raises. Returns the days added, skipped and still missing, and the calls spent."""
    s = ctx.settings
    hc = s.models["hindcast"]
    now = ctx.now
    days_back = int(days_back or hc["default_days"])
    out: dict = {"days_back": days_back, "added": [], "failed": [], "stopped": None, "pending": []}
    first_fetch = ctx.conn.execute("SELECT COALESCE(MAX(fetch_id), 0) FROM nwp_run").fetchone()[0]
    try:
        site_ids = replay_site_ids(ctx)
        out["spots"] = len(site_ids)
        today = timeutil.local_date(now)
        span = [today - timedelta(days=k) for k in range(1, days_back + 1) if today - timedelta(days=k) >= ARCHIVE_START]
        out["range"] = [span[-1].isoformat(), span[0].isoformat()] if span else []
        todo = pending_days(ctx.conn, s, now, site_ids, days_back) if site_ids else []
        out["already"] = len(span) - len(todo)
        out["partial"] = sum(1 for d in todo if len(missing_sites(ctx.conn, timeutil.local_datetime_ts(
            d.isoformat(), hc["issue_local"]), site_ids)) < len(site_ids))
        if not todo:
            return out
        budget = budget_for_replay(ctx)
        models = preflight.models_in_use(ctx.conn, s)
        for day in todo[: max_days or None]:
            try:
                res = backfill_day(ctx, budget, day, hc["issue_local"], models, site_ids)
            except om.BudgetExceeded as exc:
                out["stopped"] = redact.text(str(exc))
                break
            except Exception as exc:
                ctx.conn.rollback()
                res = {"date": day.isoformat(), "error": redact.text(str(exc))[:300]}
            finally:
                ctx.now = now
            remember(ctx.conn, now, res, days_back)
            ctx.conn.commit()
            (out["failed"] if res.get("error") else out["added"]).append(res)
    except Exception as exc:
        out["error"] = redact.text(f"{type(exc).__name__}: {exc}")[:300]
    finally:
        ctx.now = now
        spent = ctx.conn.execute("SELECT COALESCE(SUM(weight), 0) FROM nwp_run WHERE fetch_id>?", (first_fetch,)).fetchone()[0]
        out["weight"] = round(float(spent), 1)
        try:
            ids = replay_site_ids(ctx)
            out["pending"] = pending_plan(ctx, ids, days_back, preflight.models_in_use(ctx.conn, s))
            if out["pending"]:
                nxt = next_room(ctx.conn, s, timeutil.now_ts(), out["pending"][0]["weight"])
                out["next_at"] = timeutil.iso_local(nxt) if nxt else None
        except Exception as exc:
            out.setdefault("error", redact.text(f"pending: {type(exc).__name__}: {exc}")[:300])
    return out


def live_weight_24h(conn, now: int) -> float:
    return sum(float(r["weight"] or 0.0) for r in
               conn.execute("SELECT kind, weight FROM nwp_run WHERE fetched_at>=?", (now - 86400,))
               if r["kind"].startswith(LIVE_KINDS))


def budget_for_replay(ctx) -> om.Budget:
    """The replay's own fetches of the last 24 hours plus the new ones must stay under `per_day` minus what the live
    forecasts need in a day (1.2 x their last 24 hours, at least `backfill_reserve_day`). In any 24-hour window the
    live fetches then keep that much, while the replay's spending can never crowd them out."""
    limits = ctx.settings.models.get("budget") or {}
    reserve_day = max(float(limits.get("backfill_reserve_day", 3500)), 1.2 * live_weight_24h(ctx.conn, ctx.now))
    return om.Budget(ctx.conn, limits, reserve_hour=float(limits.get("backfill_reserve_hour", 600)),
                     reserve_day=reserve_day, day_kinds=REPLAY_KINDS)


TRIED_KEY = "replay_tried"
RETRY_AFTER_S = 6 * 3600
MAX_TRIES = 3


def missing_sites(conn, issue: int, site_ids) -> set[str]:
    """Spots of `site_ids` with no forecast for the day issued at `issue` (a replay at that time, or a live forecast
    within 12 hours of it). Forecasts of other spots do not count: on 2026-11-29 the five old spots' replay of
    10-29..11-19 made 22 of the 30 days look done for the 96 new spots."""
    ids = sorted(site_ids or [])
    if not ids:
        return set()
    q = ",".join("?" * len(ids))
    have = {r[0] for r in conn.execute(
        f"""SELECT DISTINCT site_id FROM prediction WHERE site_id IN ({q}) AND ((origin='hindcast' AND issue_time=?)
        OR (origin='live' AND issue_time BETWEEN ? AND ?))""", (*ids, issue, issue - 43200, issue + 43200))}
    return set(ids) - have


def pending_days(conn, s, now: int, site_ids=None, days_back: int | None = None) -> list[date]:
    """Days of the last `days_back` (default `hindcast.default_days`) on which some spot of `site_ids` (default: every
    active spot) still has no forecast, newest first. A day that was replayed but gave no prediction (the archive
    lacked the run, say) counts as done; one that failed is tried again after 6 hours, at most three times, so a bad
    day cannot use up the budget run after run."""
    hc = s.models["hindcast"]
    today = timeutil.local_date(now)
    tried = db.loads(db.get_meta(conn, TRIED_KEY)) or {}
    ids = site_ids if site_ids is not None else {x.id for x in s.active_sites}
    out = []
    for k in range(1, int(days_back or hc["default_days"]) + 1):
        day = today - timedelta(days=k)
        if day < ARCHIVE_START:
            break
        issue = timeutil.local_datetime_ts(day.isoformat(), hc["issue_local"])
        done = not missing_sites(conn, issue, ids)
        t = tried.get(day.isoformat())
        if t and (not t.get("error") or t.get("tries", 1) >= MAX_TRIES or now - int(t.get("at", 0)) < RETRY_AFTER_S):
            done = True
        if not done:
            out.append(day)
    return out


def remember(conn, now: int, result: dict, keep_days: int) -> None:
    tried = db.loads(db.get_meta(conn, TRIED_KEY)) or {}
    d = result.get("date")
    if not d or result.get("skipped") == "exists":
        return
    prev = tried.get(d) or {}
    if result.get("predictions") and not result.get("error"):
        tried.pop(d, None)   # the forecasts themselves show what is done, spot by spot
    else:                    # failed, or the archive had nothing: remembered so it is not fetched run after run
        tried[d] = {"at": now, "predictions": result.get("predictions"), "error": bool(result.get("error")),
                    "tries": int(prev.get("tries", 0)) + 1}
    oldest = (timeutil.local_date(now) - timedelta(days=keep_days + 2)).isoformat()
    tried = {k: v for k, v in tried.items() if k >= oldest}
    db.set_meta(conn, TRIED_KEY, db.dumps(tried))


def step(ctx, max_days: int | None = None) -> dict:
    """A few replayed days inside the hourly job; never raises."""
    s = ctx.settings
    hc = s.models["hindcast"]
    now = ctx.now
    out: dict = {"days": [], "pending": 0}
    try:
        site_ids = replay_site_ids(ctx)
        out["sites"] = len(site_ids)
        if not site_ids:
            return out
        todo = pending_days(ctx.conn, s, now, site_ids)
        out["pending"] = len(todo)
        if not todo:
            return out
        budget = budget_for_replay(ctx)
        models = preflight.models_in_use(ctx.conn, s)
        for day in todo[: int(max_days or hc.get("days_per_run", 2))]:
            try:
                out["days"].append(backfill_day(ctx, budget, day, hc["issue_local"], models, site_ids))
            except om.BudgetExceeded as exc:
                out["stopped"] = redact.text(str(exc))
                break
            except Exception as exc:
                ctx.conn.rollback()
                out["days"].append({"date": day.isoformat(), "error": redact.text(str(exc))[:300]})
            finally:
                ctx.now = now
            remember(ctx.conn, now, out["days"][-1], int(hc["default_days"]))
            ctx.conn.commit()
        out["pending"] = len(pending_days(ctx.conn, s, now, site_ids))
    except Exception as exc:
        out["error"] = redact.text(f"{type(exc).__name__}: {exc}")[:300]
    finally:
        ctx.now = now
    db.set_meta(ctx.conn, "replay_status", db.dumps({"at": now, **out}))
    ctx.conn.commit()
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m skyglow.backfill", description="replay a few past days by hand")
    ap.add_argument("--days", type=int, default=2)
    args = ap.parse_args(argv)
    s = settings_mod.load()
    conn = db.connect(s.db_path)
    now = timeutil.now_ts()
    registry.ensure_defaults(conn, s, now)
    db.sync_sites(conn, s.sites, now)
    conn.commit()
    ctx = pipeline.Context(s, conn, now, net.make_transport())
    out = step(ctx, args.days)
    conn.close()
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 1 if out.get("error") else 0


if __name__ == "__main__":
    sys.exit(main())
