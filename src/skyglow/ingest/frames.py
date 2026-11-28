from __future__ import annotations

import gzip
import io
import json
import time
from pathlib import Path

from .. import cameras as cammod
from .. import crypto, db, timeutil
from ..geo import sun
from ..label import image_features
from . import inbox


def plan_entries(windows, cameras: list[dict], fire_cfg: dict, settings=None) -> list[dict]:
    """Which camera to capture, for which event window, from when to when and how often."""
    base = int(fire_cfg["capture_baseline_min"] * 60)
    ccfg = ((settings.camera_cfg if settings is not None else {}) or {}).get("capture") or {}
    sea_min_alt = float(ccfg.get("sea_min_sun_alt_deg", -3.0))
    by_site: dict[str, list[dict]] = {}
    for c in cameras:
        if cammod.active(c):
            by_site.setdefault(c["site_id"], []).append(c)
    out = []
    for w in windows:
        for c in by_site.get(w.site.id, []):
            if w.phenomenon not in cammod.uses(c):
                continue
            if w.is_fire:
                if w.setting:
                    start, end = min(w.start_ts, w.ref_ts - base - 300), w.end_ts
                else:
                    start, end = w.start_ts, max(w.end_ts, w.ref_ts + base + 300)
            else:
                start, end = w.start_ts, w.end_ts
                if w.phenomenon == "SEA":
                    mid = (start + end) // 2
                    if sun.geometric_elevation(w.site.lat, w.site.lon, mid) < sea_min_alt:
                        continue
            iv = cammod.interval_s(settings, c, w.phenomenon) if settings is not None else int(c.get("interval_s", 120))
            out.append({"camera_id": c["id"], "window_id": w.window_id, "phenomenon": w.phenomenon,
                        "start_ts": start, "end_ts": end, "interval_s": iv})
    return out


def write_plan(home: Path, entries: list[dict], now: int) -> Path:
    path = home / "capture_plan.json"
    path.write_text(json.dumps({"generated_at": now, "entries": entries}, ensure_ascii=False, indent=1), encoding="utf-8")
    return path


def store(conn, cam: dict, entries: list[dict], now: int, path: Path) -> None:
    f = image_features.frame_features(path, tuple(cam.get("sky_box") or image_features.SKY_BOX),
                                      tuple(cam.get("ground_box") or image_features.GROUND_BOX))
    for e in entries:
        conn.execute(
            """INSERT INTO frame(camera_id, window_id, ts, path, colorfulness, warm_ratio, mean_v, ok, error, features,
            phenomenon) VALUES (?,?,?,?,?,?,?,1,NULL,?,?)""",
            (cam["id"], e["window_id"], now, str(path), f["colorfulness"], f["warm_ratio"], f["mean_v"], db.dumps(f),
             e.get("phenomenon")))


def load_plan(path: Path) -> dict | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def due(entries: list[dict], cams: dict, now: int, last: dict, cap: int) -> list[tuple[dict, list[dict]]]:
    """(camera, its open windows) to grab now: inside a planned window, and the shortest interval has passed."""
    by_cam: dict[str, list[dict]] = {}
    for e in entries:
        if e["start_ts"] <= now <= e["end_ts"] and e["camera_id"] in cams and cammod.active(cams[e["camera_id"]]):
            by_cam.setdefault(e["camera_id"], []).append(e)
    out = []
    for cam_id, es in by_cam.items():
        lt = last.get(cam_id)
        if lt is not None and now - lt < min(e["interval_s"] for e in es) - 15:
            continue
        out.append((cams[cam_id], es))
        if len(out) >= cap:
            break
    return out


def next_due(entries: list[dict], cams: dict, now: int, last: dict) -> int | None:
    """Earliest moment anything in the plan becomes due again (the capture loop sleeps until then)."""
    t = None
    for e in entries:
        if e["end_ts"] < now or e["camera_id"] not in cams or not cammod.active(cams[e["camera_id"]]):
            continue
        lt = last.get(e["camera_id"])
        cand = max(now, e["start_ts"], lt + e["interval_s"] if lt is not None else now)
        if cand <= e["end_ts"]:
            t = cand if t is None else min(t, cand)
    return t


class DbSink:
    """Self-hosted runner: keep the image file and write frame rows directly."""

    def __init__(self, settings, conn):
        self.settings, self.conn = settings, conn

    def last(self) -> dict:
        return {r[0]: r[1] for r in self.conn.execute("SELECT camera_id, MAX(ts) FROM frame GROUP BY camera_id")}

    def saved(self, cam: dict, entries: list[dict], now: int, data: bytes) -> None:
        local = timeutil.to_local(now)
        out = self.settings.home / "frames" / cam["id"] / local.strftime("%Y%m%d") / f"{local.strftime('%H%M%S')}.jpg"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        store(self.conn, cam, entries, now, out)
        self.conn.commit()

    def failed(self, cam: dict, entries: list[dict], now: int, exc: Exception) -> None:
        for e in entries:
            self.conn.execute("INSERT INTO frame(camera_id, window_id, ts, path, ok, error, phenomenon) VALUES (?,?,?,'',0,?,?)",
                              (cam["id"], e["window_id"], now, str(exc)[:300], e.get("phenomenon")))
        self.conn.commit()

    def flush(self) -> None:
        pass


