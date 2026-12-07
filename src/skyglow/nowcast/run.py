"""Hourly, nightly and backfill entry points of the short-range cloud-sea model.

- hourly (inside the forecast run, never fails it): satellite scans of the last few hours, the live model run's
  inputs, and the probabilities for the next 24 hours from the trained model;
- nightly (inside the nightly learning): missing satellite hours of the last days, past model runs from the archive
  within the replay's call budget, then retraining and the per-lead checks;
- `python -m skyglow.nowcast.run sat-range`: satellite history for a span of hours, written to a file (the backfill
  workflow runs it in parallel jobs); `merge` puts such files into the database; `train` retrains on demand.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .. import db, redact, timeutil
from . import model as mdl
from . import hours, nwp, sat

PHEN = ("SEA", "GLAZE")
TRUTH_SOURCES = {"report": 3, "webcam_sea": 2, "webcam_glaze": 2}
MODEL_KEY = "nowcast_model"
ARCHIVE_START = int(datetime(2026, 4, 2, tzinfo=timezone.utc).timestamp())   # Open-Meteo Single Runs archive
STATUS_KEY = "nowcast_status"
TRAIN_KEY = "nowcast_train"


def cfg_of(settings) -> dict:
    base = {"model": "dwd_icon_seamless", "sat_hours_back": 4, "gapfill_hours": 48, "gapfill_days": 3,
            "nwp_share": 0.7, "nwp_max_weight": 3000, "nwp_backfill_days": 45, "keep_pred_days": 30}
    return {**base, **{k: v for k, v in ((settings.scoring.get("nowcast") or {}).items()) if not isinstance(v, dict)}}


def sites_of(settings) -> list:
    return [s for s in settings.active_sites if set(PHEN) & set(s.phenomena) and s.elev_m is not None]


def session():
    import requests

    s = requests.Session()
    s.headers["User-Agent"] = "skyglow-tw (github.com/rosh-shuin/skyglow-tw)"
    return s


# ---------- satellite ----------

def save_sat(conn, hour_ts: int, feats: dict, stats: dict, now: int) -> int:
    n = 0
    for sid, f in feats.items():
        conn.execute(f"""INSERT OR REPLACE INTO nowcast_sat(site_id, ts, scan_ts, {", ".join(sat.FIELDS)})
            VALUES (?,?,?,{",".join("?" * len(sat.FIELDS))})""",
                     (sid, int(hour_ts), f.get("scan_ts"), *[f.get(k) for k in sat.FIELDS]))
        n += 1
    status = "missing" if stats.get("missing") else "ok" if n else "empty"
    conn.execute("INSERT OR REPLACE INTO nowcast_sat_hour(ts, status, n_sites, bytes, seconds, at) VALUES (?,?,?,?,?,?)",
                 (int(hour_ts), status, n, stats.get("bytes"), stats.get("s"), now))
    return n


def sat_hours(conn, settings, hours: list[int], now: int, deadline: float | None = None, log=None,
              limit: int | None = None) -> dict:
    """Read the scans of `hours` (UTC, on the hour) not done yet, newest first, at most `limit`; a scan not on AWS
    yet is tried again later."""
    cfg = sat.cfg_of(settings)
    sites = sites_of(settings)
    done = {int(r[0]) for r in conn.execute("SELECT ts FROM nowcast_sat_hour WHERE status IN ('ok','missing')")}
    todo = sorted((h for h in hours if h not in done), reverse=True)[:limit]
    out = {"asked": len(hours), "todo": len(todo), "ok": 0, "missing": 0, "bytes": 0, "errors": []}
    if not todo or not sites:
        return out
    sess = session()
    win = geoms = None
    for h in todo:
        if deadline is not None and time.monotonic() > deadline:
            out["stopped"] = "time"
            break
        try:
            feats, win, geoms, st = sat.extract(sess, h, sites, cfg, win, geoms)
        except Exception as exc:
            out["errors"].append(f"{timeutil.iso_local(h)}: {type(exc).__name__}: {str(exc)[:120]}")
            continue
        if st.get("missing"):
            if now - h > 6 * 3600:      # still not there after six hours: the archive skipped it
                save_sat(conn, h, {}, st, now)
                out["missing"] += 1
            continue
        save_sat(conn, h, feats, st, now)
        out["ok"] += 1
        out["bytes"] += int(st.get("bytes") or 0)
        conn.commit()
        if log:
            log(f"satellite {timeutil.iso_local(h)}: {len(feats)} spots, {st.get('bytes', 0) / 1e6:.1f} MB, {st.get('s')} s")
    conn.commit()
    return out


# ---------- data for the model ----------

def pairs_of(conn) -> dict:
    """{site_id: (up station, down station)} from the newest station pick of the hourly run: the automatic-station
    pair when there is one, else the staffed pair."""
    picks = (db.loads(db.get_meta(conn, "cwa_obs_status", "") or "null") or {}).get("sites") or {}
    out = {}
    for sid, roles in picks.items():
        for a, b in (("up", "down"), ("up_m", "down_m")):
            up, down = roles.get(a), roles.get(b)
            if up and down and up.get("id") != down.get("id"):
                out[sid] = (up, down)
                break
    return out


def station_series(conn, station_ids, h0: int, H: int, tol_s: int = 2400) -> dict:
    """{station_id: {"rh": [H], "t": [H]}}: the stored observation nearest to each hour, within `tol_s`."""
    import bisect

    out = {}
    if not station_ids:
        return out
    marks = ",".join("?" * len(station_ids))
    recs: dict = {}
    for r in conn.execute(f"""SELECT station_id, ts, data FROM obs WHERE source!='metar' AND station_id IN ({marks})
            AND ts BETWEEN ? AND ? ORDER BY ts""", (*station_ids, h0 - tol_s, h0 + H * 3600 + tol_s)):
        d = db.loads(r["data"]) or {}
        recs.setdefault(r["station_id"], []).append((int(r["ts"]), d.get("rh"), d.get("t")))
    for sid, lst in recs.items():
        ts = [x[0] for x in lst]
        rh = np.full(H, np.nan)
        t = np.full(H, np.nan)
        for j in range(H):
            hour = h0 + j * 3600
            i = bisect.bisect_left(ts, hour)
            best = None
            for k in (i - 1, i):
                if 0 <= k < len(ts) and abs(ts[k] - hour) <= tol_s and lst[k][1] is not None:
                    if best is None or abs(ts[k] - hour) < abs(ts[best] - hour):
                        best = k
            if best is not None:
                rh[j] = float(lst[best][1])
                if lst[best][2] is not None:
                    t[j] = float(lst[best][2])
        out[sid] = {"rh": rh, "t": t}
    return out


def load_data(conn, settings, site_ids: list[str], model_id: str, lag_h: float, start: int | None = None,
              end: int | None = None) -> mdl.Data | None:
    mcfg = mdl.cfg_of(settings)
    marks = ",".join("?" * len(site_ids))
    if start is None:
        row = conn.execute(f"""SELECT MIN(ts) FROM obs WHERE source!='metar' AND station_id IN
            (SELECT station_id FROM station)""").fetchone()
        first_sat = conn.execute(f"SELECT MIN(ts) FROM nowcast_sat WHERE site_id IN ({marks})", site_ids).fetchone()[0]
        cands = [x for x in (row[0] if row else None, first_sat) if x is not None]
        if not cands:
            return None
        start = min(cands)
    if end is None:
        end = max(x for x in (conn.execute("SELECT MAX(ts) FROM obs WHERE source!='metar'").fetchone()[0],
                              conn.execute("SELECT MAX(ts) FROM nowcast_sat").fetchone()[0], start) if x is not None)
    h0 = int(start) - int(start) % 3600
    H = (int(end) - h0) // 3600 + 1
    S = len(site_ids)
    si = {s: i for i, s in enumerate(site_ids)}
    # stations
    pairs = pairs_of(conn)
    need = sorted({x["id"] for sid in site_ids if sid in pairs for x in pairs[sid]})
    series = station_series(conn, need, h0, H)
    st = {f: np.full((S, H), np.nan) for f in mdl.ST_FIELDS}
    dz = np.zeros(S)
    for sid in site_ids:
        if sid not in pairs:
            continue
        up, down = pairs[sid]
        i = si[sid]
        su, sd = series.get(up["id"]), series.get(down["id"])
        if su is not None:
            st["up_rh"][i], st["up_t"][i] = su["rh"], su["t"]
        if sd is not None:
            st["down_rh"][i], st["down_t"][i] = sd["rh"], sd["t"]
        dz[i] = float(up.get("elev_m") or 0) - float(down.get("elev_m") or 0)
    cond, ok, wet = mdl.station_truth(st, mcfg)
    st["cond"], st["dz"], st["ok"], st["wet"] = cond, dz, ok, wet
    # satellite
    sat_arr = {f: np.full((S, H), np.nan) for f in mdl.SAT_FIELDS}
    for r in conn.execute(f"SELECT * FROM nowcast_sat WHERE site_id IN ({marks}) AND ts BETWEEN ? AND ?",
                          (*site_ids, h0, h0 + (H - 1) * 3600)):
        j = (int(r["ts"]) - h0) // 3600
        for f in mdl.SAT_FIELDS:
            v = r[f]
            sat_arr[f][si[r["site_id"]], j] = np.nan if v is None else float(v)
    # truth: human report > camera judge > trusted station pair
    y = np.where(ok[:, None], cond, np.nan)
    src = np.where(np.isnan(y), 0, 1).astype(np.int8)
    for r in conn.execute(f"""SELECT l.site_id, w.start_ts, l.source, l.occurred FROM label l JOIN event_window w
            ON w.window_id=l.window_id WHERE l.phenomenon IN ('SEA','GLAZE') AND l.site_id IN ({marks})""", site_ids):
        code = TRUTH_SOURCES.get(r["source"])
        j = (int(r["start_ts"]) - h0) // 3600
        if code is None or not 0 <= j < H:
            continue
        i = si[r["site_id"]]
        if code >= src[i, j]:
            y[i, j] = 1.0 if r["occurred"] else 0.0
            src[i, j] = code
    # model runs as published
    runs = sorted({int(r[0]) for r in conn.execute(
        f"SELECT DISTINCT init_ts FROM nowcast_nwp WHERE model=? AND site_id IN ({marks}) AND init_ts>=? AND init_ts<=?",
        (model_id, *site_ids, h0 - 2 * 86400, h0 + H * 3600))})
    K = nwp.HOURS
    feats = {f: np.full((S, len(runs), K), np.nan) for f in nwp.FEATS}
    ri = {t: k for k, t in enumerate(runs)}
    if runs:
        for r in conn.execute(f"""SELECT init_ts, site_id, t0, data FROM nowcast_nwp WHERE model=? AND site_id IN ({marks})
                AND init_ts>=? AND init_ts<=?""", (model_id, *site_ids, runs[0], runs[-1])):
            k = ri.get(int(r["init_ts"]))
            if k is None:
                continue
            d = db.loads(r["data"]) or {}
            off = (int(r["t0"]) - int(r["init_ts"])) // 3600
            for f in nwp.FEATS:
                vals = d.get(f) or []
                arr = np.array([np.nan if v is None else float(v) for v in vals], dtype=float)
                m = min(len(arr), K - off)
                if m > 0 and off >= 0:
                    feats[f][si[r["site_id"]], k, off:off + m] = arr[:m]
    return mdl.Data(list(site_ids), h0, st, sat_arr, y, src, np.array(runs, dtype=np.int64), feats, float(lag_h))


# ---------- training ----------

def train(conn, settings, now: int, log=print) -> dict:
    cfg = cfg_of(settings)
    mcfg = mdl.cfg_of(settings)
    sites = sites_of(settings)
    d = load_data(conn, settings, [s.id for s in sites], cfg["model"], float(mcfg["lag_h"]))
    if d is None:
        return {"skipped": "no observations yet"}
    days = d.hours / 24.0
    if days < float(mcfg["min_days"]):
        return {"skipped": f"only {days:.1f} days of data (need {mcfg['min_days']})"}
    t0 = time.monotonic()
    span = hours.sea_span(settings.scoring)
    learn, pages = hours.masks(sites, d.sites, d.h0, d.hours, span)
    m = mdl.train(d, mcfg, log=log, learn=learn, pages=pages)
    m["sea_span_h"] = list(span)
    names = {s.id: s.name for s in sites}
    wet = d.st["wet"]
    m.update(trained_at=now, nwp_model=cfg["model"], seconds=round(time.monotonic() - t0, 1), runs=int(len(d.runs)),
             truth={"station": int((d.src == 1).sum()), "camera": int((d.src == 2).sum()),
                    "human": int((d.src == 3).sum()), "positive": int(np.nansum(d.y)),
                    "learn": int((~np.isnan(d.y) & learn).sum()), "learn_positive": int(np.nansum(np.where(learn, d.y, 0))),
                    "pages": {k: {"spots": int(v.any(axis=1).sum()), "n": int((~np.isnan(d.y) & v).sum()),
                                  "positive": int(np.nansum(np.where(v, d.y, 0)))} for k, v in pages.items()}},
             pairs={"trusted": int(d.st["ok"].sum()),
                    "untrusted": [{"site_id": sid, "name": names.get(sid, sid), "wet": round(float(wet[i]), 3)}
                                  for i, sid in enumerate(d.sites) if not d.st["ok"][i] and not np.isnan(wet[i])],
                    "none": [names.get(sid, sid) for i, sid in enumerate(d.sites) if np.isnan(wet[i])]},
             thresholds={k: mcfg[k] for k in ("down_rh", "up_rh", "rh_gap", "chronic", "hit_p")})
    m["version"] = "nowcast-" + timeutil.to_utc(now).strftime("%Y%m%d%H") + "-" + hashlib.sha1(
        json.dumps(m["leads"], sort_keys=True).encode()).hexdigest()[:6]
    usable = sum(1 for v in m["leads"].values() if "coef" in v)
    if usable:
        db.set_meta(conn, MODEL_KEY, db.dumps(m))
    db.set_meta(conn, TRAIN_KEY, db.dumps({"at": now, "version": m["version"], "days": m["days"], "runs": m["runs"],
                                           "seconds": m["seconds"], "truth": m["truth"], "leads": usable}))
    conn.commit()
    return {"version": m["version"], "days": m["days"], "runs": m["runs"], "leads": usable, "seconds": m["seconds"],
            "truth": m["truth"]}


# ---------- live ----------

def predict_now(conn, settings, now: int) -> dict:
    model = db.loads(db.get_meta(conn, MODEL_KEY)) or {}
    if not model.get("leads"):
        return {"skipped": "no trained model yet"}
    active = {s.id for s in sites_of(settings)}
    ids = [s for s in model["sites"] if s in active]
    if not ids:
        return {"skipped": "no spot of the model is active"}
    # the data hour: observations of hour i count as usable from i:30 (as in training)
    hour = (now - 1800) - (now - 1800) % 3600
    start, end = hour - 8 * 3600, hour + 26 * 3600
    d = load_data(conn, settings, ids, model.get("nwp_model", "dwd_icon_seamless"), float(model.get("lag_h", 5.5)),
                  start, end)
    if d is None:
        return {"skipped": "no satellite data in the last hours"}
    i = (hour - d.h0) // 3600
    msite = {s: k for k, s in enumerate(model["sites"])}
    sidx = np.array([msite[s] for s in ids])
    n = 0
    version = model.get("version", "nowcast")
    basis = {}
    for h in range(1, int(len(model["leads"])) + 1):
        X, _, _, _ = mdl.design(d, h, None, np.array([i]))
        got = mdl.predict_lead(model, h, X[:, 0, :], sidx)
        if got is None:
            continue
        p, pc, used = got
        basis[used] = basis.get(used, 0) + 1
        tgt = hour + h * 3600
        for k, sid in enumerate(ids):
            conn.execute("""INSERT OR REPLACE INTO nowcast_pred(issue_time, site_id, target_ts, lead_h, p, model_version,
                basis, p_clim) VALUES (?,?,?,?,?,?,?,?)""",
                         (now, sid, tgt, h, round(float(p[k]), 4), version, used, round(float(pc[k]), 4)))
            n += 1
    sat_ts = conn.execute(f"SELECT MAX(ts) FROM nowcast_sat WHERE site_id IN ({','.join('?' * len(ids))})", ids).fetchone()[0]
    conn.commit()
    return {"predictions": n, "spots": len(ids), "version": version, "leads_by_basis": basis,
            "satellite_hour": timeutil.iso_local(sat_ts) if sat_ts else None}


def hourly(ctx, data: dict) -> dict:
    """Never raises: what failed is reported in the result (and in meta nowcast_status)."""
    s, conn, now = ctx.settings, ctx.conn, ctx.now
    cfg = cfg_of(s)
    out: dict = {"at": now}
    hour = now - now % 3600
    try:
        out["satellite"] = sat_hours(conn, s, [hour - k * 3600 for k in range(int(cfg["sat_hours_back"]), -1, -1)], now,
                                     deadline=time.monotonic() + 240)
    except Exception as exc:
        out["satellite"] = {"error": redact.text(f"{type(exc).__name__}: {exc}")[:300]}
    try:
        out["nwp"] = nwp.store_live(conn, s, data, sites_of(s), cfg["model"])
    except Exception as exc:
        out["nwp"] = {"error": redact.text(f"{type(exc).__name__}: {exc}")[:300]}
    try:
        out["predict"] = predict_now(conn, s, now)
    except Exception as exc:
        conn.rollback()
        out["predict"] = {"error": redact.text(f"{type(exc).__name__}: {exc}")[:300]}
    db.set_meta(conn, STATUS_KEY, db.dumps(out))
    conn.commit()
    return out


def nightly(ctx, log=print) -> dict:
    from .. import backfill

    s, conn, now = ctx.settings, ctx.conn, ctx.now
    cfg = cfg_of(s)
    out: dict = {"at": now}
    hour = now - now % 3600
    try:   # satellite hours the hourly runs missed (GitHub's schedule skips some)
        span = int(cfg["gapfill_days"]) * 24
        out["satellite"] = sat_hours(conn, s, [hour - k * 3600 for k in range(span, 0, -1)], now,
                                     deadline=time.monotonic() + 900, limit=int(cfg["gapfill_hours"]))
    except Exception as exc:
        out["satellite"] = {"error": redact.text(f"{type(exc).__name__}: {exc}")[:300]}
    try:   # past model runs, newest first, within the replay's budget
        budget = backfill.budget_for_replay(ctx)
        room = budget.room() * float(cfg["nwp_share"])
        out["nwp"] = nwp.backfill(ctx, budget, sites_of(s), cfg["model"],
                                  max(ARCHIVE_START, now - int(cfg["nwp_backfill_days"]) * 86400),
                                  min(room, float(cfg["nwp_max_weight"])))
    except Exception as exc:
        conn.rollback()
        out["nwp"] = {"error": redact.text(f"{type(exc).__name__}: {exc}")[:300]}
    try:
        out["train"] = train(conn, s, now, log=log)
    except Exception as exc:
        conn.rollback()
        out["train"] = {"error": redact.text(f"{type(exc).__name__}: {exc}")[:300]}
    if out["train"].get("version"):
        try:   # issue again with the new model, so the page's numbers and its checks come from the same model
            out["predict"] = predict_now(conn, s, now)
            st = db.loads(db.get_meta(conn, STATUS_KEY)) or {}
            st["predict"] = out["predict"]
            db.set_meta(conn, STATUS_KEY, db.dumps(st))
        except Exception as exc:
            conn.rollback()
            out["predict"] = {"error": redact.text(f"{type(exc).__name__}: {exc}")[:300]}
    try:
        keep = now - int(cfg["keep_pred_days"]) * 86400
        conn.execute("DELETE FROM nowcast_pred WHERE issue_time<?", (keep,))
        # after two days keep the leads people plan with: every hour up to 6 h, then 8..24 every few hours
        conn.execute("""DELETE FROM nowcast_pred WHERE issue_time<? AND lead_h>6 AND lead_h NOT IN (8,10,12,15,18,21,24)""",
                     (now - 2 * 86400,))
        conn.commit()
    except Exception as exc:
        out["prune"] = {"error": redact.text(str(exc))[:200]}
    db.set_meta(conn, "nowcast_nightly", db.dumps(out))
    conn.commit()
    return out


def backfill_job(ctx, days: int, sat_minutes: float, nwp_weight: float) -> dict:
    """On demand (nowcast workflow): satellite hours and archived model runs of the last `days` days that are
    missing, then retraining. Holds the state, so it runs in the state's concurrency group."""
    from .. import backfill
    from ..pipeline import Step

    s, conn, now = ctx.settings, ctx.conn, ctx.now
    cfg = cfg_of(s)
    hour = now - now % 3600
    start = hour - int(days) * 86400
    out: dict = {"at": now, "days": days}
    with Step(ctx, "nowcast_satellite", fatal=False):
        out["satellite"] = sat_hours(conn, s, list(range(start, hour + 3600, 3600)), now,
                                     deadline=time.monotonic() + sat_minutes * 60, log=print)
    with Step(ctx, "nowcast_nwp", fatal=False):
        budget = backfill.budget_for_replay(ctx)
        out["nwp"] = nwp.backfill(ctx, budget, sites_of(s), cfg["model"], max(ARCHIVE_START, start - 86400),
                                  min(budget.room(), float(nwp_weight)))
    with Step(ctx, "nowcast_train", fatal=False):
        out["train"] = train(conn, s, now)
    with Step(ctx, "nowcast_predict", fatal=False):
        out["predict"] = predict_now(conn, s, now)
        st = db.loads(db.get_meta(conn, STATUS_KEY)) or {}
        st["predict"] = out["predict"]
        db.set_meta(conn, STATUS_KEY, db.dumps(st))
    db.set_meta(conn, "nowcast_backfill", db.dumps(out))
    conn.commit()
    ctx.facts["nowcast"] = out
    print(json.dumps(out, ensure_ascii=False, default=str)[:4000])
    return out


