"""Deterministic stand-in for the Open-Meteo / meteoblue HTTP APIs.

Used only by the test suite. Production code paths call
``skyglow.ingest.transport.make_transport()``, which always returns the real
HTTP client; tests replace that factory in ``conftest.py``.
"""
from __future__ import annotations

import math
import time

from skyglow import timeutil
from skyglow.mathutil import clip


class SyntheticTransport:
    def __init__(self, missing_levels: tuple[int, ...] = (975, 950, 900, 800)):
        self.missing_levels = missing_levels
        self.calls: list[tuple[str, dict]] = []

    PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
           b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82")

    OFFLINE = ("mesonet.agron.iastate.edu", "aviationweather.gov")  # no airport reports in tests unless given

    def sleep(self, _seconds: float) -> None:
        return None

    def get_bytes(self, url: str, params: dict | None = None) -> tuple[bytes, str]:
        self.calls.append((url, dict(params or {})))
        if any(h in url for h in self.OFFLINE):
            from skyglow.ingest.transport import TransportError

            raise TransportError("synthetic transport has no METAR data")
        return self.PNG, "image/png"

    def meteoblue(self, params: dict, now: int, step_hours: int = 1) -> dict:
        lat, lon = float(params["lat"]), float(params["lon"])
        start = now - now % 86400
        stamps = [start + 3600 * step_hours * i for i in range(24 * 7 // step_hours)]
        block = {"time": [time.strftime("%Y-%m-%d %H:%M", time.gmtime(t)) for t in stamps]}
        for ours, theirs in (("cloud_cover_low", "lowclouds"), ("cloud_cover_mid", "midclouds"),
                             ("cloud_cover_high", "highclouds")):
            block[theirs] = [self.value(ours, lat, lon, t, 3) for t in stamps]
        block["totalcloudcover"] = [max(a, b, c) for a, b, c in zip(block["lowclouds"], block["midclouds"], block["highclouds"])]
        block["visibility"] = [20000] * len(stamps)
        block["sunshinetime"] = [30] * len(stamps)
        return {"metadata": {"latitude": lat, "longitude": lon, "height": int(float(params.get("asl", 0))),
                             "timezone_abbrevation": "GMT", "utc_timeoffset": 0.0},
                "units": {"time": "YYYY-MM-DD hh:mm", "lowclouds": "percent"}, f"data_{step_hours}h": block}

    def get_json(self, url: str, params: dict):
        self.calls.append((url, dict(params)))
        if "cwaopendata" in url or "opendata.cwa.gov.tw" in url or any(h in url for h in self.OFFLINE):
            from skyglow.ingest.transport import TransportError

            raise TransportError("synthetic transport has no CWA data")
        now = timeutil.now_ts()
        if "meteoblue" in url:
            return self.meteoblue(params, now, 3 if url.endswith("-3h") else 1)
        if url.endswith("meta.json"):
            init = now - now % 21600 - 21600
            return {"last_run_initialisation_time": init, "last_run_availability_time": init + 18000,
                    "last_run_modification_time": init + 17000, "temporal_resolution_seconds": 3600,
                    "update_interval_seconds": 21600}
        lats = [float(x) for x in str(params["latitude"]).split(",")]
        lons = [float(x) for x in str(params["longitude"]).split(",")]
        variables = str(params["hourly"]).split(",")
        models = [m for m in str(params.get("models", "")).split(",") if m]
        if "start_date" in params:
            start = timeutil.parse_iso(f"{params['start_date']}T00:00+00:00")
            end = timeutil.parse_iso(f"{params['end_date']}T00:00+00:00") + 86400
            times = list(range(start, end, 3600))
        elif "run" in params:
            start = timeutil.parse_iso(f"{params['run']}+00:00")
            times = [start + 3600 * i for i in range(24 * int(params.get("forecast_days", 3)))]
        else:
            days = int(params.get("forecast_days", 3))
            start = now - now % 86400
            times = [start + 3600 * i for i in range(24 * days)]
        items = []
        for la, lo in zip(lats, lons):
            hourly: dict = {"time": times}
            for v in variables:
                if len(models) > 1:
                    for mi, m in enumerate(models):
                        hourly[f"{v}_{m}"] = [self.value(v, la, lo, t, mi) for t in times]
                else:
                    hourly[v] = [self.value(v, la, lo, t, 0) for t in times]
            items.append({"latitude": la, "longitude": lo, "elevation": 0.0, "utc_offset_seconds": 0,
                          "timezone": "GMT", "hourly_units": {"time": "unixtime"}, "hourly": hourly})
        return items if len(items) > 1 else items[0]

    def value(self, var: str, lat: float, lon: float, t: int, mi: int):
        ph = 2 * math.pi * (t % 86400) / 86400
        day = 2 * math.pi * t / (86400 * 3.0)
        base = lat * 0.7 + lon * 0.3 + mi * 0.9
        if var == "cloud_cover_low":
            return round(clip(45 + 50 * math.sin(day + base), 0, 100), 1)
        if var == "cloud_cover_mid":
            return round(clip(40 + 45 * math.sin(1.3 * day + base + 1.0), 0, 100), 1)
        if var == "cloud_cover_high":
            return round(clip(45 + 50 * math.cos(0.8 * day + base), 0, 100), 1)
        if var == "relative_humidity_2m":
            return round(clip(78 + 15 * math.sin(ph + base), 30, 100), 1)
        if var == "precipitation":
            return round(max(0.0, 2.0 * math.sin(2 * day + base) - 1.4), 2)
        if var == "precipitation_probability":
            return None if mi == 0 else round(clip(30 + 40 * math.sin(2 * day + base), 0, 100))
        if var == "temperature_2m":
            return round(22 + 4 * math.sin(ph - 2), 1)
        if var == "wind_speed_10m":
            return round(3 + 2 * abs(math.sin(ph + base)), 1)
        if var == "aerosol_optical_depth":
            return round(0.15 + 0.25 * (1 + math.sin(day + base)) / 2, 3)
        if var == "pm2_5":
            return round(10 + 25 * (1 + math.sin(0.7 * day + base)) / 2, 1)
        if var.endswith("hPa"):
            name, level = var.rsplit("_", 1)
            p = float(level[:-3])
            if mi == 0 and int(p) in self.missing_levels:
                return None
            z = 44330.8 * (1 - (p / 1013.25) ** 0.190263)
            top = 1300 + 1000 * math.sin(day + base)
            if name == "geopotential_height":
                return round(z, 1)
            if name == "temperature":
                return round(24 - 6.5 * z / 1000 + 5.0 * math.exp(-(((z - top - 150) / 250) ** 2)), 2)
            if name == "relative_humidity":
                if z <= top:
                    return 97.0
                return round(clip(97 - (z - top) / 12, 35, 97), 1)
            if name == "wind_speed":
                return round(3 + 2 * z / 1000 + mi, 1)
        return None
