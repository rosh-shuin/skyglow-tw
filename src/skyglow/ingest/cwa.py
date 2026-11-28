"""Central Weather Administration (CWA, 中央氣象署) data, used only as background inputs.

WRF 3 km (dataset M-A0064) comes from the CWA data lake on AWS (s3://cwaopendata, public, no key). Each forecast
hour is one GRIB2 file, every 6 hours from 0 to 84 h, plus a JSON sidecar with the initial time. These facts come
from the dataset page (data.gov.tw 58977: 15 km and 3 km WRF, 0-84 h, GRIB2, every 6 h) and third-party code that
reads the bucket; the variables inside the files are not documented, so `extract` looks fields up by their WMO
GRIB2 codes and records what it found.

Station observations (O-A0003-001 every 10 min, O-A0001-001 hourly) and the township forecast (F-D0047-089, 3-hourly)
come from the open data API and need a free authorization key (CWA_API_KEY). Field names follow the dataset pages;
the parsers search for them instead of assuming one nesting.
"""
from __future__ import annotations

import math
import re
import time
from dataclasses import dataclass
from pathlib import Path

import requests

from .. import timeutil
from ..mathutil import haversine_km, interp_at
from .openmeteo import Series

DATASTORE = "https://opendata.cwa.gov.tw/api/v1/rest/datastore"

# (discipline, category, number) -> our name; level type decides the suffix.
CODES = {
    (0, 6, 1): "cloud_cover",
    (0, 6, 3): "cloud_cover_low",
    (0, 6, 4): "cloud_cover_mid",
    (0, 6, 5): "cloud_cover_high",
    (0, 1, 1): "relative_humidity",
    (0, 0, 0): "temperature",
    (0, 3, 5): "geopotential_height",
    (0, 2, 2): "u",
    (0, 2, 3): "v",
    (0, 1, 8): "precip_acc",
}
LOW, MID, HIGH = (1000, 975, 950, 925, 900, 850, 800), (700, 600, 500), (400, 300, 250)
GRID_VARS = ("cloud_cover_low", "cloud_cover_mid", "cloud_cover_high", "precipitation")


@dataclass
class WideSeries(Series):
    """A series on 6-hourly steps: interpolate across gaps up to `max_gap` seconds."""
    max_gap: float = 6 * 3600 + 600

    def at(self, var: str, t: float):
        arr = self.data.get(var)
        if arr is None:
            return None
        return interp_at(self.times, arr, t, self.max_gap)


def _find(obj, key: str):
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = _find(v, key)
            if r is not None:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _find(v, key)
            if r is not None:
                return r
    return None


def wrf_url(base: str, dataset: str, fh: int, ext: str) -> str:
    return f"{base.rstrip('/')}/Model/{dataset}-{fh:03d}.{ext}"


def run_info(get_json, base: str, dataset: str) -> dict:
    raw = get_json(wrf_url(base, dataset, 0, "json"), {})
    init = _find(raw, "InitialTime")
    if init is None:
        raise ValueError("sidecar has no InitialTime")
    return {"init_ts": parse_init(init), "resolution": _find(raw, "GridResolution"), "nx": _find(raw, "GridDimensionX"),
            "ny": _find(raw, "GridDimensionY")}


def parse_init(value) -> int:
    """'202611230000' or '2026112300' (UTC, as third-party readers of the sidecar assume) or an ISO time."""
    s = str(value).strip()
    if "-" in s or "T" in s:
        return timeutil.parse_iso(s if ("+" in s or s.endswith("Z")) else s + "+00:00")
    digits = re.sub(r"\D", "", s)
    if len(digits) < 10:
        raise ValueError(f"unrecognised InitialTime {value!r}")
    mm = digits[10:12] or "00"
    return timeutil.parse_iso(f"{digits[0:4]}-{digits[4:6]}-{digits[6:8]}T{digits[8:10]}:{mm}:00+00:00")


def hours_needed(init_ts: int, now: int, horizon_h: float, step_h: int = 6, max_h: int = 84) -> list[int]:
    lo, hi = now - step_h * 3600, now + int((horizon_h + step_h) * 3600)
    return [fh for fh in range(0, max_h + 1, step_h) if lo <= init_ts + fh * 3600 <= hi]


