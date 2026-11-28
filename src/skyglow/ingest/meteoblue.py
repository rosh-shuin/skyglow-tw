from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

from .openmeteo import Point, Series

KEYS = {
    "cloud_cover_low": ("lowclouds", "lowclouds_mean"),
    "cloud_cover_mid": ("midclouds", "midclouds_mean"),
    "cloud_cover_high": ("highclouds", "highclouds_mean"),
    "cloud_cover": ("totalcloudcover", "totalcloudcover_mean"),
    "visibility": ("visibility", "visibility_mean"),
    "sunshine_time": ("sunshinetime", "sunshine_time"),
}
LAYERS = ("cloud_cover_low", "cloud_cover_mid", "cloud_cover_high")
BLOCKS = ("data_1h", "data_3h")


def api_key(cfg: dict) -> str | None:
    return os.environ.get(cfg.get("api_key_env", "METEOBLUE_API_KEY")) or None


def url(cfg: dict) -> str:
    return cfg["base_url"].rstrip("/") + "/" + "_".join(cfg["packages"])


def params(site, key: str) -> dict:
    return {"lat": f"{site.lat:.4f}", "lon": f"{site.lon:.4f}", "asl": str(int(round(site.elev_m))), "tz": "GMT",
            "format": "json", "apikey": key}


def point(site) -> Point:
    return Point(site.lat, site.lon, site.elev_m)


def parse_time(value, offset_hours: float) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().replace("T", " ")[:16]
    dt = datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=timezone(timedelta(hours=offset_hours)))
    return int(dt.timestamp())


def parse(payload) -> tuple[Series, dict]:
    if not isinstance(payload, dict):
        raise ValueError("meteoblue response is not an object")
    if payload.get("error") or payload.get("error_message"):
        raise ValueError(f"meteoblue error: {payload.get('error_message') or payload.get('error')}")
    meta = payload.get("metadata") or {}
    offset = float(meta.get("utc_timeoffset") or 0.0)
    name = next((k for k in BLOCKS if payload.get(k)), None)
    block = payload.get(name) or {}
    times = [parse_time(t, offset) for t in block.get("time") or []]
    data = {}
    for ours, candidates in KEYS.items():
        arr = next((block[c] for c in candidates if c in block), None)
        if arr is not None and len(arr) == len(times):
            data[ours] = [None if v is None else float(v) for v in arr]
    if not times or not all(k in data for k in LAYERS):
        raise ValueError(f"meteoblue response lacks cloud layers in {BLOCKS}; "
                         f"blocks: {sorted(k for k in payload if k.startswith('data_'))}, keys: {sorted(block)[:20]}")
    return Series(times, data), {**meta, "block": name}


def page_url(site, view: str = "week") -> str:
    lat = f"{abs(site.lat):.3f}{'N' if site.lat >= 0 else 'S'}"
    lon = f"{abs(site.lon):.3f}{'E' if site.lon >= 0 else 'W'}"
    if site.elev_m is None:  # no terrain data for the spot yet: the page without an altitude
        return f"https://www.meteoblue.com/en/weather/{view}/{lat}{lon}"
    return f"https://www.meteoblue.com/en/weather/{view}/{lat}{lon}{int(round(site.elev_m))}_Asia%2FTaipei"
