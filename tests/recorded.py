"""HTTP for the tests, answered from real responses recorded on a GitHub runner on 2026-11-28 (tests/data/recorded,
listed in tests/data/README.md). Nothing here is invented: a request this file cannot answer from a recording fails
the way an unreachable service fails (TransportError), and the code under test has to cope with that.

Two limits, both deliberate:
- Open-Meteo answers come from the recorded points nearest to each requested point (the recordings are at
  25.25 N 121.5 E for spots, three points west of Taipei for light paths, 25.2 N 121.5 E for aerosol), so the tests
  that run the pipeline use the spots of Taiwan's northern tip, within one model grid cell of those points.
- Camera snapshots are never recorded (the images stay private), so a THB snapshot URL gets a 1x1 PNG: enough for
  the capture code's file handling, nothing for a judgement.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

REC = Path(__file__).resolve().parent / "data" / "recorded"
SITE_MODELS = ("ecmwf_ifs025", "ncep_gfs_seamless", "dwd_icon_seamless")
TILE_RE = re.compile(r"/terrarium/(\d+)/(\d+)/(\d+)\.png")
GIBS_BBOX = "24.9,121.3,25.3,121.7"   # the bbox of gibs_black_marble_taipei_100px.png
PNG_1X1 = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde"
           b"\x00\x00\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x03\x01\x01\x00\xc9\xfe\x92\xef\x00\x00\x00\x00IEND\xaeB`\x82")

# The north-tip spots (config/spots.csv ids) the pipeline tests forecast: within 15 km of the recorded point.
NORTH_TIP = ("s25136_121427", "s25160_121433", "s25171_121553", "s25177_121521", "s25183_121415", "s25282_121539")


def load(name: str):
    return json.loads((REC / name).read_text(encoding="utf-8"))


def _error(msg: str):
    from skyglow.ingest.transport import TransportError
    return TransportError(msg)


class RecordedTransport:
    OFFLINE = ("mesonet.agron.iastate.edu/cgi-bin", "aviationweather.gov")  # METAR: tests pass their own data

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.site = {m: load(f"om_site_{m}.json") for m in SITE_MODELS}
        self.path = load("om_path_3models.json")
        self.aq = load("om_aq.json")

    def sleep(self, _seconds: float) -> None:
        return None

    @staticmethod
    def _nearest(items: list, lat: float, lon: float, elev: float | None = None) -> dict:
        return min(items, key=lambda it: ((it["latitude"] - lat) ** 2 + (it["longitude"] - lon) ** 2,
                                          abs((it.get("elevation") or 0.0) - (elev or 0.0))))

    @staticmethod
    def _points(params: dict) -> list[tuple[float, float, float | None]]:
        lats = [float(x) for x in str(params["latitude"]).split(",")]
        lons = [float(x) for x in str(params["longitude"]).split(",")]
        elevs = [float(x) for x in str(params["elevation"]).split(",")] if params.get("elevation") else [None] * len(lats)
        return list(zip(lats, lons, elevs))

    def _forecast(self, params: dict):
        want = str(params["hourly"]).split(",")
        models = [m for m in str(params.get("models", "")).split(",") if m]
        out = []
        for la, lo, el in self._points(params):
            hourly: dict = {}
            times = None
            for m in models:
                if m in self.site:
                    h = self._nearest(self.site[m], la, lo, el)["hourly"]
                    src = {v: h.get(v) for v in want}
                else:
                    h = self._nearest(self.path, la, lo)["hourly"]
                    src = {v: h.get(f"{v}_{m}") for v in want}
                if all(v is None for v in src.values()):
                    raise _error(f"HTTP 400: model {m} or these variables were not recorded")
                times = h["time"]
                for v in want:
                    name = f"{v}_{m}" if len(models) > 1 else v
                    hourly[name] = src[v] if src[v] is not None else [None] * len(times)
            hourly["time"] = times
            out.append({"latitude": la, "longitude": lo, "elevation": el or 0.0, "utc_offset_seconds": 0,
                        "timezone": "GMT", "hourly_units": {"time": "unixtime"}, "hourly": hourly})
        return out if len(out) > 1 else out[0]

    def get_json(self, url: str, params: dict):
        self.calls.append((url, dict(params)))
        if any(h in url for h in self.OFFLINE):
            raise _error("HTTP 503: METAR services are not recorded")
        if url.endswith("/static/meta.json"):
            f = REC / f"om_meta_{url.split('/data/')[1].split('/')[0]}.json"
            if f.exists():
                return load(f.name)
            raise _error("HTTP 404: model metadata not recorded")
        if url.startswith("https://api.open-meteo.com/v1/forecast"):
            return self._forecast(params)
        if url.startswith("https://air-quality-api.open-meteo.com"):
            res = []
            for la, lo, _ in self._points(params):
                it = dict(self._nearest(self.aq, la, lo))
                it["latitude"], it["longitude"] = la, lo
                res.append(it)
            return res if len(res) > 1 else res[0]
        if url.endswith("TW__ASOS.geojson"):
            return load("iem_TW__ASOS.geojson")
        if "C-B0024-001" in url and str(params.get("StationID")) == "466910":
            return load("cwa_C-B0024-001_466910_30d.json")
        raise _error(f"HTTP 404: not recorded ({url.split('?')[0]})")

    def get_bytes(self, url: str, params: dict | None = None) -> tuple[bytes, str]:
        self.calls.append((url, dict(params or {})))
        m = TILE_RE.search(url)
        if m:
            f = REC / f"terrarium_{m.group(1)}_{m.group(2)}_{m.group(3)}.png"
            if f.exists():
                return f.read_bytes(), "image/png"
            raise _error(f"HTTP 404: tile {m.group(1)}/{m.group(2)}/{m.group(3)} not recorded")
        if "gibs.earthdata.nasa.gov" in url and f"BBOX={GIBS_BBOX}" in url and "WIDTH=100" in url:
            return (REC / "gibs_black_marble_taipei_100px.png").read_bytes(), "image/png"
        if "thb.gov.tw" in url or "cctv" in url.lower():
            return PNG_1X1, "image/png"
        raise _error(f"HTTP 404: not recorded ({url.split('?')[0]})")


def write_site_attrs(settings, ids=NORTH_TIP) -> dict:
    """Write site_attrs.json for the given spots with the attributes the production code computed from AWS Terrain
    Tiles and NASA Black Marble on the GitHub runner (tests/data/recorded/site_attrs_*.json); other spots stay without
    attributes and are not forecast."""
    from skyglow import settings as settings_mod, terrain

    body = load(SITE_ATTRS_FILE)
    sites = {k: v for k, v in body["sites"].items() if k in ids}
    out = {**{k: v for k, v in body.items() if k != "sites"}, "version": terrain.VERSION,
           "spots_hash": settings.spots_hash, "sites": sites}
    (settings.home / settings_mod.ATTRS_FILE).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    return out


SITE_ATTRS_FILE = "site_attrs_2026-11-28.json"