def download(url: str, dest: Path, session=None, timeout: float = 300.0, deadline: float | None = None) -> Path:
    """Stream one file to disk; `deadline` (time.monotonic) bounds the whole download, not just each read."""
    s = session or requests.Session()
    with s.get(url, stream=True, timeout=timeout) as r:
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code} for {url}")
        with dest.open("wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
                if deadline is not None and time.monotonic() > deadline:
                    raise TimeoutError(f"time limit reached while downloading {dest.name}")
    return dest


def nearest_indices(lats, lons, pts, max_km: float = 12.0, cell_deg: float = 0.15) -> list:
    """Index of the nearest grid point for each (lat, lon), or None when it is farther than `max_km` (outside the
    model domain). Works for any grid shape.

    eccodes' codes_grib_find_nearest rebuilds the coordinates of the whole grid on every call when the grid is not
    regular latitude/longitude (WRF output is usually Lambert conformal): measured 19 ms per point on 75,000 grid
    points, 98 ms on 300,000 and 222 ms on 800,000, so the 10,000 light-path points took most of an hour. Here the
    coordinates are read once, bucketed into cells, and each point only looks at its neighbouring cells."""
    import numpy as np

    la = np.asarray(lats, dtype=float).ravel()
    lo = np.asarray(lons, dtype=float).ravel()
    lo = np.where(lo > 180.0, lo - 360.0, lo)
    span = int(math.ceil(360.0 / cell_deg)) + 4
    width = 2 * span
    keys = (np.floor(la / cell_deg).astype(np.int64) + span) * width + (np.floor(lo / cell_deg).astype(np.int64) + span)
    order = np.argsort(keys, kind="stable")
    skeys = keys[order]
    ri = max(1, math.ceil(max_km / (cell_deg * 111.2)))
    out: list = []
    for qla, qlo in pts:
        qlo = qlo - 360.0 if qlo > 180.0 else qlo
        qi, qj = math.floor(qla / cell_deg), math.floor(qlo / cell_deg)
        rj = max(1, math.ceil(max_km / (cell_deg * 111.2 * max(math.cos(math.radians(qla)), 0.05))))
        parts = []
        for di in range(-ri, ri + 1):
            row = (qi + di + span) * width + span
            a = np.searchsorted(skeys, row + qj - rj, "left")
            b = np.searchsorted(skeys, row + qj + rj, "right")
            if b > a:
                parts.append(order[a:b])
        if not parts:
            out.append(None)
            continue
        idx = np.concatenate(parts)
        p1, p2 = math.radians(qla), np.radians(la[idx])
        h = np.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * np.cos(p2) * np.sin(np.radians(lo[idx] - qlo) / 2) ** 2
        d = 2 * 6371.0 * np.arcsin(np.sqrt(np.minimum(h, 1.0)))
        j = int(np.argmin(d))
        out.append(int(idx[j]) if d[j] <= max_km else None)
    return out


def grid_points(bbox: list[float], step: float) -> tuple[list[tuple[float, float]], dict]:
    lat0, lon0, lat1, lon1 = bbox
    nlat = int(round((lat1 - lat0) / step)) + 1
    nlon = int(round((lon1 - lon0) / step)) + 1
    pts = [(round(lat0 + i * step, 4), round(lon0 + j * step, 4)) for i in range(nlat) for j in range(nlon)]
    return pts, {"lat0": lat0, "lon0": lon0, "step": step, "nlat": nlat, "nlon": nlon}


def sundqvist(rh_frac: float | None, rc: float) -> float | None:
    """Diagnosed cloud fraction (%) from relative humidity: 1 - sqrt((1 - RH) / (1 - RHc)) above RHc."""
    if rh_frac is None:
        return None
    rh = min(1.0, max(0.0, rh_frac))
    if rh <= rc:
        return 0.0
    return 100.0 * (1.0 - math.sqrt((1.0 - rh) / (1.0 - rc)))


def _layer_cloud(get, levels, rc) -> float | None:
    vals = [sundqvist(None if get(p) is None else get(p) / 100.0, rc) for p in levels]
    vals = [v for v in vals if v is not None]
    return max(vals) if vals else None


def extract(paths: list[Path], sites: list[tuple[float, float]], bbox: list[float], step: float,
            levels: set[int] | None = None) -> dict:
    """Point values from CWA GRIB2 files: full profiles at the sites, cloud layers on a regular grid (for light
    paths). Fields are matched by WMO GRIB2 codes; when the files carry no cloud cover, cloud layers are diagnosed
    from pressure-level humidity (Sundqvist), and the payload says so."""
    import eccodes as ec

    gpts, gspec = grid_points(bbox, step)
    index_cache: dict = {}
    coords: dict = {}
    stats: dict = {"grid_type": None, "packing": None, "grid_points": None, "fields": 0, "index_s": 0.0}
    times: list[int] = []
    site_vals: list[dict] = []
    grid_vals: list[dict] = []
    inventory: list = []

    def indices(g, pts):
        grid = (ec.codes_get(g, "gridType"), ec.codes_get_long(g, "numberOfDataPoints"),
                round(ec.codes_get_double(g, "latitudeOfFirstGridPointInDegrees"), 4),
                round(ec.codes_get_double(g, "longitudeOfFirstGridPointInDegrees"), 4))
        key = grid + (len(pts), pts[0] if pts else None)
        if key not in index_cache:
            t0 = time.perf_counter()
            if grid not in coords:
                coords[grid] = (ec.codes_get_double_array(g, "latitudes"), ec.codes_get_double_array(g, "longitudes"))
            index_cache[key] = nearest_indices(*coords[grid], pts)
            stats["index_s"] = round(stats["index_s"] + time.perf_counter() - t0, 3)
        return index_cache[key]

    cloud_seen = False
    for path in paths:
        per_site: list[dict] = [dict() for _ in sites]
        per_grid: dict[str, list] = {}
        valid = None
        with open(path, "rb") as f:
            while True:
                g = ec.codes_grib_new_from_file(f)
                if g is None:
                    break
                try:
                    code = (ec.codes_get_long(g, "discipline"), ec.codes_get_long(g, "parameterCategory"),
                            ec.codes_get_long(g, "parameterNumber"))
                    tofs = ec.codes_get_long(g, "typeOfFirstFixedSurface")
                    level = ec.codes_get_long(g, "level")
                    if path is paths[0] and len(inventory) < 400:
                        inventory.append([*code, tofs, level, ec.codes_get(g, "shortName")])
                    name = CODES.get(code)
                    if name is None:
                        continue
                    vd, vt = ec.codes_get_long(g, "validityDate"), ec.codes_get_long(g, "validityTime")
                    valid = timeutil.parse_iso(f"{vd // 10000:04d}-{vd // 100 % 100:02d}-{vd % 100:02d}T"
                                               f"{vt // 100:02d}:{vt % 100:02d}:00+00:00")
                    if tofs == 100:
                        p = level if level < 2000 else level // 100
                        if levels and p not in levels and not (name == "relative_humidity" and not cloud_seen):
                            continue
                        var = f"{name}_{p}hPa"
                    elif tofs == 103 and name in ("relative_humidity", "temperature") and level == 2:
                        var = f"{name}_2m"
                    elif tofs == 103 and name in ("u", "v") and level == 10:
                        var = f"{name}_10m"
                    elif name.startswith("cloud_cover") or name == "precip_acc":
                        var = name
                    else:
                        continue
                    vals = ec.codes_get_values(g)
                    missing = ec.codes_get_double(g, "missingValue")
                    if stats["grid_type"] is None:
                        stats.update(grid_type=ec.codes_get(g, "gridType"), packing=ec.codes_get(g, "packingType"),
                                     grid_points=ec.codes_get_long(g, "numberOfDataPoints"))
                    stats["fields"] += 1
                    scale = -273.15 if name == "temperature" else 0.0

                    def pick(i):
                        if i is None:
                            return None
                        v = float(vals[i])
                        return None if v == missing or math.isnan(v) else round(v + scale, 2)

                    for k, i in enumerate(indices(g, sites)):
                        per_site[k][var] = pick(i)
                    if var in ("cloud_cover_low", "cloud_cover_mid", "cloud_cover_high", "precip_acc") or (
                            name == "relative_humidity" and tofs == 100 and not cloud_seen):
                        per_grid[var] = [pick(i) for i in indices(g, gpts)]
                finally:
                    ec.codes_release(g)
        if valid is None:
            continue
        cloud_seen = cloud_seen or per_grid.get("cloud_cover_low") is not None
        times.append(valid)
        site_vals.append(per_site)
        grid_vals.append(per_grid)

    order = sorted(range(len(times)), key=lambda i: times[i])
    times = [times[i] for i in order]
    site_vals = [site_vals[i] for i in order]
    grid_vals = [grid_vals[i] for i in order]
    have_cloud = any(gv.get("cloud_cover_low") for gv in grid_vals)
    site_out: dict[str, dict[str, list]] = {}
    for k, (la, lo) in enumerate(sites):
        names = sorted({v for sv in site_vals for v in sv[k]})
        series = {v: [sv[k].get(v) for sv in site_vals] for v in names}
        _derive(series, have_cloud, times)
        site_out[f"{la:.4f},{lo:.4f}"] = series
    grid_out: dict[str, list] = {v: [] for v in GRID_VARS}
    for t, gv in enumerate(grid_vals):
        cols = {}
        for v in ("cloud_cover_low", "cloud_cover_mid", "cloud_cover_high"):
            if have_cloud:
                cols[v] = gv.get(v) or [None] * len(gpts)
            else:
                levels = {"cloud_cover_low": LOW, "cloud_cover_mid": MID, "cloud_cover_high": HIGH}[v]
                rc = {"cloud_cover_low": 0.80, "cloud_cover_mid": 0.70, "cloud_cover_high": 0.60}[v]
                rh = {p: gv.get(f"relative_humidity_{p}hPa") for p in levels}
                cols[v] = [_layer_cloud(lambda p, i=i: rh[p][i] if rh.get(p) else None, levels, rc)
                           for i in range(len(gpts))]
            cols[v] = [None if x is None else round(x, 1) for x in cols[v]]
        cols["precipitation"] = _rate(grid_vals, t, times, len(gpts))
        for v in GRID_VARS:
            grid_out[v].append(cols[v])
    return {"times": times, "cloud_source": "model" if have_cloud else "derived from humidity (Sundqvist)",
            "sites": site_out, "grid": {**gspec, "vars": grid_out}, "inventory": inventory, "stats": stats}


def _rate(grid_vals: list[dict], t: int, times: list[int], n: int) -> list:
    """mm/h from accumulated precipitation between consecutive files."""
    cur = grid_vals[t].get("precip_acc")
    if cur is None or t == 0:
        return [None] * n
    prev = grid_vals[t - 1].get("precip_acc") or [None] * n
    hours = max(1.0, (times[t] - times[t - 1]) / 3600.0)
    return [None if a is None or b is None else round(max(0.0, a - b) / hours, 2) for a, b in zip(cur, prev)]


def _derive(series: dict, have_cloud: bool, times: list[int]) -> None:
    n = len(times)
    if not have_cloud:
        for v, levels, rc in (("cloud_cover_low", LOW, 0.80), ("cloud_cover_mid", MID, 0.70),
                              ("cloud_cover_high", HIGH, 0.60)):
            series[v] = [_layer_cloud(lambda p, t=t: (series.get(f"relative_humidity_{p}hPa") or [None] * n)[t],
                                      levels, rc) for t in range(n)]
    for p in sorted({int(k.split("_")[1][:-3]) for k in series if k.startswith("u_") and k.endswith("hPa")}):
        u, v = series.get(f"u_{p}hPa"), series.get(f"v_{p}hPa")
        if u and v:
            series[f"wind_speed_{p}hPa"] = [None if a is None or b is None else round(math.hypot(a, b), 2) for a, b in zip(u, v)]
    if series.get("u_10m") and series.get("v_10m"):
        series["wind_speed_10m"] = [None if a is None or b is None else round(math.hypot(a, b), 2)
                                    for a, b in zip(series["u_10m"], series["v_10m"])]
    acc = series.pop("precip_acc", None)
    if acc:
        series["precipitation"] = [None] + [
            None if a is None or b is None else round(max(0.0, (b - a) / max(1.0, (t1 - t0) / 3600.0)), 2)
            for a, b, t0, t1 in zip(acc, acc[1:], times, times[1:])]


def load_wrf(body: dict, site_keys: list[tuple[float, float]], path_keys: list[tuple[float, float]],
             max_gap_h: float = 6.0) -> tuple[dict, dict]:
    """Series objects in the same shape as Open-Meteo data: {site_key: Series}, {(lat, lon): Series}."""
    p = body["payloads"][0] if "payloads" in body else body
    times = [int(t) for t in p["times"]]
    gap = max_gap_h * 3600 + 600
    sites = {}
    for key in site_keys:
        d = p["sites"].get(f"{key[0]:.4f},{key[1]:.4f}")
        if d:
            sites[key] = WideSeries(times, d, gap)
    g = p["grid"]
    paths = {}
    for la, lo in path_keys:
        i = round((la - g["lat0"]) / g["step"])
        j = round((lo - g["lon0"]) / g["step"])
        if not (0 <= i < g["nlat"] and 0 <= j < g["nlon"]):
            continue
        k = i * g["nlon"] + j
        data = {v: [col[k] if col else None for col in g["vars"].get(v, [])] for v in GRID_VARS}
        if any(x is not None for x in data["cloud_cover_low"]):
            paths[(la, lo)] = WideSeries(times, data, gap)
    return sites, paths


# ---------------------------------------------------------------- open data API (needs CWA_API_KEY)

def api_url(dataset: str) -> str:
    return f"{DATASTORE}/{dataset}"


def _num(v) -> float | None:
    try:
        x = float(str(v).strip())
    except (TypeError, ValueError):
        return None
    return None if x <= -98 else x  # CWA uses -99 / -999 for missing


def visibility_km(text) -> float | None:
    """'大於30' -> 30, '10-15' -> 10, '<1' -> 0.5, '2.5' -> 2.5."""
    if text is None:
        return None
    s = str(text).replace("公里", "").replace("km", "").strip()
    if not s or s.startswith("-9"):
        return None
    if s.startswith("<") or s.startswith("小於"):
        n = _num(re.sub(r"^(<|小於)", "", s))
        return None if n is None else n / 2.0
    m = re.match(r"^(大於|>)?\s*([0-9.]+)", s)
    return float(m.group(2)) if m else None


def parse_stations(payload: dict, source: str) -> list[dict]:
    out = []

    def walk(o):
        if isinstance(o, dict):
            sid = o.get("StationId") or o.get("StationID") or o.get("stationId")
            if sid and isinstance(o.get("WeatherElement"), dict):
                out.append(_station(o, str(sid), source))
                return
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)

    walk(payload)
    return [s for s in out if s["lat"] is not None]


