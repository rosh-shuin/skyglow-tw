from __future__ import annotations

import json
import os
import sys
import time
import traceback

from . import db, pipeline, redact, settings as settings_mod, timeutil
from .ingest import transport as net


def write_heartbeat(home, run_id: str, kind: str, status: str) -> None:
    path = home / "heartbeat.json" if kind == "hourly" else home / f"heartbeat_{kind}.json"
    path.write_text(json.dumps({"run_id": run_id, "kind": kind, "status": status, "finished_at": int(time.time())}),
                    encoding="utf-8")


def run(kind: str, fn) -> int:
    s = settings_mod.load()
    conn = db.connect(s.db_path)
    now = timeutil.now_ts()
    t0 = time.time()
    run_id = f"{kind}-{timeutil.stamp(now)}-{int(t0) % 100000:05d}"
    conn.execute("INSERT OR REPLACE INTO run_log(run_id, kind, trigger, started_at, status, git_sha) VALUES (?,?,?,?,?,?)",
                 (run_id, kind, os.environ.get("GITHUB_EVENT_NAME", "local"), now, "running",
                  os.environ.get("GITHUB_SHA")))
    conn.commit()
    ctx = pipeline.Context(s, conn, now, net.make_transport())
    status, error = "ok", None
    try:
        fn(ctx)
        if any(not v["ok"] for v in ctx.steps.values()):
            status = "partial"
    except Exception:
        status, error = "error", redact.text(traceback.format_exc())
        conn.rollback()
    conn.execute("UPDATE run_log SET finished_at=?, status=?, steps=?, error=? WHERE run_id=?",
                 (now + int(time.time() - t0), status, db.dumps(ctx.steps), error, run_id))
    conn.commit()
    conn.close()
    write_heartbeat(s.home, run_id, kind, status)
    summary = {"run_id": run_id, "status": status, "steps": ctx.steps, "background": ctx.background,
               "notes": ctx.notes[:20]}
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    if error:
        print(error, file=sys.stderr)
    return 1 if status == "error" else 0
