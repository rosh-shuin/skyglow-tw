"""Himawari-9 cloud products around each spot: is there a cloud deck below it, and how high do clouds reach?

Source: NOAA's Himawari-9 Level-2 cloud products on AWS (bucket `noaa-himawari9`, prefix `AHI-L2-FLDK-Clouds`,
public, no key; folders for 2023 onward, one scan every 10 minutes; checked 2026-12-06). One scan has a cloud-height
file (AHI-CHGT, 766 MB) and a cloud-mask file (AHI-CMSK, 346 MB), NetCDF-4 with 200 x 200 gzip chunks on the 5500 x
5500 full-disk grid, so only the chunks around Taiwan are read, with HTTP range requests.

Per spot, for the scan that starts on the hour, over an inner disk (radius `r_in_km`) and a ring around it (out to
`r_out_km`): the share of pixels that are cloudy (CloudMask "probably cloudy" or "cloudy") with a cloud top below the
spot (top < elevation - margin), around its level (up to elevation + `high_m`), high above it, or of unknown height;
the median depth of the deck below the spot; and the class of the pixel nearest to the spot.

`label` turns that into the truth the short-range model learns from: 1 = a deck below covers at least `sea_min` of
the disk and little cloud sits around the spot's level; 0 = the spot is in cloud, or there is no deck below and the
view is not hidden by high cloud; None = hidden by high cloud or in between.
"""
from __future__ import annotations

import io
import math
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import numpy as np

BUCKET = "https://noaa-himawari9.s3.amazonaws.com"
PREFIX = "AHI-L2-FLDK-Clouds"
PRODUCTS = ("CHGT", "CMSK")
# Himawari full-disk 2 km fixed grid, CGMS normalised geostationary projection (JMA HSD: CFAC = LFAC = 20466275,
# COFF = LOFF = 2750.5, sub-satellite point 140.7 E). Only used to find roughly where Taiwan is; the files' own
# latitude/longitude arrays decide which pixels belong to which spot.
SUB_LON = 140.7
CFAC = 20466275.0
COFF = 2750.5
STATE = {"clear": 0, "below": 1, "level": 2, "high": 3, "unknown": 4}
FIELDS = ("n", "f_cloud", "f_below", "f_level", "f_high", "f_unk", "gap_m",
          "r_below", "r_level", "r_high", "r_unk", "state")
DEFAULTS = {"r_in_km": 10.0, "r_out_km": 30.0, "margin_m": 150.0, "high_m": 1500.0, "sea_min": 0.3,
            "level_max": 0.2, "level_block": 0.5, "none_max": 0.1, "hidden_max": 0.5, "min_pixels": 8,
            "bbox": [21.7, 119.9, 25.6, 122.2], "block_kb": 256}


def cfg_of(settings) -> dict:
    return {**DEFAULTS, **((settings.scoring.get("nowcast") or {}).get("sat") or {})} if settings else dict(DEFAULTS)


class RangeFile(io.RawIOBase):
    """Read-only file over HTTP range requests with a block cache. `fetched` counts the bytes downloaded."""

    def __init__(self, session, url: str, block: int = 1 << 18, timeout: float = 120.0):
        super().__init__()
        self.s, self.url, self.block, self.timeout = session, url, int(block), timeout
        self.pos, self.cache, self.fetched, self.requests = 0, {}, 0, 0
        r = session.head(url, timeout=60)
        if r.status_code != 200:
            raise FileNotFoundError(f"{url}: HTTP {r.status_code}")
        self.size = int(r.headers["Content-Length"])

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, off, whence=0):
        self.pos = off if whence == 0 else self.pos + off if whence == 1 else self.size + off
        return self.pos

    def _blk(self, i: int) -> bytes:
        if i not in self.cache:
            a = i * self.block
            b = min(self.size, a + self.block) - 1
            for attempt in range(4):
                try:
                    r = self.s.get(self.url, headers={"Range": f"bytes={a}-{b}"}, timeout=self.timeout)
                    if r.status_code in (200, 206):
                        break
                    err = f"HTTP {r.status_code}"
                except Exception as exc:  # network hiccup: retried
                    err = repr(exc)
                time.sleep(2 * (attempt + 1))
            else:
                raise OSError(f"range read failed for {self.url}: {err}")
            self.cache[i] = r.content
            self.fetched += len(r.content)
            self.requests += 1
        return self.cache[i]

    def readinto(self, buf) -> int:
        n = min(len(buf), self.size - self.pos)
        if n <= 0:
            return 0
        out, p = bytearray(), self.pos
        while len(out) < n:
            i, o = divmod(p, self.block)
            chunk = self._blk(i)[o:o + n - len(out)]
            if not chunk:
                break
            out += chunk
            p += len(chunk)
        buf[:len(out)] = out
        self.pos += len(out)
        return len(out)