def _station(o: dict, sid: str, source: str) -> dict:
    geo = o.get("GeoInfo") or {}
    coords = geo.get("Coordinates") or []
    if isinstance(coords, dict):
        coords = [coords]
    pick = next((c for c in coords if "WGS84" in str(c.get("CoordinateName", ""))), coords[0] if coords else {})
    we = o.get("WeatherElement") or {}
    obs_t = _find(o.get("ObsTime") or {}, "DateTime")
    sun = we.get("SunshineDuration")
    return {
        "station_id": sid, "name": o.get("StationName"), "source": source,
        "lat": _num(pick.get("StationLatitude")), "lon": _num(pick.get("StationLongitude")),
        "elev_m": _num(geo.get("StationAltitude")), "county": geo.get("CountyName"), "town": geo.get("TownName"),
        "ts": timeutil.parse_iso(obs_t) if obs_t else None,
        "data": {"rh": _num(we.get("RelativeHumidity")), "t": _num(we.get("AirTemperature")),
                 "weather": we.get("Weather") if we.get("Weather") not in (None, "-99") else None,
                 "vis_km": visibility_km(we.get("VisibilityDescription")),
                 "sunshine_h": _num(sun) if not isinstance(sun, dict) else None},
    }


def nearby_stations(stations: list[dict], site, radius_km: float = 20.0, down_margin: float = 500.0) -> dict:
    """For a site: the nearest station, the nearest one at about site height or higher ('up'), and the nearest
    one well below it ('down', mountain sites only). Sea of clouds shows up as humid below and dry above."""
    near = []
    for s in stations:
        d = haversine_km(site.lat, site.lon, s["lat"], s["lon"])
        if d <= radius_km:
            near.append((d, s))
    near.sort(key=lambda x: x[0])
    out = {}
    if near:
        out["near"] = {**near[0][1], "distance_km": round(near[0][0], 2)}
    up = [(d, s) for d, s in near if s["elev_m"] is not None and s["elev_m"] >= site.elev_m - 300]
    if up:
        out["up"] = {**up[0][1], "distance_km": round(up[0][0], 2)}
    if site.elev_m >= 600:
        down = [(d, s) for d, s in near if s["elev_m"] is not None and s["elev_m"] <= site.elev_m - down_margin]
        if down:
            out["down"] = {**down[0][1], "distance_km": round(down[0][0], 2)}
    return out


