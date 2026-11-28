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
        sink = frames.BundleSink(Path(args.out), crypto.view_key(), uploader)
        kicker = kick.HourlyKick.from_env() if os.environ.get("GITHUB_ACTIONS") == "true" else None
        n = frames.capture_loop(s, plan, args.until, sink, tick=kicker)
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
