"""Nightly learning: replay the missing past days the call budget allows, label them, learn (pipeline.nightly).

  python -m skyglow.run_nightly            run now (the backfill workflow; --days-back N --max-days M)
  python -m skyglow.run_nightly --if-due   run only between 03:00 and 06:00 Taipei time when it has not run since
                                           03:00 today (or at any hour after 30 hours without one); used by the
                                           hourly workflow, so a delayed or dropped schedule cannot skip a day
"""
from __future__ import annotations

import argparse
import sys

from . import db, pipeline, settings as settings_mod, timeutil
from .runner import run


def due(conn, now: int) -> bool:
    """Between 03:00 and 06:00 Taipei time if it has not run since 03:00 today; at any hour after 30 hours without."""
    last = conn.execute("SELECT MAX(started_at) FROM run_log WHERE kind='nightly' AND status IN ('ok','partial')").fetchone()[0]
    if last is None or now - last >= 30 * 3600:
        return True
    local = timeutil.to_local(now)
    if not 3 <= local.hour < 6:
        return False
    today_3am = int(local.replace(hour=3, minute=0, second=0, microsecond=0).timestamp())
    return last < today_3am


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m skyglow.run_nightly")
    ap.add_argument("--if-due", action="store_true")
    ap.add_argument("--days-back", type=int, default=0, help="replay range in days (0 = hindcast.default_days)")
    ap.add_argument("--max-days", type=int, default=0, help="replay at most this many days (0 = as the budget allows)")
    args = ap.parse_args(argv)
    if args.if_due:
        s = settings_mod.load()
        conn = db.connect(s.db_path)
        try:
            go = due(conn, timeutil.now_ts())
            last = conn.execute("SELECT MAX(started_at) FROM run_log WHERE kind='nightly' AND status IN ('ok','partial')"
                                ).fetchone()[0]
        finally:
            conn.close()
        if not go:
            print("nightly: not due")
            from . import runreport

            if runreport.report_dir(create=False) is not None:
                when = f"上次 {timeutil.to_local(last):%m-%d %H:%M} 跑過；" if last else ""
                runreport.Part("nightly").skipped("每晚學習", when + "每天 03:00–06:00 之間跑一次（超過 30 小時沒跑則隨時補跑）").save()
            return 0
    return run("nightly", lambda ctx: pipeline.nightly(ctx, args.days_back or None, args.max_days))


if __name__ == "__main__":
    sys.exit(main())
