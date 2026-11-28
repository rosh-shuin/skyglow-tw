"""Site attributes computed from public data, never typed in by hand.

- Elevation and terrain horizon: AWS Terrain Tiles, terrarium encoding (elevation = R*256 + G + B/256 - 32768 m;
  sources include SRTM and, at sea, ETOPO1 bathymetry). https://registry.opendata.aws/terrain-tiles/
  Site elevation is read bilinearly from a zoom-12 tile (about 35 m per pixel at Taiwan's latitude); the horizon is the
  highest apparent elevation angle along 72 rays out to 80 km on zoom-10 tiles (about 140 m per pixel), with Earth
  curvature and standard refraction (k = 0.13).
- City light below a site (for 琉璃光): NASA GIBS, layer VIIRS_Black_Marble (2016 annual composite), read through WMS
  as an 8-bit image. The index is the light of pixels at least 200 m below the site within 30 km, divided by the same
  sum for the 25 km around Taipei Main Station (all pixels), capped at 1. https://nasa-gibs.github.io/gibs-api-docs/

The result is saved as $SKYGLOW_HOME/site_attrs.json together with the spots file's hash; it is recomputed only when
config/spots.csv changes or the file is missing.
"""
from __future__ import annotations

import io
import json
import math
import time

import numpy as np

from . import settings as settings_mod, timeutil

TILE_URL = "https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{z}/{x}/{y}.png"
GIBS_WMS = "https://gibs.earthdata.nasa.gov/wms/epsg4326/best/wms.cgi"
GIBS_LAYER = "VIIRS_Black_Marble"
GIBS_TIME = "2016-01-01"
LIGHT_BBOX = (21.8, 119.9, 25.4, 122.1)  # lat0, lon0, lat1, lon1
LIGHT_PX_DEG = 0.004
TAIPEI_MAIN = (25.0478, 121.5170)
EARTH_R = 6371000.0
REFRACTION_K = 0.13
EYE_M = 1.7
HORIZON_MAX_KM = 80.0
VERSION = 1