# ---------- satellite history in parallel jobs ----------

def sat_range(settings, start: int, end: int, out_path: Path, deadline_s: float, log=print) -> dict:
    """Satellite features of every hour in [start, end] (UTC) into a gzip JSON-lines file, no database needed."""
    cfg = sat.cfg_of(settings)
    sites = sites_of(settings)
    sess = session()
    win = geoms = None
    t_end = time.monotonic() + deadline_s
    stats = {"hours": 0, "ok": 0, "missing": 0, "errors": 0, "bytes": 0}
    with gzip.open(out_path, "wt", encoding="utf-8") as f:
        h = start - start % 3600
        while h <= end and time.monotonic() < t_end:
            stats["hours"] += 1
            try:
                feats, win, geoms, st = sat.extract(sess, h, sites, cfg, win, geoms)
            except Exception as exc:
                stats["errors"] += 1
                log(f"{timeutil.iso_local(h)}: {type(exc).__name__}: {str(exc)[:160]}")
                h += 3600
                continue
            if st.get("missing"):
                stats["missing"] += 1
            else:
                stats["ok"] += 1
                stats["bytes"] += int(st.get("bytes") or 0)
            f.write(json.dumps({"ts": h, "stats": st, "feats": feats}, separators=(",", ":")) + "\n")
            if stats["hours"] % 24 == 0:
                log(f"{timeutil.iso_local(h)} done: {stats}")
            h += 3600
    stats["last"] = h - 3600
    return stats