def staffed_pair(stations: list[dict], site, radius_km: float = 15.0, down_margin: float = 400.0,
                 min_gap_m: float = 200.0) -> dict:
    """The pair of staffed stations (IDs 46xxxx) that brackets a mountain site, for the 30-day hourly history CWA
    publishes only for them (C-B0024-001). Roles 'up_m' and 'down_m'; empty when no such pair is close enough."""
    staffed = [s for s in stations if str(s.get("station_id", "")).startswith("46")]
    sel = nearby_stations(staffed, site, radius_km, down_margin)
    up, down = sel.get("up"), sel.get("down")
    if not up or not down or (up["elev_m"] or 0) - (down["elev_m"] or 0) < min_gap_m:
        return {}
    return {"up_m": up, "down_m": down}


HISTORY_DATASET = "C-B0024-001"
FILEAPI = "https://opendata.cwa.gov.tw/fileapi/v1/opendataapi"
_TIME_KEYS = ("datetime", "datatime", "obstime", "time")
_RH_KEYS = ("relativehumidity", "humidity", "humd", "rh")
_T_KEYS = ("airtemperature", "temperature", "temp")
_P_KEYS = ("precipitation", "precp", "rain")


def _pick(d: dict, keys) -> object:
    low = {str(k).lower(): v for k, v in d.items()}
    for k in keys:
        if k in low:
            return low[k]
    return None


