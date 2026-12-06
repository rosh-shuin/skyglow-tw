"""Feasibility probe for hourly go/no-go numbers (2026-12-06).

1. Open-Meteo meta.json for several models: how often each runs and how long after its start time it is served.
2. JMA MSM (runs every 3 hours) at the project's cloud-sea and glaze spots: which spots get data, and the time step
   of the surface and pressure-level fields.
3. JMA MSM in the Single Runs archive: can past runs be fetched for replays and verification?

Writes <out>/probe_hourly/{meta,msm_live,msm_archive}.json and report.md. Only numbers from the API are recorded.
"""
from __future__ import annotations

import argparse
import csv
import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

UTC = timezone.utc
META = "https://api.open-meteo.com/data/{m}/static/meta.json"
FC = "https://api.open-meteo.com/v1/forecast"
SR = "https://single-runs-api.open-meteo.com/v1/forecast"
META_IDS = ["ecmwf_ifs025", "ncep_gfs025", "dwd_icon", "jma_msm", "jma_gsm", "ecmwf_aifs025_single",
            "ukmo_global_deterministic_10km", "cma_grapes_global", "kma_gdps", "meteofrance_arpege_world025"]
LEVELS = [1000, 975, 950, 925, 900, 850, 800, 700]
SURF = ["cloud_cover_low", "cloud_cover_mid", "cloud_cover_high", "relative_humidity_2m"]
PRES = [f"{v}_{p}hPa" for p in LEVELS for v in ("temperature", "relative_humidity", "geopotential_height")]
S = requests.Session()
S.headers["User-Agent"] = "skyglow-tw feasibility probe (github.com/rosh-shuin/skyglow-tw)"


def iso(ts) -> str | None:
    return None if ts is None else datetime.fromtimestamp(int(ts), UTC).strftime("%Y-%m-%d %H:%MZ")


def get(url, params=None):
    for attempt in range(4):
        try:
            r = S.get(url, params=params, timeout=(20, 120))
        except requests.RequestException as exc:
            err = repr(exc)
            time.sleep(5 * (attempt + 1))
            continue
        if r.status_code in (429,) or r.status_code >= 500:
            err = f"HTTP {r.status_code}: {r.text[:200]}"
            time.sleep(20 * (attempt + 1))
            continue
        return r.status_code, (r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text[:300])
    return None, err


def meta() -> dict:
    out = {}
    for m in META_IDS:
        code, d = get(META.format(m=m))
        if code != 200 or not isinstance(d, dict):
            out[m] = {"status": code, "error": str(d)[:200]}
            continue
        init, avail = d.get("last_run_initialisation_time"), d.get("last_run_availability_time")
        out[m] = {"status": 200, "last_run": iso(init), "available_at": iso(avail),
                  "lag_h": None if not (init and avail) else round((avail - init) / 3600, 2),
                  "update_interval_h": None if not d.get("update_interval_seconds") else d["update_interval_seconds"] / 3600,
                  "time_step_h": None if not d.get("temporal_resolution_seconds") else d["temporal_resolution_seconds"] / 3600}
    return out


