"""Connectivity check from wherever this runs (a GitHub-hosted runner sits in a US data centre).

  python -m skyglow.probe

Tries each data source once and writes a table to $GITHUB_STEP_SUMMARY. Run it once after setting up the
repository: whether the provincial-highway cameras answer requests from outside Taiwan is not documented anywhere.
"""
from __future__ import annotations

import os
import sys
import time

import requests

from . import cameras as cammod
from . import redact
from . import settings as settings_mod
from .ingest import cctv, cwa


def _try(name: str, fn) -> dict:
    t0 = time.time()
    try:
        detail = fn()
        return {"source": name, "ok": True, "seconds": round(time.time() - t0, 2), "detail": detail}
    except Exception as exc:
        return {"source": name, "ok": False, "seconds": round(time.time() - t0, 2),
                "detail": redact.text(f"{type(exc).__name__}: {exc}")[:160]}


def run(settings, session=None) -> list[dict]:
    s = session or requests.Session()
    s.headers.setdefault("User-Agent", cctv.USER_AGENT)
    m = settings.models
    out = []

    def openmeteo():
        r = s.get(m["forecast_api"], params={"latitude": 24.137, "longitude": 121.276, "hourly": "cloud_cover_low",
                                             "forecast_days": 1}, timeout=30)
        r.raise_for_status()
        return f"{len(r.json()['hourly']['time'])} hours"

    out.append(_try("Open-Meteo", openmeteo))
    thb = (cammod.cfg(settings).get("sources") or {}).get("thb") or {}
    records: list = []

    def thb_list():
        r = s.get(thb.get("list_url", "https://thbapp.thb.gov.tw/opendata/cctv/info/cctvs.xml"), timeout=60)
        r.raise_for_status()
        records.extend(cctv.parse_list(r.content))
        return f"{len(records)} cameras, {sum(1 for x in records if x['snapshot_url'])} with a snapshot URL"

    out.append(_try("公路局鏡頭清單", thb_list))

    def thb_snapshot():
        ids = {c.get("cctv_id") for c in cammod.load_all(settings) if c.get("capture") == "thb"}
        rec = next((x for x in records if x["id"] in ids and x["snapshot_url"]), None) or next(
            (x for x in records if x["snapshot_url"]), None)
        if rec is None:
            raise RuntimeError("no camera with a snapshot URL in the list")
        data = cctv.fetch_image(rec["snapshot_url"], 20.0)
        return f"{rec['id']}: {len(data)} bytes ({cctv.image_kind(data)})"

    out.append(_try("公路局快照", thb_snapshot))
    wrf = (m.get("providers") or {}).get("cwa_wrf") or {}
    if wrf:
        def sidecar():
            info = cwa.run_info(lambda url, params: s.get(url, timeout=30).json(), wrf["base_url"], wrf["dataset"])
            head = s.head(cwa.wrf_url(wrf["base_url"], wrf["dataset"], 6, "grb2"), timeout=30)
            size = int(head.headers.get("Content-Length", 0)) / 1e6
            return f"init {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime(info['init_ts']))}; 6 h file {size:.0f} MB"

        out.append(_try("氣象署 WRF（AWS）", sidecar))
    key_env = ((m.get("providers") or {}).get("cwa") or {}).get("api_key_env", "CWA_API_KEY")
    if os.environ.get(key_env):
        def obs():
            r = s.get(cwa.api_url("O-A0003-001"), params={"Authorization": os.environ[key_env], "format": "JSON"}, timeout=60)
            r.raise_for_status()
            return f"{len(cwa.parse_stations(r.json(), 'O-A0003-001'))} stations"

        out.append(_try("氣象署測站觀測", obs))
    else:
        out.append({"source": "氣象署測站觀測", "ok": None, "seconds": 0, "detail": f"{key_env} not set"})
    return out


def markdown(rows: list[dict]) -> str:
    mark = {True: "✅", False: "❌", None: "—"}
    lines = ["| 資料來源 | 結果 | 秒 | 說明 |", "|---|---|---|---|"]
    lines += [f"| {r['source']} | {mark[r['ok']]} | {r['seconds']} | {r['detail']} |" for r in rows]
    return "\n".join(lines) + "\n"


def main() -> int:
    rows = run(settings_mod.load())
    text = markdown(rows)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as f:
            f.write(text)
    return 0 if all(r["ok"] is not False for r in rows[:1]) else 1


if __name__ == "__main__":
    sys.exit(main())