def tile_xy(lat: float, lon: float, z: int) -> tuple[float, float]:
    n = 2 ** z
    x = (lon + 180.0) / 360.0 * n
    y = (1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n
    return x, y


def decode_terrarium(blob: bytes) -> np.ndarray:
    from PIL import Image
    a = np.asarray(Image.open(io.BytesIO(blob)).convert("RGB"), dtype=np.float32)
    return a[..., 0] * 256.0 + a[..., 1] + a[..., 2] / 256.0 - 32768.0


class Tiles:
    """Terrarium tiles fetched on demand and kept in memory."""

    def __init__(self, get_bytes, z: int):
        self.get_bytes, self.z = get_bytes, z
        self.cache: dict[tuple[int, int], np.ndarray] = {}
        self.fetched = 0

    def tile(self, x: int, y: int) -> np.ndarray:
        k = (x, y)
        if k not in self.cache:
            self.cache[k] = decode_terrarium(self.get_bytes(TILE_URL.format(z=self.z, x=x, y=y)))
            self.fetched += 1
        return self.cache[k]

    def elev(self, lats: np.ndarray, lons: np.ndarray, bilinear: bool = False) -> np.ndarray:
        lats, lons = np.atleast_1d(lats).astype(float), np.atleast_1d(lons).astype(float)
        n = 2 ** self.z
        fx = (lons + 180.0) / 360.0 * n
        fy = (1.0 - np.arcsinh(np.tan(np.radians(lats))) / math.pi) / 2.0 * n
        px, py = fx * 256.0, fy * 256.0
        out = np.empty(lats.shape, dtype=float)
        if not bilinear:
            ix, iy = np.floor(px).astype(int), np.floor(py).astype(int)
            tx, ty = ix // 256, iy // 256
            for key in set(zip(tx.ravel().tolist(), ty.ravel().tolist())):
                m = (tx == key[0]) & (ty == key[1])
                t = self.tile(*key)
                out[m] = t[iy[m] - key[1] * 256, ix[m] - key[0] * 256]
            return out
        for i in range(lats.size):
            x, y = px.flat[i] - 0.5, py.flat[i] - 0.5
            x0, y0 = int(math.floor(x)), int(math.floor(y))
            vals = []
            for dy in (0, 1):
                for dx in (0, 1):
                    gx, gy = x0 + dx, y0 + dy
                    vals.append(self.tile(gx // 256, gy // 256)[gy % 256, gx % 256])
            fx_, fy_ = x - x0, y - y0
            out.flat[i] = (vals[0] * (1 - fx_) * (1 - fy_) + vals[1] * fx_ * (1 - fy_)
                           + vals[2] * (1 - fx_) * fy_ + vals[3] * fx_ * fy_)
        return out


def destinations(lat: float, lon: float, az_deg: np.ndarray, d_m: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Great-circle destinations for every (azimuth, distance) pair: arrays shaped (len(az), len(d))."""
    phi1, lam1 = math.radians(lat), math.radians(lon)
    th = np.radians(az_deg)[:, None]
    delta = (d_m / EARTH_R)[None, :]
    phi2 = np.arcsin(np.sin(phi1) * np.cos(delta) + np.cos(phi1) * np.sin(delta) * np.cos(th))
    lam2 = lam1 + np.arctan2(np.sin(th) * np.sin(delta) * np.cos(phi1), np.cos(delta) - np.sin(phi1) * np.sin(phi2))
    return np.degrees(phi2), np.degrees(lam2)


def horizon_profile(tiles: Tiles, lat: float, lon: float, h0: float, step_deg: float = 5.0,
                    max_km: float = HORIZON_MAX_KM) -> list[float]:
    az = np.arange(0.0, 360.0, step_deg)
    d = 250.0 * 1.15 ** np.arange(0, 60)
    d = d[d <= max_km * 1000.0]
    la, lo = destinations(lat, lon, az, d)
    h = tiles.elev(la.ravel(), lo.ravel()).reshape(la.shape)
    drop = d ** 2 * (1.0 - REFRACTION_K) / (2.0 * EARTH_R)
    ang = np.degrees(np.arctan2(h - (h0 + EYE_M) - drop[None, :], d[None, :]))
    return [round(float(v), 2) for v in ang.max(axis=1)]


def coast_distance_km(tiles: Tiles, lat: float, lon: float, max_km: float = 5.0) -> float | None:
    az = np.arange(0.0, 360.0, 10.0)
    d = np.arange(250.0, max_km * 1000.0 + 1, 250.0)
    la, lo = destinations(lat, lon, az, d)
    h = tiles.elev(la.ravel(), lo.ravel()).reshape(la.shape)
    sea = h < 0.0
    if not sea.any():
        return None
    return round(float(d[np.where(sea.any(axis=0))[0][0]]) / 1000.0, 2)


def light_image(get_bytes) -> np.ndarray:
    """VIIRS Black Marble over Taiwan as an 8-bit luminance array (rows north to south), sea background removed."""
    from PIL import Image
    lat0, lon0, lat1, lon1 = LIGHT_BBOX
    w = int(round((lon1 - lon0) / LIGHT_PX_DEG))
    h = int(round((lat1 - lat0) / LIGHT_PX_DEG))
    params = {"SERVICE": "WMS", "REQUEST": "GetMap", "VERSION": "1.3.0", "LAYERS": GIBS_LAYER, "STYLES": "",
              "CRS": "EPSG:4326", "BBOX": f"{lat0},{lon0},{lat1},{lon1}", "WIDTH": str(w), "HEIGHT": str(h),
              "FORMAT": "image/png", "TIME": GIBS_TIME}
    url = GIBS_WMS + "?" + "&".join(f"{k}={v}" for k, v in params.items())
    blob = get_bytes(url)
    a = np.asarray(Image.open(io.BytesIO(blob)).convert("RGB"), dtype=np.float32).mean(axis=2)
    if a.shape != (h, w):
        raise ValueError(f"GIBS image is {a.shape}, expected {(h, w)}")
    background = float(np.percentile(a, 20))
    return np.clip(a - background, 0.0, None)


def _disk(lum: np.ndarray, lat: float, lon: float, r_km: float):
    lat0, lon0, lat1, lon1 = LIGHT_BBOX
    rows = (lat1 - (np.arange(lum.shape[0]) + 0.5) * LIGHT_PX_DEG)
    cols = (lon0 + (np.arange(lum.shape[1]) + 0.5) * LIGHT_PX_DEG)
    dy = (rows - lat)[:, None] * 111.2
    dx = (cols - lon)[None, :] * 111.2 * math.cos(math.radians(lat))
    mask = dx ** 2 + dy ** 2 <= r_km ** 2
    return mask, rows, cols


def light_reference(lum: np.ndarray, r_km: float = 25.0) -> float:
    mask, _, _ = _disk(lum, *TAIPEI_MAIN, r_km)
    return float(lum[mask].sum() / max(1, mask.sum()))


def light_index(lum: np.ndarray, tiles: Tiles, lat: float, lon: float, elev: float, ref: float,
                r_km: float = 30.0, below_m: float = 200.0) -> float:
    mask, rows, cols = _disk(lum, lat, lon, r_km)
    iy, ix = np.nonzero(mask)
    if iy.size == 0 or ref <= 0:
        return 0.0
    lit = lum[iy, ix] > 0
    total = 0.0
    if lit.any():
        h = tiles.elev(rows[iy[lit]], cols[ix[lit]])
        total = float(lum[iy[lit], ix[lit]][h < elev - below_m].sum())
    return round(min(1.0, total / iy.size / ref), 3)


def site_type(elev: float, coast_km: float | None) -> str:
    if elev >= 500.0:
        return "mountain"
    return "coast" if coast_km is not None else "inland"


def compute(settings, get_bytes, now: int | None = None, log=print) -> dict:
    """Attributes of every spot. A spot whose tiles cannot be read is left out (and not forecast) rather than given
    guessed values; the others are kept."""
    now = now or timeutil.now_ts()
    t0 = time.monotonic()
    fine, coarse = Tiles(get_bytes, 12), Tiles(get_bytes, 10)
    out: dict = {}
    errors: dict = {}
    for s in settings.sites:
        try:
            elev = float(fine.elev(np.array([s.lat]), np.array([s.lon]), bilinear=True)[0])
            a = {"elev_m": round(elev, 1),
                 "horizon": horizon_profile(coarse, s.lat, s.lon, elev, settings_mod.HORIZON_STEP_DEG),
                 "coast_km": coast_distance_km(coarse, s.lat, s.lon)}
            a["type"] = site_type(elev, a["coast_km"])
            out[s.id] = a
        except Exception as exc:
            errors[s.id] = f"{type(exc).__name__}: {exc}"[:200]
    if errors:
        log(f"terrain: {len(errors)} spot(s) without elevation data, not forecast: {', '.join(sorted(errors))}")
    light_meta: dict = {"layer": GIBS_LAYER, "time": GIBS_TIME, "radius_km": 30, "below_m": 200}
    try:
        lum = light_image(get_bytes)
        ref = light_reference(lum)
        light_meta["reference"] = round(ref, 3)
        for sid, a in out.items():
            s = next(x for x in settings.sites if x.id == sid)
            try:
                a["light_index"] = light_index(lum, coarse, s.lat, s.lon, a["elev_m"], ref)
                a["light_ref"] = f"NASA GIBS {GIBS_LAYER} {GIBS_TIME}"
            except Exception as exc:
                errors[f"{sid}:light"] = f"{type(exc).__name__}: {exc}"[:200]
    except Exception as exc:  # no light index rather than a made-up one: 琉璃光 is then not scored
        light_meta["error"] = f"{type(exc).__name__}: {exc}"[:300]
        log(f"terrain: city light unavailable: {light_meta['error']}")
    body = {"version": VERSION, "spots_hash": settings.spots_hash, "computed_at": now,
            "computed_at_local": timeutil.iso_local(now), "seconds": round(time.monotonic() - t0, 1),
            "sources": {"dem": "AWS Terrain Tiles (terrarium), zoom 12 for elevation, zoom 10 for horizon",
                        "dem_url": TILE_URL, "tiles_fetched": fine.fetched + coarse.fetched,
                        "light": light_meta, "light_url": GIBS_WMS},
            "errors": errors, "sites": out}
    (settings.home / settings_mod.ATTRS_FILE).write_text(json.dumps(body, ensure_ascii=False, separators=(",", ":")),
                                                          encoding="utf-8")
    return body


def getter(transport, attempts: int = 3):
    """bytes from transport.get_bytes, retried: S3 and GIBS occasionally answer 5xx."""
    sleep = getattr(transport, "sleep", time.sleep)

    def get(url: str) -> bytes:
        last: Exception | None = None
        for i in range(attempts):
            try:
                return transport.get_bytes(url)[0]
            except Exception as exc:
                last = exc
                sleep(2.0 * (i + 1))
        raise RuntimeError(f"{url.split('?')[0]}: {last}")
    return get


RETRY_INCOMPLETE_S = 6 * 3600


def needs_update(settings, now: int | None = None) -> bool:
    """Missing, made for another spots file or another version: recompute. Some spots or the light index missing:
    try again, but at most every 6 hours."""
    meta = settings.attrs_meta or {}
    if not meta or meta.get("stale") or meta.get("version") != VERSION:
        return True
    incomplete = any(not s.active for s in settings.sites) or bool((meta.get("sources") or {}).get("light", {}).get("error"))
    now = now or timeutil.now_ts()
    return incomplete and now - int(meta.get("computed_at") or 0) >= RETRY_INCOMPLETE_S


def ensure(settings, transport, log=print):
    """Compute the attributes when they are missing or stale; returns (settings, status). Reloads settings after."""
    if not needs_update(settings):
        return settings, {"computed": False, **{k: settings.attrs_meta.get(k)
                                                for k in ("computed_at_local", "sources", "errors")},
                          "sites": sum(1 for s in settings.sites if s.active)}
    body = compute(settings, getter(transport), log=log)
    fresh = settings_mod.load(settings.root, settings.home)
    return fresh, {"computed": True, "computed_at_local": body["computed_at_local"], "seconds": body["seconds"],
                   "sources": body["sources"], "errors": body["errors"], "sites": len(body["sites"])}
