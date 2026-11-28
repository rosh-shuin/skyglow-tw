from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import db, settings as settings_mod, timeutil
from .geo import sun
from .mathutil import haversine_km, median
from .windows import FIRE, make_id

EXTENSIONS = {".jpg", ".jpeg", ".tif", ".tiff"}
WINDOW = {"FIRE_SS": (-40, 50), "FIRE_SR": (-50, 40)}


def _num(x) -> float:
    try:
        return float(x)
    except TypeError:
        return float(x[0]) / float(x[1])


def _dms(values, ref) -> float:
    d, m, s = (_num(v) for v in values)
    v = d + m / 60.0 + s / 3600.0
    return -v if str(ref).upper().startswith(("S", "W")) else v


def _offset(text) -> timezone | None:
    try:
        sign = -1 if str(text).startswith("-") else 1
        hh, mm = str(text).lstrip("+-").split(":")[:2]
        return timezone(sign * timedelta(hours=int(hh), minutes=int(mm)))
    except (ValueError, AttributeError):
        return None


def read_exif(path: Path) -> tuple[int | None, float | None, float | None]:
    from PIL import Image

    with Image.open(path) as im:
        exif = im.getexif()
    sub = exif.get_ifd(0x8769)
    raw = sub.get(36867) or exif.get(306)
    ts = None
    if raw:
        dt = datetime.strptime(str(raw).strip()[:19], "%Y:%m:%d %H:%M:%S")
        tz = _offset(sub.get(36881)) or timeutil.TPE
        ts = int(dt.replace(tzinfo=tz).timestamp())
    gps = exif.get_ifd(0x8825)
    lat = lon = None
    if gps and 2 in gps and 4 in gps:
        lat = _dms(gps[2], gps.get(1, "N"))
        lon = _dms(gps[4], gps.get(3, "E"))
    return ts, lat, lon


def nearest_site(settings, lat: float, lon: float, radius_km: float):
    best = None
    for site in settings.active_sites:
        d = haversine_km(lat, lon, site.lat, site.lon)
        if d <= radius_km and (best is None or d < best[0]):
            best = (d, site)
    return best[1] if best else None


def scan(settings, folder: Path, radius_km: float) -> list[dict]:
    hits: dict[tuple, list[int]] = {}
    for path in sorted(Path(folder).rglob("*")):
        if path.suffix.lower() not in EXTENSIONS:
            continue
        try:
            ts, lat, lon = read_exif(path)
        except Exception:
            continue
        if ts is None or lat is None or lon is None:
            continue
        site = nearest_site(settings, lat, lon, radius_km)
        if site is None:
            continue
        day = timeutil.local_date(ts)
        for ph in [p for p in site.phenomena if p in FIRE]:
            ref = sun.sun_event(site.lat, site.lon, site.elev_m, day, "sunset" if ph == "FIRE_SS" else "sunrise")
            lo, hi = WINDOW[ph]
            if ref is not None and ref + lo * 60 <= ts <= ref + hi * 60:
                hits.setdefault((site.id, ph, day.isoformat()), []).append(ts)
    rows = []
    for (site_id, ph, day), stamps in sorted(hits.items()):
        stamps.sort()
        rows.append({"site_id": site_id, "phenomenon": ph, "date": day, "n_photos": len(stamps),
                     "first": timeutil.to_local(stamps[0]).strftime("%H:%M"),
                     "last": timeutil.to_local(stamps[-1]).strftime("%H:%M"),
                     "peak_time": timeutil.to_local(int(median(stamps))).strftime("%H:%M"),
                     "peak_ts": int(median(stamps))})
    return rows


def write_candidates(path: Path, rows: list[dict]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["site_id", "phenomenon", "date", "hour", "grade", "peak_time", "positive_only", "annotator", "note"])
        for r in rows:
            w.writerow([r["site_id"], r["phenomenon"], r["date"], "", "", r["peak_time"], 1, "exif",
                        f"{r['n_photos']} photos {r['first']}-{r['last']}"])


def insert_labels(conn, rows: list[dict], now: int) -> int:
    for r in rows:
        conn.execute(
            """INSERT OR REPLACE INTO label(window_id, source, site_id, phenomenon, target_key, occurred, grade, peak_ts,
            quality, positive_only, annotator, note, created_at) VALUES (?,?,?,?,?,1,NULL,?,0.5,1,'exif',?,?)""",
            (make_id(r["site_id"], r["phenomenon"], r["date"]), "exif", r["site_id"], r["phenomenon"], r["date"],
             r["peak_ts"], f"{r['n_photos']} photos {r['first']}-{r['last']}", now))
    conn.commit()
    return len(rows)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m skyglow.import_photos")
    ap.add_argument("folder")
    ap.add_argument("--radius-km", type=float, default=3.0)
    ap.add_argument("--insert", action="store_true")
    args = ap.parse_args(argv)
    s = settings_mod.load()
    rows = scan(s, Path(args.folder), args.radius_km)
    out = s.home / "exif_candidates.csv"
    write_candidates(out, rows)
    inserted = 0
    if args.insert and rows:
        conn = db.connect(s.db_path)
        inserted = insert_labels(conn, rows, timeutil.now_ts())
        conn.close()
    print(json.dumps({"candidates": len(rows), "file": str(out), "inserted": inserted}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
