"""Official, automatable camera sources.

公路局「省道交控路側設備資料」(data.gov.tw dataset 29817, 政府資料開放授權條款-第1版) publishes every
provincial-highway CCTV with its position, a video stream URL and, for most cameras, a ``/snapshot``
still-image URL. The list is parsed without assuming exact tag names or namespace, so schema
revisions (v1/v2 of 交通資料標準) do not break it.
"""
from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from pathlib import Path

from ..mathutil import haversine_km

JPEG_SOI = b"\xff\xd8"
JPEG_EOI = b"\xff\xd9"
PNG_MAGIC = b"\x89PNG"
USER_AGENT = "skyglow-tw (non-commercial sky forecast verification)"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_list(data: bytes) -> list[dict]:
    root = ET.fromstring(data)
    out = []
    for el in root.iter():
        fields = {_local(k.tag): (k.text or "").strip() for k in el if len(k) == 0}
        if not fields.get("CCTVID"):
            continue
        urls = [v for v in fields.values() if v.lower().startswith("http")]
        snap = next((v for k, v in fields.items() if v and ("snapshot" in k.lower() or "image" in k.lower())), None)
        snap = snap or next((u for u in urls if u.rstrip("/").lower().endswith("/snapshot")), None)
        stream = fields.get("VideoStreamURL") or next((u for u in urls if u != snap), None)
        try:
            lat, lon = float(fields["PositionLat"]), float(fields["PositionLon"])
        except (KeyError, ValueError):
            continue
        out.append({"id": fields["CCTVID"], "lat": lat, "lon": lon, "snapshot_url": snap, "stream_url": stream,
                    "road": fields.get("RoadName"), "mile": fields.get("LocationMile"),
                    "direction": fields.get("RoadDirection"), "authority": fields.get("SubAuthorityCode")})
    return out


def nearby(records: list[dict], lat: float, lon: float, radius_km: float, limit: int | None = None) -> list[dict]:
    out = []
    for r in records:
        d = haversine_km(lat, lon, r["lat"], r["lon"])
        if d <= radius_km:
            out.append({**r, "distance_km": round(d, 3)})
    out.sort(key=lambda r: r["distance_km"])
    return out[:limit] if limit else out


def image_kind(data: bytes) -> str | None:
    if data.startswith(JPEG_SOI):
        return "jpg"
    if data.startswith(PNG_MAGIC):
        return "png"
    return None


def first_jpeg(chunks, max_bytes: int = 4_000_000) -> bytes:
    """First complete JPEG in an MJPEG (multipart/x-mixed-replace) stream."""
    buf = b""
    for chunk in chunks:
        if not chunk:
            continue
        buf += chunk
        start = buf.find(JPEG_SOI)
        if start < 0:
            buf = buf[-1:]
            continue
        end = buf.find(JPEG_EOI, start + 2)
        if end >= 0:
            return buf[start:end + 2]
        if start:
            buf = buf[start:]
        if len(buf) > max_bytes:
            break
    raise ValueError("no complete JPEG frame in stream")


def requests_opener(url: str, timeout: float):
    import requests

    r = requests.get(url, timeout=timeout, stream=True, headers={"User-Agent": USER_AGENT})
    r.raise_for_status()
    return r.headers.get("Content-Type", ""), r.iter_content(chunk_size=16384), r.close


# When a camera is down, THB answers with a 1024 x 1024 stand-in picture (a wrench for maintenance, a red cross for
# no signal) instead of an error. Live frames are 320 x 180 up to 1280 x 720, never square; on 2026-11-29 morning the
# stand-ins scored as "a lot of sky" in discovery, so they are refused here.
PLACEHOLDER_SIZES = {(1024, 1024)}


def is_placeholder(data: bytes) -> bool:
    try:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(data)) as im:
            return tuple(im.size) in PLACEHOLDER_SIZES
    except Exception:
        return False


def fetch_image(url: str, timeout: float = 15.0, opener=None) -> bytes:
    ctype, chunks, close = (opener or requests_opener)(url, timeout)
    try:
        if "multipart" in ctype.lower():
            data = first_jpeg(chunks)
        else:
            data = b"".join(chunks)
            if image_kind(data) is None:
                data = first_jpeg([data])
    finally:
        if close:
            close()
    if image_kind(data) is None:
        raise ValueError(f"not an image (content-type {ctype!r})")
    if is_placeholder(data):
        raise ValueError("公路局替代圖（鏡頭維修中或沒有訊號），不是即時畫面")
    return data


def newest_in_folder(folder: str | Path, now: float, max_age_s: float) -> Path | None:
    best = None
    for p in Path(folder).glob("*"):
        if p.suffix.lower() not in (".jpg", ".jpeg", ".png") or not p.is_file():
            continue
        m = p.stat().st_mtime
        if now - m <= max_age_s and (best is None or m > best[0]):
            best = (m, p)
    return best[1] if best else None


def polite_sleep(seconds: float) -> None:
    if seconds > 0:
        time.sleep(seconds)