def _flat(d: dict) -> dict:
    """A record's values, with one level of nested element blocks (e.g. WeatherElements) lifted up."""
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            for k2, v2 in v.items():
                if not isinstance(v2, (dict, list)):
                    out.setdefault(k2, v2)
                elif isinstance(v2, dict) and len(v2) == 1:
                    out.setdefault(k2, next(iter(v2.values())))
        elif not isinstance(v, list):
            out[k] = v
    return out


def _val(v) -> float | None:
    if isinstance(v, dict):
        v = next(iter(v.values()), None)
    n = _num(v)
    if n is None or n <= -90:
        return None
    return n


def parse_obs_history(payload, want: set[str] | None = None) -> list[dict]:
    """Hourly rows from CWA's 30-day staffed-station history (C-B0024-001), read without assuming its exact nesting:
    any object with a station ID sets the station for the records below it, and any object with an observation time
    and a humidity value is a record. Values such as 'X' (instrument fault) or -99 become missing; a humidity given
    as a fraction becomes a percentage. Returns [{"station_id", "name", "ts", "data": {"rh", "t", "precip"}}]."""
    out: list[dict] = []

    def walk(o, station: dict | None):
        if isinstance(o, list):
            for v in o:
                walk(v, station)
            return
        if not isinstance(o, dict):
            return
        flat = _flat(o)
        sid = _pick(flat, ("stationid", "station_id"))
        if sid is not None:
            station = {"id": str(sid).strip(), "name": _pick(flat, ("stationname",))}
        t = _pick(flat, _TIME_KEYS)
        rh = _val(_pick(flat, _RH_KEYS))
        if station is not None and isinstance(t, str) and t and (want is None or station["id"] in want):
            if rh is not None and 0 < rh <= 1.0:
                rh *= 100.0
            try:
                ts = timeutil.parse_iso(t if ("+" in t[10:] or t.endswith("Z")) else f"{t[:19].replace(' ', 'T')}+08:00")
            except ValueError:
                ts = None
            if ts is not None and rh is not None:
                out.append({"station_id": station["id"], "name": station["name"], "ts": ts,
                            "data": {"rh": rh, "t": _val(_pick(flat, _T_KEYS)), "precip": _val(_pick(flat, _P_KEYS)),
                                     "weather": None, "vis_km": None}})
        for v in o.values():
            if isinstance(v, (dict, list)):
                walk(v, station)

    walk(payload, None)
    seen, uniq = set(), []
    for r in out:
        k = (r["station_id"], r["ts"])
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    return uniq