def steps(times, values) -> dict:
    ok = [t for t, v in zip(times, values) if v is not None]
    gaps = sorted({(b - a) // 3600 for a, b in zip(ok, ok[1:])})
    return {"n": len(values), "non_null": len(ok), "step_h": gaps[:4], "first": iso(ok[0]) if ok else None,
            "last": iso(ok[-1]) if ok else None}


def msm_live(sites: list[dict]) -> dict:
    params = {"latitude": ",".join(str(s["lat"]) for s in sites), "longitude": ",".join(str(s["lon"]) for s in sites),
              "hourly": ",".join(SURF + PRES), "models": "jma_msm", "forecast_days": 2, "timezone": "GMT",
              "timeformat": "unixtime", "cell_selection": "nearest"}
    code, d = get(FC, params)
    if code != 200:
        return {"status": code, "error": str(d)[:300]}
    items = d if isinstance(d, list) else [d]
    out = []
    for s, it in zip(sites, items):
        h = it.get("hourly", {})
        t = h.get("time", [])
        surf = {v: steps(t, h.get(v, [])) for v in SURF}
        pres = {v: steps(t, h.get(v, [])) for v in PRES}
        out.append({"site_id": s["site_id"], "name": s["name"], "lat": s["lat"], "lon": s["lon"],
                    "grid_lat": it.get("latitude"), "grid_lon": it.get("longitude"), "grid_elev": it.get("elevation"),
                    "surface": surf, "pressure": pres,
                    "surface_ok": all(x["non_null"] > 0 for x in surf.values()),
                    "pressure_ok": all(x["non_null"] > 0 for x in pres.values()),
                    "levels_with_data": sorted({int(v.split("_")[-1][:-3]) for v, x in pres.items() if x["non_null"] > 0})})
    return {"status": 200, "sites": out}


def msm_archive(site: dict) -> dict:
    runs = []
    t = datetime(2026, 12, 4, 0, tzinfo=UTC)
    while t <= datetime(2026, 12, 6, 3, tzinfo=UTC):
        runs.append(t)
        t += timedelta(hours=3)
    runs += [datetime(2026, m, d, 0, tzinfo=UTC) for m, d in ((4, 2), (7, 1), (10, 1), (11, 1))]
    out = []
    for run in runs:
        params = {"latitude": site["lat"], "longitude": site["lon"],
                  "hourly": "cloud_cover_low,relative_humidity_850hPa,temperature_850hPa", "models": "jma_msm",
                  "run": run.strftime("%Y-%m-%dT%H:%M"), "timezone": "GMT", "timeformat": "unixtime",
                  "cell_selection": "nearest"}
        code, d = get(SR, params)
        row = {"run": run.strftime("%Y-%m-%d %HZ"), "status": code}
        if code == 200 and isinstance(d, dict):
            h = d.get("hourly", {})
            row.update({v: steps(h.get("time", []), h.get(v, [])) for v in
                        ("cloud_cover_low", "relative_humidity_850hPa", "temperature_850hPa")})
        else:
            row["error"] = str(d)[:200]
        out.append(row)
        time.sleep(0.5)
    return {"site": site["name"], "runs": out}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="results")
    ap.add_argument("--sites", default="probe_sites.csv")
    a = ap.parse_args()
    out = Path(a.out) / "probe_hourly"
    out.mkdir(parents=True, exist_ok=True)
    with open(a.sites, encoding="utf-8") as f:
        sites = [{**r, "lat": float(r["lat"]), "lon": float(r["lon"])} for r in csv.DictReader(f)]
    started = datetime.now(UTC)
    m = meta()
    (out / "meta.json").write_text(json.dumps({"checked_at": started.strftime("%Y-%m-%d %H:%MZ"), "models": m},
                                              ensure_ascii=False, indent=1), encoding="utf-8")
    live = msm_live(sites)
    (out / "msm_live.json").write_text(json.dumps(live, ensure_ascii=False, indent=1), encoding="utf-8")
    probe_site = next((s for s in sites if "合歡" in s["name"]), sites[len(sites) // 2])
    arch = msm_archive(probe_site)
    (out / "msm_archive.json").write_text(json.dumps(arch, ensure_ascii=False, indent=1), encoding="utf-8")

    lines = [f"# Hourly go/no-go feasibility probe ({started:%Y-%m-%d %H:%M} UTC)", "", "## Open-Meteo meta.json", "",
             "| model | last run | served at | lag h | runs every h | step h |", "|---|---|---|---|---|---|"]
    for k, v in m.items():
        lines.append(f"| {k} | {v.get('last_run')} | {v.get('available_at')} | {v.get('lag_h')} | "
                     f"{v.get('update_interval_h')} | {v.get('time_step_h')} |" if v.get("status") == 200
                     else f"| {k} | status {v.get('status')} | | | | |")
    lines += ["", "## JMA MSM at the cloud-sea / glaze spots (live forecast API)", ""]
    if live.get("status") == 200:
        ss = live["sites"]
        lines.append(f"- spots: {len(ss)}; surface fields present: {sum(s['surface_ok'] for s in ss)}; "
                     f"all 8 pressure levels present: {sum(s['pressure_ok'] for s in ss)}")
        if ss:
            s0 = ss[0]
            lines.append(f"- time steps at {s0['name']}: surface {s0['surface']['cloud_cover_low']['step_h']}, "
                         f"RH 850 hPa {s0['pressure']['relative_humidity_850hPa']['step_h']}, "
                         f"levels with data {s0['levels_with_data']}")
        miss = [s["name"] for s in ss if not (s["surface_ok"] and s["pressure_ok"])]
        lines.append(f"- spots missing any field: {miss}")
    else:
        lines.append(f"- request failed: {live}")
    lines += ["", f"## JMA MSM Single Runs archive at {arch['site']}", "", "| run | status | low cloud non-null | RH850 non-null | RH850 step h |",
              "|---|---|---|---|---|"]
    for r in arch["runs"]:
        if r["status"] == 200:
            lines.append(f"| {r['run']} | 200 | {r['cloud_cover_low']['non_null']}/{r['cloud_cover_low']['n']} | "
                         f"{r['relative_humidity_850hPa']['non_null']}/{r['relative_humidity_850hPa']['n']} | "
                         f"{r['relative_humidity_850hPa']['step_h']} |")
        else:
            lines.append(f"| {r['run']} | {r['status']} | {r.get('error', '')[:80]} | | |")
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
