"""Model forecasts for the short-range model, as they were published.

Per spot and valid hour, from one model run: relative humidity 400 m below the spot, at it and 400 m above it
(interpolated in height between the standard levels 1000/925/850/700/600 hPa with their geopotential heights), and
low cloud cover. Only the standard levels are used because Open-Meteo's archive of past runs (Single Runs API) has no
others (975/950/900/800 hPa came back empty, checked 2026-12-05); the live forecast uses the same levels, so the model
sees the same inputs in training and in use.

Stored per (model, run, spot) as hourly arrays from the run's first hour (`nowcast_nwp`): the live forecast stores the
run it fetched; the nightly fills past runs from the archive, newest first, within the history replay's call budget.
"""
from __future__ import annotations

import math

from .. import db, redact, timeutil
from ..ingest import openmeteo as om

LEVELS = (1000, 925, 850, 700, 600)
VARS = tuple(f"{v}_{p}hPa" for p in LEVELS for v in ("relative_humidity", "geopotential_height")) + ("cloud_cover_low",)
FEATS = ("rh_below", "rh_site", "rh_above", "lcc")
OFFSET_M = 400.0
HOURS = 36            # a run is used for issues up to ~12 h after it starts, for up to 24 h ahead


def rh_at(z: list, rh: list, h: float) -> float | None:
    """Relative humidity at height `h` (m) by linear interpolation between levels (z ascending, may hold None)."""
    pts = sorted((a, b) for a, b in zip(z, rh) if a is not None and b is not None)
    if len(pts) < 2:
        return None
    if h <= pts[0][0]:
        return float(pts[0][1])
    for (z0, r0), (z1, r1) in zip(pts, pts[1:]):
        if z0 <= h <= z1:
            w = 0.0 if z1 == z0 else (h - z0) / (z1 - z0)
            return float(r0 + w * (r1 - r0))
    return float(pts[-1][1])


def features_at(series_data: dict, i: int, elev: float) -> list:
    z = [series_data.get(f"geopotential_height_{p}hPa", [None])[i] for p in LEVELS]
    rh = [series_data.get(f"relative_humidity_{p}hPa", [None])[i] for p in LEVELS]
    lcc = series_data.get("cloud_cover_low", [None])[i]
    out = [rh_at(z, rh, elev - OFFSET_M), rh_at(z, rh, elev), rh_at(z, rh, elev + OFFSET_M), lcc]
    return [None if v is None or (isinstance(v, float) and math.isnan(v)) else round(float(v), 1) for v in out]


def run_features(series: om.Series, elev: float, init_ts: int, hours: int = HOURS) -> tuple[int, dict] | None:
    """Hourly features of one run for one spot from its first hour (`init_ts`) for `hours` hours; None if the
    series does not cover the run's start."""
    times = list(series.times)
    if not times:
        return None
    idx = {t: i for i, t in enumerate(times)}
    t0 = int(init_ts)
    rows = []
    for k in range(hours):
        i = idx.get(t0 + k * 3600)
        rows.append([None] * len(FEATS) if i is None else features_at(series.data, i, elev))
    if all(v is None for r in rows for v in r):
        return None
    return t0, {f: [r[j] for r in rows] for j, f in enumerate(FEATS)}


def store(conn, model: str, init_ts: int, site_id: str, t0: int, feats: dict, origin: str) -> None:
    conn.execute("INSERT OR REPLACE INTO nowcast_nwp(model, init_ts, site_id, t0, data, origin) VALUES (?,?,?,?,?,?)",
                 (model, int(init_ts), site_id, int(t0), db.dumps(feats), origin))


def has_run(conn, model: str, init_ts: int) -> bool:
    return conn.execute("SELECT 1 FROM nowcast_nwp WHERE model=? AND init_ts=? LIMIT 1",
                        (model, int(init_ts))).fetchone() is not None


def store_live(conn, settings, data: dict, sites, model: str) -> dict:
    """The run the live forecast just used (its start from the newest site-profile fetch of `model`), once."""
    row = conn.execute("""SELECT init_time FROM nwp_run WHERE kind=? AND status='ok' AND init_time IS NOT NULL
        ORDER BY fetched_at DESC LIMIT 1""", (f"site_p:{model}",)).fetchone()
    if row is None:
        return {"stored": 0, "note": f"no site-profile fetch of {model} with a known run time"}
    init = int(row[0])
    if has_run(conn, model, init):
        return {"stored": 0, "run": timeutil.iso_local(init), "note": "already stored"}
    n = 0
    for site in sites:
        per = (data.get("site") or {}).get(site.key) or {}
        ser = per.get(model)
        if ser is None or site.elev_m is None:
            continue
        rf = run_features(ser, float(site.elev_m), init)
        if rf is not None:
            store(conn, model, init, site.id, rf[0], rf[1], "live")
            n += 1
    conn.commit()
    return {"stored": n, "run": timeutil.iso_local(init)}