def fetch_obs_history(get_json, key: str, dataset: str = HISTORY_DATASET):
    """The history file through the data-store API, or the file API when the store does not serve it."""
    errors = []
    for url, params in ((api_url(dataset), {"Authorization": key, "format": "JSON"}),
                        (f"{FILEAPI}/{dataset}", {"Authorization": key, "downloadType": "WEB", "format": "JSON"})):
        try:
            return get_json(url, params), url
        except Exception as exc:
            errors.append(f"{url.split('/')[-2]}: {type(exc).__name__}: {str(exc)[:120]}")
    raise RuntimeError("; ".join(errors))


ELEMENTS = {
    "pop": ("3小時降雨機率", "PoP3h", "ProbabilityOfPrecipitation"),
    "wx": ("天氣現象", "Wx", "Weather"),
    "rh": ("相對濕度", "RH", "RelativeHumidity"),
    "t": ("溫度", "T", "Temperature"),
    "td": ("露點溫度", "Td", "DewPoint"),
}


def parse_township(payload: dict) -> dict:
    """{(county, town): {"lat", "lon", "series": {name: [(start_ts, end_ts, value)]}}} from F-D0047-0xx."""
    out: dict = {}

    def county_of(o):
        return o.get("LocationsName") or o.get("locationsName")

    def walk(o, county=None):
        if isinstance(o, dict):
            county = county_of(o) or county
            name = o.get("LocationName") or o.get("locationName")
            elems = o["WeatherElement"] if "WeatherElement" in o else o.get("weatherElement")
            if name and isinstance(elems, list):
                out[(county, name)] = {"lat": _num(o.get("Latitude") or o.get("lat")),
                                       "lon": _num(o.get("Longitude") or o.get("lon")),
                                       "series": _elements(elems)}
                return
            for v in o.values():
                walk(v, county)
        elif isinstance(o, list):
            for v in o:
                walk(v, county)

    walk(payload)
    return out