def _list(session, prefix: str) -> list[str]:
    r = session.get(BUCKET, params={"list-type": "2", "prefix": prefix}, timeout=60)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
    return [c.find(ns + "Key").text for c in root.iter(ns + "Contents")]


def scan_keys(session, hour_ts: int, minutes=(0, 10)) -> dict | None:
    """Keys of the cloud-height and cloud-mask files of the scan starting at `hour_ts` (UTC, on the hour); the next
    scan if that one is missing (a few slots a day are skipped for housekeeping)."""
    t = time.gmtime(int(hour_ts))
    for mm in minutes:
        prefix = f"{PREFIX}/{t.tm_year:04d}/{t.tm_mon:02d}/{t.tm_mday:02d}/{t.tm_hour:02d}{mm:02d}/"
        try:
            keys = _list(session, prefix)
        except Exception:
            continue
        found = {p: k for k in keys for p in PRODUCTS if f"/AHI-{p}_" in k}
        if all(p in found for p in PRODUCTS):
            return {**found, "scan_ts": int(hour_ts) + mm * 60}
    return None


def approx_pixel(lat: float, lon: float) -> tuple[float, float]:
    """(row, column), 0-based, of a latitude/longitude on the full-disk 2 km grid (CGMS LRIT/HRIT formulas)."""
    lat_r, dlon = math.radians(lat), math.radians(lon - SUB_LON)
    c_lat = math.atan(0.993305616 * math.tan(lat_r))
    rl = 6356.7523 / math.sqrt(1.0 - 0.00669438444 * math.cos(c_lat) ** 2)
    r1 = 42164.0 - rl * math.cos(c_lat) * math.cos(dlon)
    r2 = -rl * math.cos(c_lat) * math.sin(dlon)
    r3 = rl * math.sin(c_lat)
    rn = math.sqrt(r1 * r1 + r2 * r2 + r3 * r3)
    x = math.degrees(math.atan(-r2 / r1))
    y = math.degrees(math.asin(-r3 / rn))
    return COFF + y * CFAC / 65536.0 - 1.0, COFF + x * CFAC / 65536.0 - 1.0


@dataclass
class Window:
    r0: int
    r1: int
    c0: int
    c1: int
    lat: np.ndarray
    lon: np.ndarray


def _clean(a: np.ndarray, lo: float, hi: float) -> np.ndarray:
    a = np.asarray(a, dtype=np.float64)
    return np.where((a >= lo) & (a <= hi), a, np.nan)


