"""Image capture.

  python -m skyglow.capture                                  one pass, frames written to the local database
  python -m skyglow.capture --plan P --until TS --out DIR    loop until TS on a GitHub-hosted runner; bundles go to
                                                             DIR and, inside Actions, to the inbox release
  python -m skyglow.capture --plan P --check 65              is anything due in the next 65 minutes?
                                                             (prints until=<ts>, also into $GITHUB_OUTPUT)
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from . import cameras as cammod
from . import crypto, db, kick, settings as settings_mod, state, timeutil
from .ingest import frames


def check(settings, plan: dict | None, now: int, horizon_min: float) -> int | None:
    """End of the capture work starting within the horizon, capped at the horizon."""
    if not plan:
        return None
    cams = {c["id"]: c for c in cammod.load_all(settings)}
    horizon = now + int(horizon_min * 60)
    ends = [e["end_ts"] for e in plan.get("entries", [])
            if e["camera_id"] in cams and cammod.active(cams[e["camera_id"]])
            and e["start_ts"] <= horizon and e["end_ts"] >= now]
    return min(max(ends), horizon) if ends else None


PHEN_ZH = {"FIRE_SS": "日落火燒雲", "FIRE_SR": "朝燒", "SEA": "雲海", "GLAZE": "琉璃光"}


class Tally:
    """Counts each camera's good and failed grabs on the way to the real sink, for the run report."""

    def __init__(self, sink):
        self.sink = sink
        self.ok: dict[str, int] = {}
        self.bad: dict[str, int] = {}
        self.error: dict[str, str] = {}
        self.windows: dict[str, set] = {}

    def __getattr__(self, name):      # last(), flush(), lines, files ... come from the real sink
        return getattr(self.sink, name)

    def _seen(self, cam, entries):
        self.windows.setdefault(cam["id"], set()).update(e["window_id"] for e in entries)

    def saved(self, cam, entries, now, data):
        self.sink.saved(cam, entries, now, data)
        self._seen(cam, entries)
        self.ok[cam["id"]] = self.ok.get(cam["id"], 0) + 1

    def failed(self, cam, entries, now, exc):
        self.sink.failed(cam, entries, now, exc)
        self._seen(cam, entries)
        self.bad[cam["id"]] = self.bad.get(cam["id"], 0) + 1
        self.error[cam["id"]] = str(exc)[:160]


def report_part(settings, plan: dict, start: int, until: int, tally: Tally, kicked: list[str]):
    from . import runreport

    names = {x.id: x.name for x in settings.sites}
    cams = {c["id"]: c for c in cammod.load_all(settings)}
    entries = [e for e in plan.get("entries", []) if e["end_ts"] >= start and e["start_ts"] <= until
               and e["camera_id"] in cams and cammod.active(cams[e["camera_id"]])]
    wins = sorted({e["window_id"] for e in entries})
    p = runreport.Part("capture")
    p.goal(f"到 {timeutil.to_local(until):%H:%M} 為止，擷取 {len({e['camera_id'] for e in entries})} 支鏡頭在 "
           f"{len(wins)} 個事件窗的畫面（影像只在執行環境判讀，不公開）")

    def win_zh(wid):
        site, phen, key = (wid.split("|") + ["", ""])[:3]
        return f"{names.get(site, site)} {PHEN_ZH.get(phen, phen)} {key.replace('T', ' ')}{'' if 'T' not in key else ' 時'}"

    if wins:
        p.goal("事件窗：" + "、".join(win_zh(w) for w in wins[:8]) + ("…" if len(wins) > 8 else ""))
    for cam_id in sorted({e["camera_id"] for e in entries}):
        site = names.get(cams[cam_id].get("site_id"), cams[cam_id].get("site_id"))
        ok, bad = tally.ok.get(cam_id, 0), tally.bad.get(cam_id, 0)
        target = f"{cam_id}（{site}）"
        if ok:
            p.ok(target, f"{ok} 張" + (f"，失敗 {bad} 張（{tally.error.get(cam_id)}）" if bad else ""))
        elif bad:
            p.failed(target, f"{bad} 張都失敗：{tally.error.get(cam_id)}")
        else:
            p.skipped(target, "這段時間沒有輪到")
    for t in kicked:   # skyglow.kick records UTC times
        try:
            local = timeutil.to_local(timeutil.parse_iso(t.replace("Z", "+00:00"))).strftime("%H:%M")
        except ValueError:
            local = t
        p.event(f"{local} 啟動每小時預報（那個小時還沒有預報）")
    files = getattr(tally.sink, "files", [])
    p.event(f"上傳 {len(files)} 個畫面包到收件匣，下一次每小時預報讀進資料庫")
    p.use("thb", sum(tally.ok.values()) + sum(tally.bad.values()))
    return p


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m skyglow.capture")
    ap.add_argument("--plan")
    ap.add_argument("--until", type=int)
    ap.add_argument("--out", default="bundles")
    ap.add_argument("--check", type=float, metavar="MINUTES")
    args = ap.parse_args(argv)
    s = settings_mod.load()
    now = timeutil.now_ts()
    if args.check is not None:
        until = check(s, frames.load_plan(Path(args.plan or s.home / "capture_plan.json")), now, args.check)
        line = f"until={until or ''}"
        print(line)
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
                f.write(line + "\n")
        return 0
    if args.until:
        plan = frames.load_plan(Path(args.plan)) if args.plan else None
        if not plan:
            print("no capture plan; nothing to do")
            return 0
        gh = state.client()
        uploader = (lambda p: state.main(["put", str(p), "--inbox"])) if gh is not None else None
        sink = Tally(frames.BundleSink(Path(args.out), crypto.view_key(), uploader))
        kicker = kick.HourlyKick.from_env() if os.environ.get("GITHUB_ACTIONS") == "true" else None
        try:
            n = frames.capture_loop(s, plan, args.until, sink, tick=kicker)
        finally:
            try:
                report_part(s, plan, now, args.until, sink, list(kicker.started) if kicker else []).save()
            except Exception as exc:  # the report must never stop the capture
                print(f"runreport: {type(exc).__name__}: {exc}", file=sys.stderr)
        print(f"captured {n} frame(s) in {sink.lines} line(s); thumbnails {'encrypted' if sink.key else 'off'}")
        if kicker is not None and kicker.started:
            print(f"started the hourly workflow at {', '.join(kicker.started)} (no run in that hour)")
        return 0
    conn = db.connect(s.db_path)
    try:
        n = frames.capture_due(s, conn, now)
    finally:
        conn.close()
    if n:
        print(f"captured {n} frame(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
