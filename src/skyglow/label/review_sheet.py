"""Spot-check queue: the few camera judgements the system is least sure about (shown on the 判讀與資料 page by
publish.web_review; the answers come back through a GitHub issue and become labels/reports.csv rows)."""
from __future__ import annotations

from . import judges, reports


def candidates(conn, settings, now: int, days: int = 7, size: int = 12) -> list[dict]:
    """The windows the camera judges are least sure about. Windows already sent in a spot-check issue
    (rows of labels/reports.csv, written by the intake workflow) and windows of spots no longer in the list are left out: on
    2026-11-30 the queue still held seven windows answered in issue #8 and one of the retired spot 'wuling', rejected
    by the intake every time since issue #2."""
    ctx = judges.Context(conn, settings, now)
    seen = reports.reviewed_ids(settings.root / "labels")
    known = {s.id for s in settings.sites}
    rows = conn.execute(
        """SELECT * FROM event_window w WHERE w.end_ts<=? AND w.end_ts>=?
        AND EXISTS (SELECT 1 FROM frame f WHERE f.window_id=w.window_id AND f.ok=1)
        AND NOT EXISTS (SELECT 1 FROM label l WHERE l.window_id=w.window_id AND l.source='report')""",
        (now - 1800, now - days * 86400)).fetchall()
    scored = []
    for w in rows:
        if w["window_id"] in seen or w["site_id"] not in known:
            continue
        res = judges.judge(ctx, dict(w))
        if res is None:
            continue
        ps = [d["p"] for d in res["cameras"]]
        disagree = len({d["occurred"] for d in res["cameras"]}) > 1
        uncertainty = 1.0 - abs(res["p"] - 0.5) * 2 + (0.5 if disagree else 0.0) + (0.3 if "rule" in res["annotator"] else 0)
        scored.append((uncertainty, dict(w), res, ps))
    scored.sort(key=lambda t: -t[0])
    picked, per_phen = [], {}
    for u, w, res, _ in scored:
        if per_phen.get(w["phenomenon"], 0) >= max(2, size // 3):
            continue
        per_phen[w["phenomenon"]] = per_phen.get(w["phenomenon"], 0) + 1
        picked.append({"window": w, "judge": res, "uncertainty": round(u, 3)})
        if len(picked) >= size:
            break
    return picked