def locate(h, bbox, pad: int = 40, tries: int = 3) -> Window:
    """The rows and columns covering `bbox` [lat0, lon0, lat1, lon1], with their latitudes and longitudes, read from
    the file around the rough position the projection formula gives (moved and widened if it does not cover it)."""
    lat0, lon0, lat1, lon1 = bbox
    corners = [approx_pixel(a, b) for a in (lat0, lat1) for b in (lon0, lon1)]
    r0 = int(min(c[0] for c in corners)) - pad
    r1 = int(max(c[0] for c in corners)) + pad
    c0 = int(min(c[1] for c in corners)) - pad
    c1 = int(max(c[1] for c in corners)) + pad
    nr, nc = h["Latitude"].shape
    for _ in range(tries):
        r0, c0 = max(0, r0), max(0, c0)
        r1, c1 = min(nr, r1), min(nc, c1)
        la = _clean(h["Latitude"][r0:r1, c0:c1], -90, 90)
        lo = _clean(h["Longitude"][r0:r1, c0:c1], -180, 180)
        inside = (la >= lat0) & (la <= lat1) & (lo >= lon0) & (lo <= lon1)
        if not inside.any():
            raise RuntimeError(f"no pixel of {bbox} in rows {r0}-{r1}, columns {c0}-{c1}")
        rows, cols = np.where(inside)
        grow = False
        if rows.min() == 0 and r0 > 0:
            r0 -= pad; grow = True
        if rows.max() == la.shape[0] - 1 and r1 < nr:
            r1 += pad; grow = True
        if cols.min() == 0 and c0 > 0:
            c0 -= pad; grow = True
        if cols.max() == la.shape[1] - 1 and c1 < nc:
            c1 += pad; grow = True
        if not grow:
            a0, a1 = r0 + int(rows.min()), r0 + int(rows.max()) + 1
            b0, b1 = c0 + int(cols.min()), c0 + int(cols.max()) + 1
            return Window(a0, a1, b0, b1, la[a0 - r0:a1 - r0, b0 - c0:b1 - c0], lo[a0 - r0:a1 - r0, b0 - c0:b1 - c0])
    raise RuntimeError(f"could not cover {bbox} after {tries} tries")


@dataclass
class Geom:
    site_id: str
    elev: float
    inner: np.ndarray
    ring: np.ndarray
    nearest: int


def geometry(win: Window, sites, r_in_km: float, r_out_km: float) -> list[Geom]:
    """Pixels of the window within `r_in_km` of each spot (inner disk), between that and `r_out_km` (ring), and the
    one nearest to it, as flat indices into the window. `sites`: objects with id, lat, lon, elev_m."""
    out = []
    la, lo = win.lat.ravel(), win.lon.ravel()
    for s in sites:
        if s.elev_m is None:
            continue
        dy = (la - s.lat) * 110.57
        dx = (lo - s.lon) * 111.32 * math.cos(math.radians(s.lat))
        d = np.sqrt(dx * dx + dy * dy)
        d = np.where(np.isnan(d), np.inf, d)
        out.append(Geom(s.id, float(s.elev_m), np.where(d <= r_in_km)[0], np.where((d > r_in_km) & (d <= r_out_km))[0],
                        int(np.argmin(d))))
    return out


def _classes(top: np.ndarray, mask: np.ndarray, elev: float, margin: float, high: float):
    valid = mask >= 0
    cloudy = valid & (mask >= 2)
    has = cloudy & ~np.isnan(top)
    below = has & (top < elev - margin)
    level = has & (top >= elev - margin) & (top < elev + high)
    hi = has & (top >= elev + high)
    unk = cloudy & np.isnan(top)
    return valid, cloudy, below, level, hi, unk


