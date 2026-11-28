"""Capture bundles: what a GitHub-hosted capture job hands to the next hourly run.

One JSON line per grab: camera, time, the event windows it belongs to, the image features, and (only when a viewing
key is configured) an encrypted thumbnail. The image itself never leaves the capture job.
"""
from __future__ import annotations

import gzip
import json
from pathlib import Path

from .. import crypto, db

SLOTS = ("first", "peak", "last")


def write_line(fh, rec: dict) -> None:
    fh.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")


def read_bundle(path: Path):
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                yield json.loads(line)


def update_thumbs(conn, window_id: str, camera_id: str, ts: int, mean_v: float | None, blob: bytes, now: int) -> int:
    """Keep at most three thumbnails per window and camera: the first, the brightest and the latest."""
    cur = {r["slot"]: r for r in conn.execute("SELECT slot, ts, mean_v FROM thumb WHERE window_id=? AND camera_id=?",
                                              (window_id, camera_id))}
    put = []
    if cur.get("first") is None or ts < cur["first"]["ts"]:
        put.append("first")
    if cur.get("last") is None or ts > cur["last"]["ts"]:
        put.append("last")
    if cur.get("peak") is None or (mean_v or 0.0) > (cur["peak"]["mean_v"] or 0.0):
        put.append("peak")
    for slot in put:
        conn.execute("INSERT OR REPLACE INTO thumb(window_id, camera_id, slot, ts, mean_v, data, created_at) VALUES (?,?,?,?,?,?,?)",
                     (window_id, camera_id, slot, ts, mean_v, blob, now))
    return len(put)


def ingest_bundle(conn, path: Path, now: int) -> dict:
    stats = {"frames": 0, "errors": 0, "thumbs": 0, "duplicates": 0}
    for rec in read_bundle(path):
        cam, ts = str(rec["camera_id"]), int(rec["ts"])
        feats = rec.get("features") or {}
        blob = crypto.unb64(rec.get("thumb"))
        for e in rec.get("entries") or []:
            wid = str(e["window_id"])
            if conn.execute("SELECT 1 FROM frame WHERE camera_id=? AND window_id=? AND ABS(ts-?)<45 LIMIT 1",
                            (cam, wid, ts)).fetchone():
                stats["duplicates"] += 1
                continue
            if rec.get("ok"):
                conn.execute(
                    """INSERT INTO frame(camera_id, window_id, ts, path, colorfulness, warm_ratio, mean_v, ok, error,
                    features, phenomenon) VALUES (?,?,?,'',?,?,?,1,NULL,?,?)""",
                    (cam, wid, ts, feats.get("colorfulness"), feats.get("warm_ratio"), feats.get("mean_v"),
                     db.dumps(feats), e.get("phenomenon")))
                stats["frames"] += 1
                if blob:
                    stats["thumbs"] += update_thumbs(conn, wid, cam, ts, feats.get("mean_v"), blob, now)
            else:
                conn.execute("INSERT INTO frame(camera_id, window_id, ts, path, ok, error, phenomenon) VALUES (?,?,?,'',0,?,?)",
                             (cam, wid, ts, str(rec.get("error") or "")[:300], e.get("phenomenon")))
                stats["errors"] += 1
    conn.commit()
    return stats
