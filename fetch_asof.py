"""Archived model runs (Open-Meteo Single Runs) at the spots that have a station pair, for the as-of prototype.

For every run of each model from --first to --last (every 6 h), fetch relative humidity and geopotential height on
the standard levels plus low cloud cover, hourly, for the first --hours hours. Writes one gzip JSON:
{model: {run "YYYY-MM-DDTHHZ": {site_id: {"time": [...], var: [...]}}}}. Only values returned by the API are stored.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

UTC = timezone.utc
SR = "https://single-runs-api.open-meteo.com/v1/forecast"
LEVELS = [1000, 925, 850, 700, 600]
VARS = [f"{v}_{p}hPa" for p in LEVELS for v in ("relative_humidity", "geopotential_height")] + ["cloud_cover_low"]
S = requests.Session()
S.headers["User-Agent"] = "skyglow-tw feasibility prototype (github.com/rosh-shuin/skyglow-tw)"


def get(params):
    err = None
    for attempt in range(5):
        try:
            r = S.get(SR, params=params, timeout=(20, 180))
        except requests.RequestException as exc:
            err = repr(exc); time.sleep(10 * (attempt + 1)); continue
        if r.status_code == 429 or r.status_code >= 500:
            err = f"HTTP {r.status_code}: {r.text[:200]}"; time.sleep(30 * (attempt + 1)); continue
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, r.text[:300]
    return None, err


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="results")
    ap.add_argument("--sites", default="asof_sites.csv")
    ap.add_argument("--models", default="dwd_icon_seamless,ecmwf_ifs025")
    ap.add_argument("--first", default="2026-11-27T18")
    ap.add_argument("--last", default="2026-12-05T18")
    ap.add_argument("--hours", type=int, default=30)
    a = ap.parse_args()
    with open(a.sites, encoding="utf-8") as f:
        sites = list(csv.DictReader(f))
    out = Path(a.out) / "asof_nwp"
    out.mkdir(parents=True, exist_ok=True)
    t0 = datetime.strptime(a.first, "%Y-%m-%dT%H").replace(tzinfo=UTC)
    t1 = datetime.strptime(a.last, "%Y-%m-%dT%H").replace(tzinfo=UTC)
    data, log, weight = {}, [], 0.0
    for model in a.models.split(","):
        data[model] = {}
        run = t0
        while run <= t1:
            params = {"latitude": ",".join(s["lat"] for s in sites), "longitude": ",".join(s["lon"] for s in sites),
                      "hourly": ",".join(VARS), "models": model, "run": run.strftime("%Y-%m-%dT%H:%M"),
                      "forecast_hours": a.hours, "timezone": "GMT", "timeformat": "unixtime", "cell_selection": "nearest"}
            code, d = get(params)
            key = run.strftime("%Y-%m-%dT%HZ")
            w = len(sites) * max(1.0, len(VARS) / 10)
            weight += w
            if code == 200:
                items = d if isinstance(d, list) else [d]
                data[model][key] = {s["site_id"]: {"time": it.get("hourly", {}).get("time", []),
                                                   **{v: it.get("hourly", {}).get(v, []) for v in VARS}}
                                    for s, it in zip(sites, items)}
                nn = sum(x is not None for it in items for x in it.get("hourly", {}).get("relative_humidity_850hPa", []))
                log.append(f"{model} {key}: ok, RH850 non-null {nn}")
            else:
                log.append(f"{model} {key}: status {code} {str(d)[:160]}")
            print(log[-1], flush=True)
            run += timedelta(hours=6)
            time.sleep(4.0)   # ~33 weighted calls per request, keep well under 600 per minute
    with gzip.open(out / "asof_nwp.json.gz", "wt", encoding="utf-8") as f:
        json.dump(data, f)
    (out / "fetch_log.txt").write_text("\n".join(log) + f"\nweighted calls ~{weight:.0f}\n", encoding="utf-8")
    print(f"weighted calls ~{weight:.0f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