def site_features(top: np.ndarray, mask: np.ndarray, g: Geom, cfg: dict) -> dict:
    """Fractions over the inner disk (f_*) and the ring (r_*), the median depth of the deck below the spot (gap_m)
    and the class of the nearest pixel (state). `top` in metres with NaN where unknown, `mask` 0..3 with -1 missing."""
    margin, high = float(cfg["margin_m"]), float(cfg["high_m"])
    t, m = top.ravel(), mask.ravel()
    out: dict = {}
    for tag, idx in (("f", g.inner), ("r", g.ring)):
        valid, cloudy, below, level, hi, unk = _classes(t[idx], m[idx], g.elev, margin, high)
        n = int(valid.sum())
        if tag == "f":
            out["n"] = n
            out["f_cloud"] = None if n == 0 else round(float(cloudy.sum()) / n, 4)
            deep = g.elev - t[idx][below]
            out["gap_m"] = None if deep.size == 0 else round(float(np.median(deep)), 1)
        for name, arr in (("below", below), ("level", level), ("high", hi), ("unk", unk)):
            out[f"{tag}_{name}"] = None if n == 0 else round(float(arr.sum()) / n, 4)
    i = g.nearest
    valid, cloudy, below, level, hi, unk = _classes(t[i:i + 1], m[i:i + 1], g.elev, margin, high)
    out["state"] = (None if not valid[0] else STATE["below"] if below[0] else STATE["level"] if level[0]
                    else STATE["high"] if hi[0] else STATE["unknown"] if unk[0] else STATE["clear"])
    return out


def label(f: dict | None, cfg: dict | None = None) -> int | None:
    """1 = cloud deck below the spot, 0 = none (or the spot is in cloud), None = hidden by high cloud or unclear."""
    cfg = cfg or DEFAULTS
    if not f or (f.get("n") or 0) < int(cfg["min_pixels"]) or f.get("f_below") is None:
        return None
    below, level, high, unk = (float(f.get(k) or 0.0) for k in ("f_below", "f_level", "f_high", "f_unk"))
    if below >= cfg["sea_min"] and level < cfg["level_max"] and f.get("state") != STATE["level"]:
        return 1
    if level >= cfg["level_block"] or f.get("state") == STATE["level"]:
        return 0
    if below < cfg["none_max"] and high + unk < cfg["hidden_max"]:
        return 0
    return None


def read_scan(session, keys: dict, win: Window | None, bbox, block: int) -> tuple[Window, np.ndarray, np.ndarray, dict]:
    """Cloud-top height (m, NaN = none or unknown) and cloud mask (0..3, -1 = missing) over the window; the window is
    located from the height file when not given. Returns them with bytes and seconds spent."""
    import h5py

    t0 = time.monotonic()
    stats = {"bytes": 0, "requests": 0}
    fh = RangeFile(session, f"{BUCKET}/{keys['CHGT']}", block)
    with h5py.File(fh, "r") as h:
        if win is None:
            win = locate(h, bbox)
        top = _clean(h["CldTopHght"][win.r0:win.r1, win.c0:win.c1], -300.0, 20000.0)
    fm = RangeFile(session, f"{BUCKET}/{keys['CMSK']}", block)
    with h5py.File(fm, "r") as h:
        raw = np.asarray(h["CloudMask"][win.r0:win.r1, win.c0:win.c1], dtype=np.int16)
    mask = np.where((raw >= 0) & (raw <= 3), raw, -1).astype(np.int8)
    stats.update(bytes=fh.fetched + fm.fetched, requests=fh.requests + fm.requests, s=round(time.monotonic() - t0, 2))
    return win, top, mask, stats


def extract(session, hour_ts: int, sites, cfg: dict, win: Window | None = None,
            geoms: list[Geom] | None = None) -> tuple[dict, Window | None, list[Geom] | None, dict]:
    """Features of every spot for the scan of `hour_ts` (UTC, on the hour): ({site_id: features}, window, geometry,
    stats). Empty when the archive has no scan for that hour."""
    keys = scan_keys(session, hour_ts)
    if keys is None:
        return {}, win, geoms, {"missing": True}
    win, top, mask, stats = read_scan(session, keys, win, cfg["bbox"], int(cfg["block_kb"]) * 1024)
    if geoms is None:
        geoms = geometry(win, sites, float(cfg["r_in_km"]), float(cfg["r_out_km"]))
    out = {g.site_id: {**site_features(top, mask, g, cfg), "scan_ts": keys["scan_ts"]} for g in geoms}
    stats["scan_ts"] = keys["scan_ts"]
    return out, win, geoms, stats
