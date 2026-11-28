from __future__ import annotations

import sqlite3
from pathlib import Path

from . import timeutil
from .ingest import openmeteo as om


def prune(conn, settings, now: int) -> dict:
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
    for row in doomed:
        conn.execute("DELETE FROM frame WHERE frame_id=?", (row["frame_id"],))
        # Frames captured on a GitHub-hosted runner have no file (path ''): nothing to delete.
        if row["path"] and not conn.execute("SELECT 1 FROM frame WHERE path=? LIMIT 1", (row["path"],)).fetchone():
            Path(row["path"]).unlink(missing_ok=True)
        n_frames += 1
    n_thumbs = conn.execute("DELETE FROM thumb WHERE ts<?",
                            (now - int(learn.get("thumb_days", 14)) * 86400,)).rowcount
    n_obs = conn.execute("DELETE FROM obs WHERE ts<?", (now - int(learn.get("obs_days", 14)) * 86400,)).rowcount
    conn.commit()
    return {"nwp_files": n_nwp, "frames": n_frames, "thumbs": n_thumbs, "obs": n_obs}


def backup(conn, settings, now: int) -> Path:
    folder = settings.dir("backup")
    target = folder / f"skyglow-{timeutil.to_local(now):%Y%m%d}.sqlite"
    dst = sqlite3.connect(str(target))
    try:
        conn.backup(dst)
    finally:
        dst.close()
    keep = int(settings.scoring["learning"]["backups_keep"])
    for old in sorted(folder.glob("skyglow-*.sqlite"))[:-keep]:
        old.unlink(missing_ok=True)
    return target
