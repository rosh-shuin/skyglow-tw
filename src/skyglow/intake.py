"""Turn an issue opened from the web page into a change to the repository.

The page cannot write to the repository itself, so its buttons open a pre-filled GitHub issue. The intake workflow
runs this module only for issues opened by the repository owner, applies the change and closes the issue.

  [skyglow] review    CSV rows for labels/reports.csv (spot checks)
  [skyglow] approve   lines "<cctv_id> <site_id> <USE,USE>"
  [skyglow] remove    lines "<camera_id>"
  [skyglow] discover  lines "site: <site_id>" | "around: <lat>,<lon>" | "radius_km: <km>"

Title and body arrive through environment variables (ISSUE_TITLE, ISSUE_BODY) and are parsed here, never
interpolated into a shell command.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import sys
from pathlib import Path

from . import cameras as cammod
from . import settings as settings_mod
from .label import reports

ACTIONS = ("review", "approve", "remove", "discover")
HEADER = ["site_id", "phenomenon", "date", "hour", "grade", "peak_time", "positive_only", "annotator", "note"]
TITLE_RE = re.compile(r"^\s*\[skyglow\]\s*(review|approve|remove|discover)\b", re.I)
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_+\-.]{2,63}$")
SITE_RE = re.compile(r"^[a-z0-9_]{2,40}$")
MAX_LINES = 60


def parse(title: str, body: str) -> tuple[str | None, list[str]]:
    m = TITLE_RE.match(title or "")
    if not m:
        return None, []
    lines = []
    for raw in (body or "").replace("\r", "").split("\n"):
        line = raw.strip()
        if not line or line.startswith("```") or line.startswith("<!--") or line.startswith("#"):
            continue
        lines.append(line)
    return m.group(1).lower(), lines[:MAX_LINES]


def apply_review(settings, lines: list[str], path: Path | None = None) -> dict:
    path = path or settings.root / "labels" / "reports.csv"
    rows = list(csv.reader(io.StringIO("\n".join(lines))))
    if rows and [c.strip() for c in rows[0]] == HEADER:
        rows = rows[1:]
    site_ids = {s.id for s in settings.sites}
    good, errors = [], []
    for i, cells in enumerate(rows, start=1):
        if len(cells) != len(HEADER):
            errors.append(f"row {i}: expected {len(HEADER)} columns, got {len(cells)}")
            continue
        row = dict(zip(HEADER, (c.strip() for c in cells)))
        row["annotator"] = row["annotator"] or "web"
        try:
            reports.parse_row(row, site_ids)
        except (ValueError, TypeError) as exc:
            errors.append(f"row {i}: {exc}")
            continue
        good.append(row)
    if good:
        new_file = not path.exists() or not path.read_text(encoding="utf-8-sig").strip()
        text = path.read_text(encoding="utf-8-sig") if path.exists() else ""
        with path.open("a", encoding="utf-8", newline="") as f:
            if text and not text.endswith("\n"):
                f.write("\n")
            w = csv.DictWriter(f, fieldnames=HEADER, lineterminator="\n")
            if new_file:
                w.writeheader()
            w.writerows(good)
    return {"added": len(good), "errors": errors}


def apply_approve(settings, lines: list[str], opener=None) -> dict:
    done, errors = [], []
    for i, line in enumerate(lines, start=1):
        parts = line.split()
        if len(parts) != 3 or not ID_RE.match(parts[0]) or not SITE_RE.match(parts[1]):
            errors.append(f"line {i}: expected '<cctv_id> <site_id> <USE,USE>'")
            continue
        uses = [u.strip().upper() for u in parts[2].split(",") if u.strip()]
        try:
            cam = cammod.approve(settings, parts[0], parts[1], uses, opener=opener)
            done.append(f"{cam['id']} → {cam['site_id']} ({', '.join(cam['use'])})")
        except (ValueError, RuntimeError, OSError) as exc:
            errors.append(f"line {i}: {exc}")
    return {"approved": done, "errors": errors}


def apply_remove(settings, lines: list[str]) -> dict:
    done, errors = [], []
    for i, line in enumerate(lines, start=1):
        cam_id = line.split()[0]
        if not ID_RE.match(cam_id):
            errors.append(f"line {i}: not a camera id")
        elif cammod.remove(settings, cam_id):
            done.append(cam_id)
        else:
            errors.append(f"line {i}: {cam_id} is not an approved camera")
    return {"removed": done, "errors": errors}


def parse_discover(settings, lines: list[str]) -> dict:
    out: dict = {}
    errors = []
    site_ids = {s.id for s in settings.sites}
    for line in lines:
        key, _, val = line.partition(":")
        key, val = key.strip().lower(), val.strip()
        if key == "site" and val in site_ids:
            out["site"] = val
        elif key == "around" and re.fullmatch(r"-?\d{1,2}(\.\d+)?\s*,\s*-?\d{1,3}(\.\d+)?", val):
            lat, lon = (float(x) for x in val.split(","))
            if 21.0 <= lat <= 26.5 and 118.0 <= lon <= 123.0:
                out["around"] = f"{lat:.4f},{lon:.4f}"
            else:
                errors.append("around: outside Taiwan")
        elif key == "radius_km" and re.fullmatch(r"\d{1,2}(\.\d+)?", val) and 0 < float(val) <= 30:
            out["radius_km"] = val
        else:
            errors.append(f"ignored: {line[:60]}")
    return {"args": out, "errors": errors}


def run(settings, title: str, body: str, opener=None) -> dict:
    action, lines = parse(title, body)
    if action is None:
        return {"action": None, "changed": False, "message": "not a [skyglow] request"}
    if action == "review":
        res = apply_review(settings, lines)
        changed = res["added"] > 0
    elif action == "approve":
        res = apply_approve(settings, lines, opener)
        changed = bool(res["approved"])
    elif action == "remove":
        res = apply_remove(settings, lines)
        changed = bool(res["removed"])
    else:
        res = parse_discover(settings, lines)
        changed = False
    return {"action": action, "changed": changed, **res}


def summary(res: dict) -> str:
    out = [f"**skyglow {res.get('action')}**"]
    for k in ("added", "approved", "removed"):
        if k in res:
            v = res[k]
            out.append(f"- {k}: {v if isinstance(v, int) else (', '.join(v) or 'none')}")
    if res.get("args"):
        out.append(f"- discover: {json.dumps(res['args'], ensure_ascii=False)}")
    for e in res.get("errors") or []:
        out.append(f"- error: {e}")
    return "\n".join(out)


def main() -> int:
    s = settings_mod.load()
    res = run(s, os.environ.get("ISSUE_TITLE", ""), os.environ.get("ISSUE_BODY", ""))
    text = summary(res)
    print(text)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
            f.write(f"action={res.get('action') or ''}\nchanged={'true' if res.get('changed') else 'false'}\n")
            for k, v in (res.get("args") or {}).items():
                f.write(f"{k}={v}\n")
    Path(os.environ.get("INTAKE_SUMMARY", "intake_summary.md")).write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