def archive_points(settings, sites) -> tuple[list[om.Point], dict]:
    """The request points (the same 0.05° cells as the live fetch) of the spots, and the spots in each."""
    from .. import pipeline

    cells: dict = {}
    for site in sites:
        cells.setdefault(pipeline.cell_key(settings, site), []).append(site)
    points = [om.Point(k[0], k[1], round(sum(x.elev_m for x in v) / len(v), 1)) for k, v in sorted(cells.items())]
    return points, cells


def backfill(ctx, budget: om.Budget, sites, model: str, start_ts: int, max_weight: float, run_hours=(0, 6, 12, 18),
             lag_h: float = 6.0) -> dict:
    """Archived runs of `model` from now back to `start_ts`, newest first, skipping the ones stored; stops at
    `max_weight` weighted calls or when the budget says no. Never raises."""
    s = ctx.settings
    url = s.models["single_runs_api"]
    points, cells = archive_points(s, sites)
    out: dict = {"model": model, "added": 0, "weight": 0.0, "failed": 0, "stopped": None}
    if not points:
        return out
    w = om.request_weight(len(points), len(VARS), 1, 0)
    newest = ctx.now - int(lag_h * 3600)
    init = newest - newest % (6 * 3600)
    have = {int(r[0]) for r in ctx.conn.execute("SELECT DISTINCT init_ts FROM nowcast_nwp WHERE model=?", (model,))}
    tried = db.loads(db.get_meta(ctx.conn, f"nowcast_nwp_tried:{model}")) or {}
    todo = []
    while init >= start_ts:
        if init not in have and timeutil.to_utc(init).hour in run_hours and int(tried.get(str(init), 0)) < 2:
            todo.append(init)
        init -= 6 * 3600
    out["missing"] = len(todo)
    for init in todo:
        if out["weight"] + w > max_weight:
            out["stopped"] = f"本輪上限 {max_weight:.0f} 次加權呼叫"
            break
        try:
            payloads, weight = om.fetch(ctx.transport, budget, url, points, list(VARS), [model], 0,
                                        int(s.models["locations_per_request"]),
                                        {"run": om.run_param(init), "forecast_hours": HOURS, "cell_selection": "nearest"})
        except om.BudgetExceeded as exc:
            out["stopped"] = redact.text(str(exc))
            break
        except om.FetchError as exc:
            om.record(ctx.conn, s.home, f"hc_nowcast:{model}", url, [model], list(VARS), 0, points, None,
                      timeutil.now_ts(), exc.weight, "error", None, init, str(exc)[:300])
            budget.commit(exc.weight)
            out["weight"] += exc.weight
            out["failed"] += 1
            tried[str(init)] = int(tried.get(str(init), 0)) + 1
            continue
        om.record(ctx.conn, s.home, f"hc_nowcast:{model}", url, [model], list(VARS), 0, points, None,
                  timeutil.now_ts(), weight, "ok", None, init)
        budget.commit(weight)
        out["weight"] += weight
        try:
            parsed = om.parse(payloads, points, list(VARS), [model])
        except (ValueError, KeyError, TypeError):
            out["failed"] += 1
            tried[str(init)] = int(tried.get(str(init), 0)) + 1
            continue
        n = 0
        for p in points:
            ser = parsed.get(p.key, {}).get(model)
            if ser is None:
                continue
            for site in cells[(p.lat, p.lon)] if (p.lat, p.lon) in cells else []:
                rf = run_features(ser, float(site.elev_m), init)
                if rf is not None:
                    store(ctx.conn, model, init, site.id, rf[0], rf[1], "archive")
                    n += 1
        if n == 0:
            tried[str(init)] = int(tried.get(str(init), 0)) + 1
        else:
            out["added"] += 1
        ctx.conn.commit()
    db.set_meta(ctx.conn, f"nowcast_nwp_tried:{model}", db.dumps(tried))
    ctx.conn.commit()
    out["weight"] = round(out["weight"], 1)
    return out
