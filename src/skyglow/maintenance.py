from __future__ import annotations

from . import db
from .ingest import openmeteo as om


LEAD_KEEP_H = (6.0, 12.0, 24.0)


def thin_predictions(conn, now: int, after_days: float = 2.0) -> dict:
    """With about a hundred spots every hourly run writes hundreds of forecasts. Once a window is over, verification
    needs only the last forecast issued before it began (with its per-model features) and, for lead-time statistics,
    the newest ones issued at least 6, 12 and 24 hours ahead; the rest is deleted."""
    cutoff = now - int(after_days * 86400)
    rows = conn.execute("""SELECT p.window_id, p.issue_time, p.lead_h, w.start_ts FROM prediction p
        JOIN event_window w ON w.window_id=p.window_id WHERE p.origin='live' AND w.end_ts<?
        ORDER BY p.window_id, p.issue_time""", (cutoff,)).fetchall()
    by: dict = {}
    for r in rows:
        by.setdefault(r["window_id"], []).append(r)
    n_pred = n_feat = 0
    for wid, lst in by.items():
        before = [r for r in lst if r["issue_time"] <= r["start_ts"]] or lst[:1]
        final = before[-1]["issue_time"]
        keep = {final}
        for h in LEAD_KEEP_H:
            ahead = [r for r in lst if (r["lead_h"] or 0.0) >= h]
            if ahead:
                keep.add(ahead[-1]["issue_time"])
        for r in lst:
            t = r["issue_time"]
            if t not in keep:
                n_pred += conn.execute("DELETE FROM prediction WHERE window_id=? AND issue_time=?", (wid, t)).rowcount
            if t != final:
                n_feat += conn.execute("DELETE FROM feature_snapshot WHERE window_id=? AND issue_time=?", (wid, t)).rowcount
                conn.execute("DELETE FROM aux_feature WHERE window_id=? AND issue_time=?", (wid, t))
    conn.commit()
    return {"windows": len(by), "predictions": n_pred, "features": n_feat}


def prune(conn, settings, now: int) -> dict:
    thinned = thin_predictions(conn, now)
    keep = int(settings.models["retention_days"]) * 86400
    n_nwp = 0
    for row in conn.execute("SELECT fetch_id, path FROM nwp_run WHERE path IS NOT NULL AND fetched_at<?",
                            (now - keep,)).fetchall():
        om.payload_path(row["path"], settings.home).unlink(missing_ok=True)
        conn.execute("UPDATE nwp_run SET path=NULL WHERE fetch_id=?", (row["fetch_id"],))
        n_nwp += 1
    learn = settings.scoring["learning"]
    frame_keep = int(learn["frames_retention_days"]) * 86400
    full_keep = int(learn.get("frames_full_days", 30)) * 86400
    doomed: list = []
    # Windows checked by a person keep every frame: they are the camera judges' training set.
    checked = "EXISTS (SELECT 1 FROM label l WHERE l.window_id=f.window_id AND l.source='report')"
    doomed += conn.execute(f"SELECT f.frame_id, f.path FROM frame f WHERE f.ts<? AND NOT {checked}",
                           (now - frame_keep,)).fetchall()
    groups: dict = {}
    for row in conn.execute(f"""SELECT f.frame_id, f.path, f.window_id, f.camera_id, f.ts, f.mean_v FROM frame f
                            WHERE f.ts<? AND f.ts>=? AND NOT {checked} ORDER BY f.ts""",
                            (now - full_keep, now - frame_keep)):
        groups.setdefault((row["window_id"], row["camera_id"]), []).append(row)
    for rows in groups.values():
        if len(rows) <= 3:
            continue
        keep = {rows[0]["frame_id"], rows[-1]["frame_id"], max(rows[1:-1], key=lambda r: r["mean_v"] or 0.0)["frame_id"]}
        doomed += [r for r in rows if r["frame_id"] not in keep]
    n_frames = 0
    for row in doomed:   # frames hold image features only (no files): the capture job keeps no pictures
        conn.execute("DELETE FROM frame WHERE frame_id=?", (row["frame_id"],))
        n_frames += 1
    n_thumbs = conn.execute("DELETE FROM thumb WHERE ts<?",
                            (now - int(learn.get("thumb_days", 14)) * 86400,)).rowcount
    # Station observations: kept obs_days, except the stations that bracket a cloud-sea spot, whose hourly records the
    # short-range model learns from (skyglow.nowcast): those keep, for each station and hour, the record nearest the
    # whole hour (what the model reads; on 2026-12-06 3,771 of 12,773 station-hours had only an off-the-hour record,
    # mostly :50) for obs_pair_days.
    old = now - int(learn.get("obs_days", 14)) * 86400
    picks = (db.loads(db.get_meta(conn, "cwa_obs_status", "") or "null") or {}).get("sites") or {}
    pairs = sorted({roles[r]["id"] for roles in picks.values() for r in ("up", "down", "up_m", "down_m")
                    if isinstance(roles.get(r), dict) and roles[r].get("id")})
    marks = ",".join("?" * len(pairs))
    if pairs:
        n_obs = conn.execute(f"DELETE FROM obs WHERE ts<? AND station_id NOT IN ({marks})", (old, *pairs)).rowcount
        n_obs += thin_hourly(conn, pairs, old)
        n_obs += conn.execute("DELETE FROM obs WHERE ts<?",
                              (now - int(learn.get("obs_pair_days", 400)) * 86400,)).rowcount
    else:
        n_obs = conn.execute("DELETE FROM obs WHERE ts<?", (old,)).rowcount
    conn.commit()
    return {"nwp_files": n_nwp, "frames": n_frames, "thumbs": n_thumbs, "obs": n_obs, "thinned": thinned}


def thin_hourly(conn, station_ids: list[str], before: int) -> int:
    """Older than `before`: keep one record per station and hour, the one nearest the whole hour; delete the rest."""
    marks = ",".join("?" * len(station_ids))
    best: dict = {}
    drop: list[int] = []
    for rid, sid, ts in conn.execute(f"""SELECT rowid, station_id, ts FROM obs WHERE ts<? AND station_id IN ({marks})
            AND source!='metar' ORDER BY station_id, ts""", (before, *station_ids)):
        hour = (int(ts) + 1800) // 3600
        dist = abs(int(ts) - hour * 3600)
        cur = best.get((sid, hour))
        if cur is None or dist < cur[1]:
            if cur is not None:
                drop.append(cur[0])
            best[(sid, hour)] = (rid, dist)
        else:
            drop.append(rid)
    n = 0
    for i in range(0, len(drop), 500):
        chunk = drop[i:i + 500]
        n += conn.execute(f"DELETE FROM obs WHERE rowid IN ({','.join('?' * len(chunk))})", chunk).rowcount
    return n