def _elements(elems: list) -> dict:
    series: dict[str, list] = {}
    for e in elems:
        ename = e.get("ElementName") or e.get("elementName")
        key = next((k for k, names in ELEMENTS.items() if ename in names), None)
        if key is None:
            continue
        rows = []
        for t in e.get("Time") or e.get("time") or []:
            st = t.get("StartTime") or t.get("startTime") or t.get("DataTime") or t.get("dataTime")
            en = t.get("EndTime") or t.get("endTime")
            vals = t.get("ElementValue") or t.get("elementValue") or []
            if isinstance(vals, dict):
                vals = [vals]
            val = None
            for v in vals:
                for k2, x in v.items():
                    if key == "wx" and k2 in ("Weather", "value", "Wx"):
                        val = x
                    elif key != "wx" and not k2.endswith("Code") and _num(x) is not None:
                        val = _num(x)
                    if val is not None:
                        break
                if val is not None:
                    break
            if st and val is not None:
                s_ts = timeutil.parse_iso(st)
                e_ts = timeutil.parse_iso(en) if en else s_ts + 3600
                rows.append((s_ts, e_ts, val))
        series[key] = rows
    return series


def norm_name(name: str | None) -> str:
    """CWA spells 臺/台 both ways (the county-level dataset said 台灣); compare names in one spelling."""
    return (name or "").strip().replace("台", "臺")


def township_for(town_data: dict, site, mapping: dict | None) -> tuple | None:
    """The township a site belongs to: the configured (county, town) if given, else the nearest township office."""
    if mapping:
        want_town, want_county = norm_name(mapping.get("town")), norm_name(mapping.get("county"))
        for key in town_data:
            if norm_name(key[1]) == want_town and (not want_county or norm_name(key[0]) == want_county):
                return key
        return None
    best = None
    for key, d in town_data.items():
        if d["lat"] is None or d["lon"] is None:
            continue
        dist = haversine_km(site.lat, site.lon, d["lat"], d["lon"])
        if best is None or dist < best[0]:
            best = (dist, key)
    return best[1] if best and best[0] <= 25 else None