class BundleSink:
    """GitHub-hosted runner: no database and no image files. Each grab becomes one bundle line with the image
    features and, only when a viewing key is configured, an encrypted thumbnail."""

    def __init__(self, folder: Path, key: bytes | None = None, uploader=None):
        self.folder, self.key, self.uploader = Path(folder), key, uploader
        self.folder.mkdir(parents=True, exist_ok=True)
        self._last: dict[str, int] = {}
        self._fh = None
        self._path: Path | None = None
        self._part = 0
        self.lines = 0
        self.files: list[Path] = []

    def last(self) -> dict:
        return dict(self._last)

    def _write(self, rec: dict) -> None:
        if self._fh is None:
            self._part += 1
            self._path = self.folder / f"bundle-{self._part:03d}.jsonl.gz"
            self._fh = gzip.open(self._path, "wt", encoding="utf-8")
        inbox.write_line(self._fh, rec)
        self.lines += 1

    def saved(self, cam: dict, entries: list[dict], now: int, data: bytes) -> None:
        f = image_features.frame_features(io.BytesIO(data), tuple(cam.get("sky_box") or image_features.SKY_BOX),
                                          tuple(cam.get("ground_box") or image_features.GROUND_BOX))
        thumb = crypto.b64(crypto.encrypt(self.key, crypto.thumbnail(data))) if self.key else None
        self._last[cam["id"]] = now
        self._write({"v": 1, "camera_id": cam["id"], "ts": now, "ok": 1, "features": f, "thumb": thumb,
                     "entries": [{"window_id": e["window_id"], "phenomenon": e.get("phenomenon")} for e in entries]})

    def failed(self, cam: dict, entries: list[dict], now: int, exc: Exception) -> None:
        self._last[cam["id"]] = now
        self._write({"v": 1, "camera_id": cam["id"], "ts": now, "ok": 0, "error": str(exc)[:300],
                     "entries": [{"window_id": e["window_id"], "phenomenon": e.get("phenomenon")} for e in entries]})

    def flush(self) -> None:
        if self._fh is None:
            return
        self._fh.close()
        self._fh = None
        self.files.append(self._path)
        if self.uploader is not None:
            self.uploader(self._path)


def run_once(settings, plan: dict | None, now: int, sink, opener=None) -> int:
    if not plan:
        return 0
    cams = {c["id"]: c for c in cammod.load_all(settings)}
    cap = int(((settings.camera_cfg or {}).get("capture") or {}).get("max_grabs_per_run", 20))
    n = 0
    for cam, entries in due(plan.get("entries", []), cams, now, sink.last(), cap):
        try:
            data = cammod.grab_bytes(settings, cam, now, opener)
        except Exception as exc:
            sink.failed(cam, entries, now, exc)
            continue
        try:
            sink.saved(cam, entries, now, data)
            n += 1
        except Exception as exc:
            sink.failed(cam, entries, now, exc)
    return n


def capture_due(settings, conn, now: int, opener=None) -> int:
    return run_once(settings, load_plan(settings.home / "capture_plan.json"), now, DbSink(settings, conn), opener)


def capture_loop(settings, plan: dict, until: int, sink, opener=None, clock=time.time, sleep=time.sleep,
                 flush_every: float = 900.0, tick=None) -> int:
    """Capture until `until` (a GitHub-hosted job), sleeping between due grabs; bundles are flushed periodically so
    a cancelled job loses at most `flush_every` seconds of frames. `tick(now)` is called on every pass and the loop
    also wakes at `tick.next_at` (skyglow.kick starts the hourly workflow if an hour went by without one)."""
    cams = {c["id"]: c for c in cammod.load_all(settings)}
    entries = plan.get("entries", []) if plan else []
    n = 0
    last_flush = clock()
    stalled = 0
    while True:
        now = int(clock())
        if now >= until:
            break
        n += run_once(settings, plan, now, sink, opener)
        if tick is not None:
            tick(int(clock()))
        if clock() - last_flush >= flush_every:
            sink.flush()
            last_flush = clock()
        nxt = next_due(entries, cams, int(clock()) + 1, sink.last())
        if nxt is None or nxt >= until:
            break
        if tick is not None and getattr(tick, "next_at", None):
            nxt = min(nxt, tick.next_at)
        before = clock()
        sleep(max(1.0, nxt - before))
        stalled = stalled + 1 if clock() <= before else 0
        if stalled > 3:  # a clock that does not move would otherwise spin forever
            break
    sink.flush()
    return n
