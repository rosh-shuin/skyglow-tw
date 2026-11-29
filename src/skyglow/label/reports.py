from __future__ import annotations

import csv
from pathlib import Path

from .. import timeutil
from ..settings import PHENOMENA
from ..windows import FIRE, make_id

TRUE = {"1", "true", "yes", "y"}
REVIEWED_FILE = "reviewed.csv"     # labels/reviewed.csv: every spot-check row that reached a GitHub issue
REVIEWED_HEADER = ["window_id", "site_id", "phenomenon", "date", "hour", "outcome", "grade", "issue", "recorded_at", "note"]


def window_of(row: dict) -> str | None:
    """The event window a spot-check row is about, even when the row itself was rejected (unknown spot, say)."""
    site_id = (row.get("site_id") or "").strip()
    phen = (row.get("phenomenon") or "").strip().upper()
    day = (row.get("date") or "").strip()
    if not site_id or not phen or not day:
        return None
    if phen in FIRE:
        return make_id(site_id, phen, day)
    try:
        hour = int((row.get("hour") or "").strip())
    except ValueError:
        return None
    return make_id(site_id, phen, f"{day}T{hour:02d}") if 0 <= hour <= 23 else None


def reviewed_ids(labels_dir: Path) -> set[str]:
    """Windows already sent in a spot-check issue (answered, 看不出來 or rejected): they are not offered again."""
    path = Path(labels_dir) / REVIEWED_FILE
    if not path.exists():
        return set()
    with path.open(encoding="utf-8-sig", newline="") as f:
        return {(r.get("window_id") or "").strip() for r in csv.DictReader(f)} - {""}


def parse_row(row: dict, site_ids: set[str]) -> dict:
    site_id = (row.get("site_id") or "").strip()
    phen = (row.get("phenomenon") or "").strip().upper()
    day = (row.get("date") or "").strip()
    if site_id not in site_ids:
        raise ValueError(f"沒有這個地點 {site_id!r}")
    if phen not in PHENOMENA:
        raise ValueError(f"沒有這個現象 {phen!r}")
    timeutil.parse_iso(f"{day}T00:00")
    grade = int((row.get("grade") or "").strip())
    if not 0 <= grade <= 3:
        raise ValueError("grade 要是 0–3")
    if phen in FIRE:
        key = day
    else:
        hour = int((row.get("hour") or "").strip())
        if not 0 <= hour <= 23:
            raise ValueError("hour 要是 0–23")
        key = f"{day}T{hour:02d}"
    peak = (row.get("peak_time") or "").strip()
    return {
        "window_id": make_id(site_id, phen, key),
        "site_id": site_id,
        "phenomenon": phen,
        "target_key": key,
        "grade": grade,
        "occurred": int(grade >= 1),
        "peak_ts": timeutil.local_datetime_ts(day, peak) if peak else None,
        "positive_only": int((row.get("positive_only") or "").strip().lower() in TRUE),
        "annotator": (row.get("annotator") or "").strip() or None,
        "note": (row.get("note") or "").strip() or None,
    }


def import_csv(conn, path: Path, site_ids: set[str], now: int, quality: float) -> tuple[int, list[str]]:
    if not path.exists():
        return 0, []
    errors: list[str] = []
    n = 0
    with path.open(encoding="utf-8-sig", newline="") as f:
        for line, row in enumerate(csv.DictReader(f), start=2):
            if not any((v or "").strip() for v in row.values()):
                continue
            try:
                d = parse_row(row, site_ids)
            except (ValueError, TypeError) as exc:
                errors.append(f"reports.csv 第 {line} 行：{exc}")
                continue
            old = conn.execute("SELECT occurred, grade, peak_ts, positive_only, note FROM label WHERE window_id=? AND source='report'",
                               (d["window_id"],)).fetchone()
            if old is not None and (old["occurred"], old["grade"], old["peak_ts"], old["positive_only"], old["note"]) == (
                    d["occurred"], d["grade"], d["peak_ts"], d["positive_only"], d["note"]):
                continue
            conn.execute(
                """INSERT OR REPLACE INTO label(window_id, source, site_id, phenomenon, target_key, occurred, grade, peak_ts,
                quality, positive_only, annotator, note, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (d["window_id"], "report", d["site_id"], d["phenomenon"], d["target_key"], d["occurred"], d["grade"],
                 d["peak_ts"], quality, d["positive_only"], d["annotator"], d["note"], now),
            )
            n += 1
    return n, errors