def merge(conn, paths: list[Path], now: int) -> dict:
    n_h = n_rows = 0
    for p in paths:
        with gzip.open(p, "rt", encoding="utf-8") as f:
            for line in f:
                rec = json.loads(line)
                n_rows += save_sat(conn, int(rec["ts"]), rec.get("feats") or {}, rec.get("stats") or {}, now)
                n_h += 1
        conn.commit()
    return {"hours": n_h, "rows": n_rows}


def main(argv: list[str] | None = None) -> int:
    from .. import settings as settings_mod

    ap = argparse.ArgumentParser(prog="python -m skyglow.nowcast.run")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a1 = sub.add_parser("sat-range")
    a1.add_argument("--start", required=True, help="UTC, YYYY-MM-DDTHH")
    a1.add_argument("--end", required=True)
    a1.add_argument("--out", required=True)
    a1.add_argument("--max-minutes", type=float, default=330)
    a2 = sub.add_parser("merge")
    a2.add_argument("paths", nargs="+")
    sub.add_parser("train")
    a4 = sub.add_parser("backfill")
    a4.add_argument("--days", type=int, default=21)
    a4.add_argument("--sat-minutes", type=float, default=45)
    a4.add_argument("--nwp-weight", type=float, default=3000)
    args = ap.parse_args(argv)
    if args.cmd == "backfill":
        from ..runner import run as run_job

        return run_job("nowcast", lambda ctx: backfill_job(ctx, args.days, args.sat_minutes, args.nwp_weight))
    s = settings_mod.load()
    if args.cmd == "sat-range":
        def ts(x):
            return int(datetime.strptime(x, "%Y-%m-%dT%H").replace(tzinfo=timezone.utc).timestamp())
        st = sat_range(s, ts(args.start), ts(args.end), Path(args.out), args.max_minutes * 60)
        print(json.dumps(st))
        return 0 if st["ok"] else 1
    conn = db.connect(s.db_path)
    try:
        if args.cmd == "merge":
            print(json.dumps(merge(conn, [Path(p) for p in args.paths], timeutil.now_ts())))
        elif args.cmd == "train":
            print(json.dumps(train(conn, s, timeutil.now_ts())))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
