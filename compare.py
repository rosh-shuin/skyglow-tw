#!/usr/bin/env python3
"""Taiwan radiosondes (IGRA2) and FORMOSAT-7/COSMIC-2 radio-occultation profiles (UCAR CDAAC near-real-time wetPf2)
compared with archived runs of ECMWF IFS 0.25°, GFS and ICON (Open-Meteo Single Runs API).

Runs on GitHub Actions (the machine that wrote it cannot reach these hosts). Writes to --out: matched CSVs,
summary.json, report.md and run_log.txt. No credentials: IGRA2 (NOAA NCEI), COSMIC-2 (UCAR COSMIC Program) and
Open-Meteo (CC BY 4.0) are open data.

Similarity ("相符率") = share of level comparisons where the forecast temperature is within ±1 °C AND the dew point
within ±2 °C of the observation; for radio occultation also the share of levels whose refractivity is within ±2 %.
Every model is scored on exactly the same soundings/levels (the intersection), so the numbers are comparable."""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import tarfile
import time
import zipfile
import io
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

import numpy as np
import requests

UTC = timezone.utc
H = 3600

MODELS = ["ecmwf_ifs025", "ncep_gfs_seamless", "dwd_icon_seamless"]
LABEL = {"ecmwf_ifs025": "ECMWF IFS 0.25°", "ncep_gfs_seamless": "GFS", "dwd_icon_seamless": "ICON"}
ALL_LEVELS = [1000, 975, 950, 925, 900, 850, 800, 700, 600, 500, 400, 300]
NATIVE = {   # Open-Meteo returns null for IFS 0.25° at 975/950/900/800 hPa (skyglow-tw config/models.yaml, 2026-11-28)
    "ecmwf_ifs025": [1000, 925, 850, 700, 600, 500, 400, 300],
    "ncep_gfs_seamless": ALL_LEVELS,
    "dwd_icon_seamless": ALL_LEVELS,
}
COMMON = [1000, 925, 850, 700, 600, 500, 400, 300]
SONDE_LEVELS = [p for p in COMMON if p >= 500]          # radiosonde scores: 1000-500 hPa
LOW, MID = [1000, 925, 850], [700, 600, 500]
FEATURE_COMMON = [1000, 925, 850, 700]                   # cloud-sea features from 1000 to 700 hPa
RH_SAT = 95.0                                            # skyglow-tw config/scoring.yaml sea.saturated_rh
SAT_BASE_MAX_M = 2500.0
TOL_T, TOL_TD, TOL_N = 1.0, 2.0, 2.0
LEADS = (12, 24)
TW_CENTER = (23.7, 121.0)
RO_BOX = (21.0, 26.5, 118.5, 123.5)                      # lat min, lat max, lon min, lon max
HEIGHT_BINS = [(0.0, 2.0), (2.0, 5.0), (5.0, 10.0)]

SESSION = requests.Session()
SESSION.headers["User-Agent"] = "skyglow-tw sounding comparison (+https://github.com/rosh-shuin/skyglow-tw)"
LOGF = None
ERRORS: list[str] = []


def log(msg: str) -> None:
    line = f"{datetime.now(UTC):%H:%M:%S} {msg}"
    print(line, flush=True)
    if LOGF:
        LOGF.write(line + "\n")
        LOGF.flush()


def error(msg: str) -> None:
    ERRORS.append(msg)
    log("ERROR " + msg)


def http_get(url: str, *, params=None, stream=False, timeout=(20, 180), tries=4) -> requests.Response:
    last = None
    for k in range(tries):
        try:
            r = SESSION.get(url, params=params, stream=stream, timeout=timeout)
        except requests.RequestException as exc:
            last = repr(exc)
        else:
            if r.status_code not in (429, 500, 502, 503, 504):
                return r
            last = f"HTTP {r.status_code}"
            r.close()
        time.sleep(min(60, 5 * 2 ** k))
    raise RuntimeError(f"GET {url}: {last}")


# ------------------------------------------------------------------------------------------------ moisture helpers

def es(t: float) -> float:
    """Saturation vapour pressure over water, hPa (Bolton 1980)."""
    return 6.112 * math.exp(17.67 * t / (t + 243.5))


def td_from_rh(t: float, rh: float) -> float:
    g = math.log(min(max(rh, 1.0), 100.0) / 100.0) + 17.67 * t / (t + 243.5)
    return 243.5 * g / (17.67 - g)


def rh_from_td(t: float, td: float) -> float:
    return 100.0 * es(td) / es(t)


def td_from_e(e: float) -> float | None:
    if not e or e <= 0:
        return None
    x = math.log(e / 6.112)
    return 243.5 * x / (17.67 - x)


def refractivity(p: float, t: float, rh: float) -> float:
    """Smith-Weintraub refractivity (N-units), the form CDAAC uses: 77.6 P/T + 3.73e5 e/T^2."""
    tk = t + 273.15
    return 77.6 * p / tk + 3.73e5 * (rh / 100.0 * es(t)) / tk ** 2


def saturated_layers(rows: list[dict], rh_sat: float) -> list[tuple[float, float]]:
    """Copied from skyglow-tw src/skyglow/features/profile.py: (base, top) of each layer with RH >= rh_sat."""
    layers: list[tuple[float, float]] = []
    inside = False
    base = 0.0
    for i, r in enumerate(rows):
        sat = r["rh"] >= rh_sat
        if sat and not inside:
            if i == 0:
                base = r["z"]
            else:
                a = rows[i - 1]
                base = a["z"] + (rh_sat - a["rh"]) / (r["rh"] - a["rh"]) * (r["z"] - a["z"])
            inside = True
        elif not sat and inside:
            a = rows[i - 1]
            top = a["z"] + (a["rh"] - rh_sat) / (a["rh"] - r["rh"]) * (r["z"] - a["z"])
            layers.append((base, top))
            inside = False
    if inside and rows:
        layers.append((base, rows[-1]["z"]))
    return layers


# ------------------------------------------------------------------------------------------------ IGRA2 radiosondes

IGRA_DIRS = [
    "https://www.ncei.noaa.gov/data/integrated-global-radiosonde-archive/access/data-y2d/",
    "https://www.ncei.noaa.gov/pub/data/igra/data/data-y2d/",
]
IGRA_LISTS = [
    "https://www.ncei.noaa.gov/pub/data/igra/igra2-station-list.txt",
    "https://www.ncei.noaa.gov/data/integrated-global-radiosonde-archive/doc/igra2-station-list.txt",
]


def igra_station_list() -> dict:
    for url in IGRA_LISTS:
        try:
            r = http_get(url)
        except RuntimeError as exc:
            log(str(exc))
            continue
        if r.status_code != 200:
            log(f"IGRA2 station list {url}: HTTP {r.status_code}")
            continue
        out = {}
        for line in r.text.splitlines():
            parts = line.split()
            if len(parts) < 7 or not parts[0].startswith("TW"):
                continue
            try:
                out[parts[0]] = {"id": parts[0], "lat": float(parts[1]), "lon": float(parts[2]),
                                 "elev": float(parts[3]), "name": " ".join(parts[4:-3]),
                                 "first": int(parts[-3]), "last": int(parts[-2])}
            except ValueError:
                continue
        log(f"IGRA2 station list: {len(out)} Taiwan entries: "
            + "; ".join(f"{k} {v['name']} {v['first']}-{v['last']}" for k, v in sorted(out.items())))
        if out:
            return out
    return {}


def igra_listing() -> tuple[str | None, list[str]]:
    for base in IGRA_DIRS:
        try:
            r = http_get(base)
        except RuntimeError as exc:
            log(str(exc))
            continue
        if r.status_code != 200:
            log(f"IGRA2 listing {base}: HTTP {r.status_code}")
            continue
        names = sorted(set(re.findall(r'href="(TW[A-Z0-9]{9}[^"/]*\.zip)"', r.text)))
        log(f"IGRA2 listing {base}: {len(names)} Taiwan files {names}")
        if names:
            return base, names
    return None, []


def _num(s: str) -> int | None:
    s = s.strip()
    if not s:
        return None
    try:
        v = int(s)
    except ValueError:
        return None
    return None if v <= -8888 else v          # -9999 missing, -8888 removed by quality assurance


def parse_igra(text: str, t0: datetime, t1: datetime) -> tuple[list[dict], dict]:
    """IGRA v2 sounding format (igra2-data-format.txt): header '#' records, then fixed-width level records."""
    snds: list[dict] = []
    cur = None
    n_lines = n_plausible = 0
    for line in text.splitlines():
        if not line.strip():
            continue
        if line.startswith("#"):
            cur = None
            try:
                y, mo, d, hh = int(line[13:17]), int(line[18:20]), int(line[21:23]), int(line[24:26])
                ts = datetime(y, mo, d, hh, tzinfo=UTC)
            except ValueError:
                continue
            if hh not in (0, 12) or not t0 <= ts <= t1:
                continue
            lat, lon = _num(line[55:62]), _num(line[63:71])
            cur = {"id": line[1:12].strip(), "time": ts, "reltime": line[27:31].strip(),
                   "lat": None if lat is None else lat / 1e4, "lon": None if lon is None else lon / 1e4,
                   "levels": []}
            snds.append(cur)
            continue
        if cur is None:
            continue
        line = line.ljust(51)
        p = _num(line[9:15])
        if p is None or p <= 0:
            continue                                         # height-only (wind) levels have no pressure
        n_lines += 1
        z, t, rh, dpd = _num(line[16:21]), _num(line[22:27]), _num(line[28:33]), _num(line[34:39])
        lev = {"p": p / 100.0, "z": None if z is None else float(z), "t": None if t is None else t / 10.0,
               "rh": None if rh is None else rh / 10.0, "dpd": None if dpd is None else dpd / 10.0,
               "sfc": line[1] == "1"}
        if 1.0 <= lev["p"] <= 1100.0 and (lev["t"] is None or -100.0 <= lev["t"] <= 50.0):
            n_plausible += 1
        cur["levels"].append(lev)
    out = []
    for s in snds:
        merged: dict[float, dict] = {}
        for L in s["levels"]:
            t, dpd, rh = L["t"], L["dpd"], L["rh"]
            L["td"] = t - dpd if t is not None and dpd is not None else None
            if L["td"] is None and t is not None and rh is not None and rh > 0:
                L["td"] = td_from_rh(t, rh)
            if t is not None and L["td"] is not None:
                L["rh"] = rh_from_td(t, L["td"])
            key = round(L["p"], 2)
            if key in merged:
                old = merged[key]
                for k in ("z", "t", "td", "rh"):
                    if old[k] is None and L[k] is not None:
                        old[k] = L[k]
                old["sfc"] = old["sfc"] or L["sfc"]
            else:
                merged[key] = L
        levels = sorted(merged.values(), key=lambda L: -L["p"])
        if sum(1 for L in levels if L["t"] is not None) >= 5:
            s["levels"] = levels
            s["psfc"] = next((L["p"] for L in levels if L["sfc"]), None)
            out.append(s)
    return out, {"data_lines": n_lines, "plausible": n_plausible}


def interp_logp(levels: list[dict], key: str, p: float, max_gap: float = 0.2) -> float | None:
    pts = sorted((math.log(L["p"]), L[key]) for L in levels if L.get(key) is not None)
    lp = math.log(p)
    for a, va in pts:
        if abs(a - lp) < 1e-6:
            return va                                        # reported at this level: no interpolation
    for (a, va), (b, vb) in zip(pts, pts[1:]):
        if a <= lp <= b:
            if b - a > max_gap:
                return None
            return va if b == a else va + (vb - va) * (lp - a) / (b - a)
    return None


def sonde_at(s: dict, p: float) -> dict | None:
    if s.get("psfc") and p > s["psfc"] + 0.5:
        return None                                          # below the station
    t = interp_logp(s["levels"], "t", p)
    td = interp_logp(s["levels"], "td", p)
    z = interp_logp(s["levels"], "z", p)
    if t is None:
        return None
    if td is not None and td > t:
        td = t
    return {"t": t, "td": td, "rh": None if td is None else rh_from_td(t, td), "z": z}


def load_sondes(t0: datetime, t1: datetime, info: dict) -> tuple[dict, dict]:
    stations = igra_station_list()
    base, files = igra_listing()
    info["igra_dir"] = base
    sondes: dict[str, list[dict]] = {}
    meta: dict[str, dict] = {}
    for fname in files:
        sid = fname[:11]
        try:
            r = http_get(base + fname, timeout=(20, 300))
            if r.status_code != 200:
                error(f"IGRA2 {fname}: HTTP {r.status_code}")
                continue
            zf = zipfile.ZipFile(io.BytesIO(r.content))
            text = zf.read(zf.namelist()[0]).decode("ascii", "replace")
        except Exception as exc:                              # noqa: BLE001 - record and keep going
            error(f"IGRA2 {fname}: {exc!r}")
            continue
        snds, chk = parse_igra(text, t0, t1)
        last_any = max((ln[13:26] for ln in text.splitlines() if ln.startswith("#")), default="")
        ok_share = chk["plausible"] / chk["data_lines"] if chk["data_lines"] else 1.0
        log(f"IGRA2 {fname}: {len(r.content) / 1e6:.1f} MB, last header {last_any!r}, "
            f"{len(snds)} soundings at 00/12Z in window, plausible level share {ok_share:.3f}")
        if chk["data_lines"] and ok_share < 0.95:
            error(f"IGRA2 {fname}: only {ok_share:.1%} plausible levels, parser layout suspect; skipped")
            continue
        if snds:
            sondes[sid] = snds
            st = stations.get(sid, {})
            lat = st.get("lat") if st.get("lat") not in (None, -98.8888) else snds[-1]["lat"]
            lon = st.get("lon") if st.get("lon") not in (None, -998.8888) else snds[-1]["lon"]
            meta[sid] = {"id": sid, "name": st.get("name", ""), "lat": lat, "lon": lon, "elev": st.get("elev"),
                         "n": len(snds), "first": snds[0]["time"].isoformat(), "last": snds[-1]["time"].isoformat()}
            ex = snds[-1]
            show = [L for L in ex["levels"] if round(L["p"]) in (1000, 925, 850, 700, 500)]
            log(f"  example {sid} {ex['time']:%Y-%m-%d %HZ}: " + ", ".join(
                f"{L['p']:.0f}hPa z={L['z']} T={L['t']} Td={None if L['td'] is None else round(L['td'], 1)}"
                for L in show))
    return sondes, meta


# ------------------------------------------------------------------------------------------------ COSMIC-2 wetPf2

C2_URL = "https://data.cosmic.ucar.edu/gnss-ro/cosmic2/nrt/level2/{y}/{doy:03d}/wetPf2_nrt_{y}_{doy:03d}.tar.gz"
GPS_EPOCH = datetime(1980, 1, 6, tzinfo=UTC)
STAMP = re.compile(r"(\d{4})\.(\d{3})\.(\d{2})\.(\d{2})")


class Counting:
    def __init__(self, raw):
        self.raw = raw
        self.n = 0

    def read(self, size=-1):
        b = self.raw.read(size)
        self.n += len(b)
        return b


def _gattr(ds, name):
    try:
        return ds.getncattr(name)
    except AttributeError:
        return None


def _arr(ds, name):
    if name not in ds.variables:
        return None
    a = np.asarray(np.ma.filled(ds.variables[name][:].astype(float), np.nan), dtype=float).ravel()
    a[a <= -998.0] = np.nan
    return a


def read_wetpf2(ds, member: str, st: Counter) -> dict | None:
    try:
        lat, lon = float(_gattr(ds, "lat")), float(_gattr(ds, "lon"))
    except (TypeError, ValueError):
        st["no_location"] += 1
        return None
    if lon > 180:
        lon -= 360
    la0, la1, lo0, lo1 = RO_BOX
    if not (la0 <= lat <= la1 and lo0 <= lon <= lo1):
        return None
    st["in_box"] += 1
    bad = _gattr(ds, "bad")
    if bad is not None and str(bad).strip() not in ("0", "0.0"):
        st["bad"] += 1
        return None
    t = None
    start = _gattr(ds, "start_time")
    if start is not None:
        try:
            t = GPS_EPOCH + timedelta(seconds=float(start) - 18)    # GPS - UTC = 18 s since 2017
        except (TypeError, ValueError, OverflowError):
            t = None
    if t is None:
        m = STAMP.search(member) or STAMP.search(str(_gattr(ds, "fileStamp") or ""))
        if m:
            y, doy, hh, mm = map(int, m.groups())
            t = datetime(y, 1, 1, tzinfo=UTC) + timedelta(days=doy - 1, hours=hh, minutes=mm)
    if t is None:
        st["no_time"] += 1
        return None
    z, nobs = _arr(ds, "MSL_alt"), _arr(ds, "Ref_obs")
    if z is None or nobs is None:
        st["no_vars"] += 1
        return None
    pres, temp, vp = _arr(ds, "Pres"), _arr(ds, "Temp"), _arr(ds, "Vp")
    plat, plon = _arr(ds, "Lat"), _arr(ds, "Lon")
    sel = np.isfinite(z) & (z >= -0.5) & (z <= 12.0)
    good = sel & np.isfinite(nobs) & (nobs > 0)
    if good.sum() < 10:
        st["too_short"] += 1
        return None
    mlat, mlon = lat, lon
    if plat is not None and plon is not None and len(plat) == len(z):
        low = sel & (z <= 6.0) & np.isfinite(plat) & np.isfinite(plon)
        if low.any():
            mlat = float(np.mean(plat[low]))
            lo = plon[low]
            mlon = float(np.mean(np.where(lo > 180, lo - 360, lo)))

    def cut(a):
        return a[sel] if a is not None and len(a) == len(z) else np.full(int(sel.sum()), np.nan)

    st["kept"] += 1
    return {"id": os.path.basename(member), "time": t, "lat": mlat, "lon": mlon, "plat": lat, "plon": lon,
            "z": z[sel], "n_obs": nobs[sel], "p": cut(pres), "t": cut(temp), "vp": cut(vp),
            "lowest_km": float(np.min(z[good])), "anc": str(_gattr(ds, "ancMet_type") or "").strip()}


def ro_day(day: date, st: Counter) -> list[dict]:
    import netCDF4
    url = C2_URL.format(y=day.year, doy=day.timetuple().tm_yday)
    r = http_get(url, stream=True, timeout=(30, 600))
    if r.status_code != 200:
        r.close()
        raise RuntimeError(f"HTTP {r.status_code} for {url}")
    r.raw.decode_content = False
    src = Counting(r.raw)
    out = []
    try:
        with tarfile.open(fileobj=src, mode="r|gz") as tf:
            for m in tf:
                if not m.isfile() or "wetPf2" not in os.path.basename(m.name):
                    continue
                st["members"] += 1
                f = tf.extractfile(m)
                if f is None:
                    continue
                blob = f.read()
                try:
                    ds = netCDF4.Dataset("wetPf2", mode="r", memory=blob)
                except Exception as exc:                      # noqa: BLE001
                    st["open_error"] += 1
                    if st["open_error"] <= 3:
                        log(f"cannot open {m.name}: {exc!r}")
                    continue
                try:
                    prof = read_wetpf2(ds, m.name, st)
                finally:
                    ds.close()
                if prof:
                    out.append(prof)
    finally:
        r.close()
        st["bytes"] += src.n
    return out


def dist_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    la1, lo1, la2, lo2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def load_ro(days: list[date], max_ro: int, info: dict) -> list[dict]:
    st: Counter = Counter()
    profiles: list[dict] = []
    ok_days = []
    for day in days:
        t_start = time.time()
        for attempt in (1, 2):
            before = len(profiles)
            try:
                got = ro_day(day, st)
            except Exception as exc:                          # noqa: BLE001
                del profiles[before:]
                if attempt == 2:
                    error(f"COSMIC-2 {day}: {exc!r}")
                else:
                    log(f"COSMIC-2 {day}: {exc!r}; retrying")
                continue
            profiles.extend(got)
            ok_days.append(day.isoformat())
            log(f"COSMIC-2 {day}: {len(got)} profiles kept in box ({time.time() - t_start:.0f} s, "
                f"{st['bytes'] / 1e9:.2f} GB so far, {st['members']} members so far)")
            break
    info["ro_days_ok"] = ok_days
    info["ro_counts"] = dict(st)
    profiles.sort(key=lambda p: dist_km(TW_CENTER, (p["lat"], p["lon"])))
    chosen = profiles[:max_ro] if max_ro else profiles
    chosen.sort(key=lambda p: p["time"])
    info["ro_in_box_good"] = len(profiles)
    info["ro_used"] = len(chosen)
    info["ro_anc"] = dict(Counter(p["anc"] for p in chosen))
    log(f"COSMIC-2: {len(profiles)} good profiles in box, using the {len(chosen)} nearest to Taiwan; "
        f"background (ancMet_type) {info['ro_anc']}")
    if chosen:
        ex = chosen[0]
        k = np.argsort(ex["z"])
        sample = [(round(float(ex["z"][i]), 2), round(float(ex["n_obs"][i]), 1), round(float(ex["t"][i]), 1))
                  for i in k[:: max(1, len(k) // 6)]]
        log(f"  example {ex['id']} {ex['time']:%Y-%m-%d %H:%M} ({ex['lat']:.2f},{ex['lon']:.2f}) "
            f"lowest {ex['lowest_km']:.2f} km; (z km, N_obs, T C): {sample}")
    return chosen


def ro_n_at(prof: dict, zkm: float) -> float | None:
    z, n = prof["z"], prof["n_obs"]
    ok = np.isfinite(z) & np.isfinite(n) & (n > 0)
    z, n = z[ok], n[ok]
    if len(z) < 2:
        return None
    k = np.argsort(z)
    z, n = z[k], n[k]
    if zkm < z[0] or zkm > z[-1]:
        return None
    j = int(np.searchsorted(z, zkm))
    if j == 0:
        return float(n[0])
    z0, z1 = z[j - 1], z[j]
    if z1 - z0 > 0.5:
        return None
    f = 0.0 if z1 == z0 else (zkm - z0) / (z1 - z0)
    return float(math.exp(math.log(n[j - 1]) + f * (math.log(n[j]) - math.log(n[j - 1]))))


def ro_at_p(prof: dict, p: float) -> dict | None:
    P, T, V = prof["p"], prof["t"], prof["vp"]
    ok = np.isfinite(P) & (P > 0) & np.isfinite(T)
    if ok.sum() < 2:
        return None
    lp = np.log(P[ok])
    k = np.argsort(lp)
    lp, t, v = lp[k], T[ok][k], V[ok][k]
    x = math.log(p)
    if x < lp[0] or x > lp[-1]:
        return None
    j = int(np.searchsorted(lp, x))
    if j == 0:
        j = 1
    a, b = lp[j - 1], lp[j]
    if b - a > 0.1:
        return None
    f = 0.0 if b == a else (x - a) / (b - a)
    tt = float(t[j - 1] + f * (t[j] - t[j - 1]))
    e = float(v[j - 1] + f * (v[j] - v[j - 1])) if np.isfinite(v[j - 1]) and np.isfinite(v[j]) else None
    td = td_from_e(e) if e is not None else None
    if td is not None and td > tt:
        td = tt
    return {"t": tt, "td": td}


# ------------------------------------------------------------------------------------------------ Open-Meteo

SR_URL = "https://single-runs-api.open-meteo.com/v1/forecast"


class QuotaStop(Exception):
    pass


class Ledger:
    """Weighted Open-Meteo calls (same weighting as skyglow-tw: points x max(1, vars/10) x max(1, days/14))."""

    def __init__(self, per_min: float, per_hour: float, cap: float):
        self.per_min, self.per_hour, self.cap = per_min, per_hour, cap
        self.events: list[tuple[float, float]] = []
        self.weight = 0.0
        self.requests = 0
        self.failed = 0
        self.stop: str | None = None

    def wait(self, w: float) -> None:
        if self.weight + w > self.cap:
            self.stop = f"job cap of {self.cap:.0f} weighted calls reached"
            raise QuotaStop(self.stop)
        while True:
            now = time.time()
            m = sum(x for t, x in self.events if now - t < 60)
            h = sum(x for t, x in self.events if now - t < 3600)
            if m + w <= self.per_min and h + w <= self.per_hour:
                return
            time.sleep(3)

    def add(self, w: float) -> None:
        self.events.append((time.time(), w))
        self.weight += w
        self.requests += 1


LEDGER = Ledger(450, 4500, 7500)
USE_FH = True


def om_fetch(run: datetime, model: str, points: list[tuple[float, float]], levels: list[int], fh: int) -> list[dict]:
    global USE_FH
    variables = [f"{v}_{p}hPa" for p in levels for v in ("temperature", "relative_humidity", "geopotential_height")]
    params = {
        "latitude": ",".join(f"{la:.4f}" for la, _ in points),
        "longitude": ",".join(f"{lo:.4f}" for _, lo in points),
        "hourly": ",".join(variables),
        "models": model,
        "run": run.strftime("%Y-%m-%dT%H:%M"),
        "timezone": "GMT",
        "timeformat": "unixtime",
        "cell_selection": "nearest",
    }
    if USE_FH:
        params["forecast_hours"] = str(fh)
    days = math.ceil(fh / 24) if USE_FH else 16
    w = len(points) * max(1.0, len(variables) / 10.0) * max(1.0, days / 14.0)
    LEDGER.wait(w)
    for attempt in range(6):
        try:
            r = SESSION.get(SR_URL, params=params, timeout=(20, 180))
        except requests.RequestException as exc:
            log(f"open-meteo {model} {run:%m-%d %H}Z: {exc!r}")
            time.sleep(10 * (attempt + 1))
            continue
        if r.status_code == 429:
            body = r.text[:300]
            log(f"open-meteo 429 {model} {run:%m-%d %H}Z: {body}")
            if "daily" in body.lower():
                LEDGER.stop = body
                raise QuotaStop(body)
            time.sleep(65)
            continue
        if r.status_code >= 500:
            time.sleep(10 * (attempt + 1))
            continue
        LEDGER.add(w)
        if r.status_code != 200:
            body = r.text[:300]
            if USE_FH and "forecast_hours" in body:
                USE_FH = False
                log(f"Single Runs refused forecast_hours ({body}); fetching whole runs")
                return om_fetch(run, model, points, levels, fh)
            LEDGER.failed += 1
            raise RuntimeError(f"HTTP {r.status_code}: {body}")
        js = r.json()
        items = js if isinstance(js, list) else [js]
        if len(items) != len(points):
            LEDGER.failed += 1
            raise RuntimeError(f"expected {len(points)} locations, got {len(items)}")
        out = []
        for it in items:
            hourly = it.get("hourly") or {}
            data = {}
            for v in variables:
                arr = hourly.get(v)
                data[v] = arr if arr is not None else hourly.get(f"{v}_{model}")
            out.append({"times": [int(t) for t in hourly.get("time", [])], "data": data,
                        "lat": it.get("latitude"), "lon": it.get("longitude"), "elev": it.get("elevation")})
        need = int(run.timestamp()) + (fh - 1) * H
        if USE_FH and out and need not in out[0]["times"]:
            USE_FH = False
            log(f"forecast_hours={fh} did not return the hours after {run:%Y-%m-%d %H}Z "
                f"(first {out[0]['times'][:2]}); fetching whole runs")
            return om_fetch(run, model, points, levels, fh)
        return out
    LEDGER.failed += 1
    raise RuntimeError("open-meteo: retries exhausted")


def model_profile(item: dict, levels: list[int], ts: int) -> dict[int, dict]:
    try:
        i = item["times"].index(ts)
    except ValueError:
        return {}
    out = {}
    for p in levels:
        vals = []
        for v in ("temperature", "relative_humidity", "geopotential_height"):
            arr = item["data"].get(f"{v}_{p}hPa")
            vals.append(arr[i] if arr is not None and i < len(arr) else None)
        t, rh, z = vals
        if t is None or rh is None or z is None:
            continue
        t, rh, z = float(t), float(rh), float(z)
        out[p] = {"t": t, "rh": rh, "z": z, "td": td_from_rh(t, rh)}
    return out


def floor12(t: datetime) -> datetime:
    return t.replace(hour=0 if t.hour < 12 else 12, minute=0, second=0, microsecond=0)


def fetch_models(sondes: dict, meta: dict, ro: list[dict], info: dict) -> tuple[dict, dict]:
    """Model profiles keyed by (station, valid_ts, lead, model) and by (ro_id, model)."""
    plan: dict[datetime, dict] = defaultdict(lambda: {"st": False, "ro": []})
    for snds in sondes.values():
        for s in snds:
            for lead in LEADS:
                plan[s["time"] - timedelta(hours=lead)]["st"] = True
    for prof in ro:
        run = floor12(prof["time"]) - timedelta(hours=12)
        valid = (prof["time"] + timedelta(minutes=30)).replace(minute=0, second=0, microsecond=0)
        prof["run"], prof["valid"], prof["lead"] = run, valid, int((valid - run).total_seconds() // H)
        plan[run]["ro"].append(prof)
    st_ids = sorted(meta)
    st_points = [(meta[s]["lat"], meta[s]["lon"]) for s in st_ids]
    sonde_index = {(sid, int(s["time"].timestamp())): s for sid, snds in sondes.items() for s in snds}
    st_out: dict = {}
    ro_out: dict = {}
    grid_seen: dict = {}
    n_fail = 0
    info["om_runs"] = len(plan)
    log(f"Open-Meteo plan: {len(plan)} runs, {len(st_ids)} stations, {len(ro)} RO profiles, models {MODELS}")
    try:
        for run in sorted(plan):
            job = plan[run]
            for model in MODELS:
                if job["st"] and st_points:
                    levels = [p for p in NATIVE[model] if p >= 500]
                    try:
                        items = om_fetch(run, model, st_points, levels, 26)
                    except QuotaStop:
                        raise
                    except Exception as exc:                  # noqa: BLE001
                        n_fail += 1
                        error(f"open-meteo stations {model} run {run:%Y-%m-%d %H}Z: {exc}")
                    else:
                        for sid, item in zip(st_ids, items):
                            grid_seen.setdefault((sid, model), (item["lat"], item["lon"], item["elev"]))
                            for lead in LEADS:
                                valid = int(run.timestamp()) + lead * H
                                if (sid, valid) in sonde_index:
                                    st_out[(sid, valid, lead, model)] = model_profile(item, levels, valid)
                if job["ro"]:
                    pts = [(p["lat"], p["lon"]) for p in job["ro"]]
                    try:
                        items = om_fetch(run, model, pts, NATIVE[model], 26)
                    except QuotaStop:
                        raise
                    except Exception as exc:                  # noqa: BLE001
                        n_fail += 1
                        error(f"open-meteo RO {model} run {run:%Y-%m-%d %H}Z: {exc}")
                    else:
                        for prof, item in zip(job["ro"], items):
                            ro_out[(prof["id"], model)] = model_profile(item, NATIVE[model],
                                                                       int(prof["valid"].timestamp()))
    except QuotaStop as exc:
        error(f"Open-Meteo stopped early: {exc}")
    info["om_grid_cells"] = {f"{k[0]} {k[1]}": v for k, v in grid_seen.items()}
    log(f"Open-Meteo: {LEDGER.requests} requests, {LEDGER.weight:.0f} weighted calls, {n_fail} failed")
    return st_out, ro_out


# ------------------------------------------------------------------------------------------------ scoring

def r3(x) -> float | None:
    return None if x is None or not np.isfinite(x) else round(float(x), 3)


def block(rows: list[dict]) -> dict:
    """rows carry To, Tdo, RHo (observation) and Tm, Tdm, RHm (forecast)."""
    if not rows:
        return {"n": 0}
    dT = np.array([r["Tm"] - r["To"] for r in rows])
    dTd = np.array([r["Tdm"] - r["Tdo"] for r in rows])
    rh = [(r["RHm"] - r["RHo"]) for r in rows if r.get("RHm") is not None and r.get("RHo") is not None]
    dRH = np.array(rh) if rh else np.array([np.nan])
    sim = (np.abs(dT) <= TOL_T) & (np.abs(dTd) <= TOL_TD)
    return {
        "n": len(rows),
        "similar_pct": r3(100 * sim.mean()),
        "T_within_1C_pct": r3(100 * (np.abs(dT) <= TOL_T).mean()),
        "Td_within_2C_pct": r3(100 * (np.abs(dTd) <= TOL_TD).mean()),
        "T_bias": r3(dT.mean()), "T_rmse": r3(np.sqrt((dT ** 2).mean())), "T_mae": r3(np.abs(dT).mean()),
        "Td_bias": r3(dTd.mean()), "Td_rmse": r3(np.sqrt((dTd ** 2).mean())), "Td_mae": r3(np.abs(dTd).mean()),
        "RH_bias": r3(np.nanmean(dRH)), "RH_rmse": r3(np.sqrt(np.nanmean(dRH ** 2))),
    }


def _ci(v: np.ndarray):
    v = v[np.isfinite(v)]
    return [round(float(np.percentile(v, 2.5)), 3), round(float(np.percentile(v, 97.5)), 3)] if len(v) else None


def bootstrap(per_model: dict, spec: dict, B: int = 2000, seed: int = 11) -> tuple[dict, dict]:
    """Cluster bootstrap: per_model[m][key] are per-cluster sums (same clusters for every model), spec maps a metric
    name to (key, 'pct' | 'rms'). Returns 95 % intervals per model and for each pairwise difference."""
    models = list(per_model)
    C = len(per_model[models[0]]["n"]) if models else 0
    if C < 5:
        return {}, {}
    idx = np.random.default_rng(seed).integers(0, C, size=(B, C))
    draws = {}
    for m in models:
        n = per_model[m]["n"][idx].sum(axis=1).astype(float)
        n[n == 0] = np.nan
        draws[m] = {}
        for name, (key, kind) in spec.items():
            s = per_model[m][key][idx].sum(axis=1)
            draws[m][name] = 100.0 * s / n if kind == "pct" else np.sqrt(s / n)
    ci = {m: {name: _ci(v) for name, v in d.items()} for m, d in draws.items()}
    pairs = {}
    for i, a in enumerate(models):
        for b in models[i + 1:]:
            pairs[f"{LABEL[a]} − {LABEL[b]}"] = {name: _ci(draws[a][name] - draws[b][name]) for name in spec}
    return ci, pairs


SONDE_SPEC = {"similar_pct": ("sim", "pct"), "T_rmse": ("t2", "rms"), "Td_rmse": ("td2", "rms")}


def sums_by_cluster(clusters: dict, getter) -> dict:
    keys = sorted(clusters)
    out = {"n": [], "sim": [], "t2": [], "td2": []}
    for c in keys:
        rows = [getter(k) for k in clusters[c]]
        dT = np.array([r["Tm"] - r["To"] for r in rows])
        dTd = np.array([r["Tdm"] - r["Tdo"] for r in rows])
        out["n"].append(len(rows))
        out["sim"].append(int(((np.abs(dT) <= TOL_T) & (np.abs(dTd) <= TOL_TD)).sum()))
        out["t2"].append(float((dT ** 2).sum()))
        out["td2"].append(float((dTd ** 2).sum()))
    return {k: np.array(v, dtype=float) for k, v in out.items()}


def low_features(rows: list[dict]) -> dict:
    layers = saturated_layers(rows, RH_SAT)
    cands = [L for L in layers if L[0] < SAT_BASE_MAX_M]
    top = max(cands, key=lambda L: L[1])[1] if cands else None
    inv = max(b["t"] - a["t"] for a, b in zip(rows, rows[1:]))
    return {"sat": top is not None, "top": top, "inv": inv}


def agreement(pairs: list[tuple[dict, dict]]) -> dict:
    """pairs of (observed features, forecast features) for the same sounding."""
    if not pairs:
        return {"n": 0}
    out = {"n": len(pairs)}
    for name, test in (("saturated_layer", lambda f: f["sat"]), ("inversion", lambda f: f["inv"] > 0)):
        o = np.array([test(a) for a, _ in pairs])
        m = np.array([test(b) for _, b in pairs])
        hits = int((o & m).sum())
        out[name] = {
            "obs_rate_pct": r3(100 * o.mean()), "model_rate_pct": r3(100 * m.mean()),
            "agree_pct": r3(100 * (o == m).mean()),
            "pod_pct": r3(100 * hits / o.sum()) if o.sum() else None,
            "far_pct": r3(100 * (m.sum() - hits) / m.sum()) if m.sum() else None,
        }
    tops = [abs(b["top"] - a["top"]) for a, b in pairs if a["top"] is not None and b["top"] is not None]
    out["saturated_layer"]["top_mae_m"] = r3(np.mean(tops)) if tops else None
    out["saturated_layer"]["n_both"] = len(tops)
    inv_o = np.array([a["inv"] for a, _ in pairs])
    inv_m = np.array([b["inv"] for _, b in pairs])
    out["inversion"]["strength_mae_C"] = r3(np.abs(inv_m - inv_o).mean())
    out["inversion"]["strength_corr"] = r3(np.corrcoef(inv_o, inv_m)[0, 1]) if len(pairs) > 2 and inv_o.std() > 0 \
        and inv_m.std() > 0 else None
    return out


def score_sondes(sondes: dict, st_out: dict) -> tuple[dict, list[dict]]:
    rows: list[dict] = []
    obs_cache: dict = {}
    for sid, snds in sondes.items():
        for s in snds:
            v = int(s["time"].timestamp())
            for p in ALL_LEVELS:
                if p >= 500:
                    obs_cache[(sid, v, p)] = sonde_at(s, p)
    for (sid, v, lead, model), prof in st_out.items():
        for p, m in prof.items():
            o = obs_cache.get((sid, v, p))
            if not o:
                continue
            rows.append({"station": sid, "valid": v, "lead": lead, "model": model, "p": p,
                         "To": o["t"], "Tdo": o["td"], "RHo": o["rh"], "zo": o["z"],
                         "Tm": m["t"], "Tdm": m["td"], "RHm": m["rh"], "zm": m["z"]})
    res: dict = {"by_lead": {}}
    clim_t: dict = defaultdict(list)
    clim_td: dict = defaultdict(list)
    for (sid, v, p), o in obs_cache.items():
        if o and o["td"] is not None:
            hh = datetime.fromtimestamp(v, UTC).hour
            clim_t[(sid, hh, p)].append(o["t"])
            clim_td[(sid, hh, p)].append(o["td"])
    for lead in LEADS:
        by: dict = defaultdict(dict)
        for r in rows:
            if r["lead"] == lead and r["p"] in SONDE_LEVELS and r["Tdo"] is not None and r["Tdm"] is not None:
                by[(r["station"], r["valid"], r["p"])][r["model"]] = r
        keys = sorted(k for k, d in by.items() if all(m in d for m in MODELS))
        clusters: dict = defaultdict(list)
        for k in keys:
            clusters[k[:2]].append(k)
        L: dict = {"n_levels": len(keys), "n_soundings": len(clusters), "models": {}, "layers": {}}
        for m in MODELS:
            L["models"][m] = block([by[k][m] for k in keys])
            L["layers"][m] = {"1000-850": block([by[k][m] for k in keys if k[2] in LOW]),
                              "700-500": block([by[k][m] for k in keys if k[2] in MID])}
        per_model = {m: sums_by_cluster(clusters, lambda k, m=m: by[k][m]) for m in MODELS}
        L["ci95"], L["pairwise_diff_ci95"] = bootstrap(per_model, SONDE_SPEC)
        # baselines on the same keys: period-mean sounding (in-sample) and the sounding 24 h earlier (persistence)
        clim_rows, pers_rows, pers_model = [], [], defaultdict(list)
        for k in keys:
            sid, v, p = k
            o = by[k][MODELS[0]]
            hh = datetime.fromtimestamp(v, UTC).hour
            ct, ctd = clim_t.get((sid, hh, p)), clim_td.get((sid, hh, p))
            if ct and len(ct) >= 5:
                clim_rows.append({**o, "Tm": float(np.mean(ct)), "Tdm": float(np.mean(ctd)), "RHm": None})
            prev = obs_cache.get((sid, v - 24 * H, p))
            if prev and prev["td"] is not None:
                pers_rows.append({**o, "Tm": prev["t"], "Tdm": prev["td"], "RHm": prev["rh"]})
                for m in MODELS:
                    pers_model[m].append(by[k][m])
        L["baseline_climatology"] = block(clim_rows)
        L["baseline_persistence_24h"] = block(pers_rows)
        L["models_on_persistence_keys"] = {m: block(v) for m, v in pers_model.items()}
        # cloud-sea features from 1000 to 700 hPa: common levels, then each model's own levels
        L["features"] = {}
        for tag in ("common", "native"):
            pairs: dict = defaultdict(list)
            for (sid, v) in sorted({(r["station"], r["valid"]) for r in rows if r["lead"] == lead}):
                per = {}
                for m in MODELS:
                    lv = FEATURE_COMMON if tag == "common" else [p for p in NATIVE[m] if p >= 700]
                    prof = st_out.get((sid, v, lead, m)) or {}
                    obs = [obs_cache.get((sid, v, p)) for p in lv]
                    mod = [prof.get(p) for p in lv]
                    if any(o is None or o["rh"] is None or o["z"] is None for o in obs) or any(x is None for x in mod):
                        break
                    o_rows = sorted(({"z": o["z"], "rh": o["rh"], "t": o["t"]} for o in obs), key=lambda r: r["z"])
                    m_rows = sorted(({"z": x["z"], "rh": x["rh"], "t": x["t"]} for x in mod), key=lambda r: r["z"])
                    per[m] = (low_features(o_rows), low_features(m_rows))
                else:
                    for m in MODELS:
                        pairs[m].append(per[m])
            L["features"][tag] = {m: agreement(pairs[m]) for m in MODELS}
        res["by_lead"][str(lead)] = L
    return res, rows


def score_ro(ro: list[dict], ro_out: dict) -> tuple[dict, list[dict]]:
    rows: list[dict] = []
    for prof in ro:
        for m in MODELS:
            mp = ro_out.get((prof["id"], m)) or {}
            for p, x in mp.items():
                zkm = x["z"] / 1000.0
                n_obs = ro_n_at(prof, zkm)
                tp = ro_at_p(prof, p)
                rows.append({"id": prof["id"], "time": prof["time"].isoformat(), "lead": prof["lead"],
                             "lat": round(prof["lat"], 3), "lon": round(prof["lon"], 3), "model": m, "p": p,
                             "z_km": round(zkm, 3), "N_obs": n_obs, "N_model": refractivity(p, x["t"], x["rh"]),
                             "T_ro": None if tp is None else tp["t"], "Td_ro": None if tp is None else tp["td"],
                             "Tm": x["t"], "Tdm": x["td"], "RHm": x["rh"]})
    res: dict = {"n_profiles": len(ro),
                 "lowest_km_quantiles": [round(float(q), 2) for q in np.percentile([p["lowest_km"] for p in ro],
                                                                                   [10, 25, 50, 75, 90])]
                 if ro else None,
                 "lead_hours": dict(Counter(p.get("lead") for p in ro))}
    # refractivity: background-independent observation
    by: dict = defaultdict(dict)
    for r in rows:
        if r["N_obs"] is not None and r["p"] in COMMON:
            by[(r["id"], r["p"])][r["model"]] = r
    keys = sorted(k for k, d in by.items() if all(m in d for m in MODELS))
    clusters: dict = defaultdict(list)
    for k in keys:
        clusters[k[0]].append(k)

    def nblock(sel: list[dict]) -> dict:
        if not sel:
            return {"n": 0}
        d = np.array([100 * (r["N_model"] - r["N_obs"]) / r["N_obs"] for r in sel])
        return {"n": len(sel), "within_2pct": r3(100 * (np.abs(d) <= TOL_N).mean()), "bias_pct": r3(d.mean()),
                "rmse_pct": r3(np.sqrt((d ** 2).mean()))}

    N: dict = {"n_levels": len(keys), "n_profiles": len(clusters), "models": {}, "by_height": {}}
    for m in MODELS:
        N["models"][m] = nblock([by[k][m] for k in keys])
        N["by_height"][m] = {}
        for lo, hi in HEIGHT_BINS:
            sel = [by[k][m] for k in keys if lo <= np.mean([by[k][x]["z_km"] for x in MODELS]) < hi]
            N["by_height"][m][f"{lo:g}-{hi:g} km"] = nblock(sel)
    per_model = {}
    for m in MODELS:
        acc = {"n": [], "hit": [], "sq": []}
        for c in sorted(clusters):
            d = np.array([100 * (by[k][m]["N_model"] - by[k][m]["N_obs"]) / by[k][m]["N_obs"] for k in clusters[c]])
            acc["n"].append(len(d))
            acc["hit"].append(int((np.abs(d) <= TOL_N).sum()))
            acc["sq"].append(float((d ** 2).sum()))
        per_model[m] = {k: np.array(v, dtype=float) for k, v in acc.items()}
    N["ci95"], N["pairwise_diff_ci95"] = bootstrap(per_model, {"within_2pct": ("hit", "pct"),
                                                              "rmse_pct": ("sq", "rms")})
    res["refractivity"] = N
    # wetPf2 temperature / dew point (1D-Var retrieval with a model background: partly circular)
    by2: dict = defaultdict(dict)
    for r in rows:
        if r["T_ro"] is not None and r["Td_ro"] is not None and r["p"] in COMMON and r["p"] >= 500:
            by2[(r["id"], r["p"])][r["model"]] = {**r, "To": r["T_ro"], "Tdo": r["Td_ro"],
                                                  "RHo": rh_from_td(r["T_ro"], r["Td_ro"])}
    keys2 = sorted(k for k, d in by2.items() if all(m in d for m in MODELS))
    clusters2: dict = defaultdict(list)
    for k in keys2:
        clusters2[k[0]].append(k)
    W: dict = {"n_levels": len(keys2), "n_profiles": len(clusters2), "models": {}, "layers": {}}
    for m in MODELS:
        W["models"][m] = block([by2[k][m] for k in keys2])
        W["layers"][m] = {"1000-850": block([by2[k][m] for k in keys2 if k[1] in LOW]),
                          "700-500": block([by2[k][m] for k in keys2 if k[1] in MID])}
    per_model2 = {m: sums_by_cluster(clusters2, lambda k, m=m: by2[k][m]) for m in MODELS}
    W["ci95"], W["pairwise_diff_ci95"] = bootstrap(per_model2, SONDE_SPEC)
    res["wetpf2_skewt"] = W
    return res, rows


# ------------------------------------------------------------------------------------------------ output

def write_csv(path: str, rows: list[dict]) -> None:
    if not rows:
        return
    cols = list(rows[0])
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow({k: (round(v, 3) if isinstance(v, float) else v) for k, v in r.items()})


def fmt(x, unit="") -> str:
    return "–" if x is None else f"{x:.2f}{unit}" if isinstance(x, float) else f"{x}{unit}"


def report_md(summary: dict) -> str:
    out = ["# 探空 / 福衛七號掩星 vs 預報剖面", "",
           f"期間 {summary['window']['start']} – {summary['window']['end']}（UTC）；相符＝T 差 ≤1 °C 且 Td 差 ≤2 °C。", ""]
    so = summary.get("radiosonde") or {}
    for lead, L in (so.get("by_lead") or {}).items():
        out += [f"## 探空，預報提前 {lead} 小時（{L['n_soundings']} 次探空、{L['n_levels']} 個層次，1000–500 hPa）", "",
                "| 模式 | 相符率 | T RMSE | Td RMSE | T 偏差 | Td 偏差 |", "|---|---|---|---|---|---|"]
        for m in MODELS:
            b = L["models"][m]
            out.append(f"| {LABEL[m]} | {fmt(b.get('similar_pct'), '%')} | {fmt(b.get('T_rmse'))} | "
                       f"{fmt(b.get('Td_rmse'))} | {fmt(b.get('T_bias'))} | {fmt(b.get('Td_bias'))} |")
        for name, key in (("期間平均探空", "baseline_climatology"), ("前一天探空", "baseline_persistence_24h")):
            b = L.get(key) or {}
            out.append(f"| 基準：{name} | {fmt(b.get('similar_pct'), '%')} | {fmt(b.get('T_rmse'))} | "
                       f"{fmt(b.get('Td_rmse'))} | {fmt(b.get('T_bias'))} | {fmt(b.get('Td_bias'))} |")
        out.append("")
    ro = summary.get("ro") or {}
    if ro.get("refractivity"):
        N = ro["refractivity"]
        out += [f"## 掩星折射率（{N['n_profiles']} 條剖面、{N['n_levels']} 個層次）", "",
                "| 模式 | ±2% 內 | 偏差 % | RMSE % |", "|---|---|---|---|"]
        for m in MODELS:
            b = N["models"][m]
            out.append(f"| {LABEL[m]} | {fmt(b.get('within_2pct'), '%')} | {fmt(b.get('bias_pct'))} | "
                       f"{fmt(b.get('rmse_pct'))} |")
        out.append("")
    if ro.get("wetpf2_skewt"):
        W = ro["wetpf2_skewt"]
        out += [f"## 掩星 wetPf2 斜溫圖（{W['n_profiles']} 條、{W['n_levels']} 層，含背景場）", "",
                "| 模式 | 相符率 | T RMSE | Td RMSE |", "|---|---|---|---|"]
        for m in MODELS:
            b = W["models"][m]
            out.append(f"| {LABEL[m]} | {fmt(b.get('similar_pct'), '%')} | {fmt(b.get('T_rmse'))} | "
                       f"{fmt(b.get('Td_rmse'))} |")
        out.append("")
    if summary.get("errors"):
        out += ["## 錯誤", ""] + [f"- {e}" for e in summary["errors"]]
    return "\n".join(out) + "\n"


def step_summary(summary: dict, t_start: float) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        return
    so, ro, om = summary.get("radiosonde") or {}, summary.get("ro") or {}, summary["openmeteo"]
    info = summary["sources"]
    ok, bad = [], []
    if so.get("stations"):
        ok.append(f"探空：{len(so['stations'])} 站、{sum(s['n'] for s in so['stations'].values())} 次（IGRA2）")
    else:
        bad.append("探空：沒有取得資料")
    if info.get("ro_days_ok") is not None:
        ok.append(f"福衛七號：{len(info['ro_days_ok'])}/{info.get('ro_days_total')} 天、"
                  f"採用 {info.get('ro_used', 0)} 條剖面")
    ok.append(f"Open-Meteo：{om['requests']} 次請求")
    bad += summary.get("errors", [])[:20]
    used = om["weight"]
    lines = [
        "## 探空／掩星 vs 預報剖面比對", "",
        f"**本輪目標**：比對 {summary['window']['start']} – {summary['window']['end']} 的探空與福衛七號掩星剖面，"
        "和 ECMWF IFS 0.25°、GFS、ICON 提前 12／24 小時的預報剖面。", "",
        "**成功**：" + "；".join(ok), "",
        "**失敗**：" + ("；".join(bad) if bad else "無"), "",
        f"**消耗的額度**：Open-Meteo {used:.0f} 次加權呼叫（{om['requests']} 次請求）；"
        f"COSMIC-2 下載 {info.get('ro_counts', {}).get('bytes', 0) / 1e9:.2f} GB；耗時 {(time.time() - t_start) / 60:.0f} 分鐘", "",
        f"**預計剩下的額度**：此 runner IP 今日約 {10000 - used:.0f} 次（Open-Meteo 免費上限每日 10,000；"
        "與正式系統自訂的每日 8,000 分開計算）", "",
    ]
    with open(path, "a", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main() -> int:
    global LOGF
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", required=True, help="first valid day, YYYY-MM-DD (from 00 UTC)")
    ap.add_argument("--end", required=True, help="last valid day, YYYY-MM-DD (to 12 UTC)")
    ap.add_argument("--out", default="results")
    ap.add_argument("--max-ro", type=int, default=180)
    ap.add_argument("--skip-ro", action="store_true")
    ap.add_argument("--om-cap", type=float, default=7500)
    args = ap.parse_args()
    t_start = time.time()
    os.makedirs(args.out, exist_ok=True)
    LOGF = open(os.path.join(args.out, "run_log.txt"), "w", encoding="utf-8")
    LEDGER.cap = args.om_cap
    d0, d1 = date.fromisoformat(args.start), date.fromisoformat(args.end)
    t0 = datetime(d0.year, d0.month, d0.day, tzinfo=UTC)
    t1 = datetime(d1.year, d1.month, d1.day, 12, tzinfo=UTC)
    info: dict = {}
    log(f"window {t0:%Y-%m-%d %H}Z – {t1:%Y-%m-%d %H}Z")

    sondes, meta = {}, {}
    try:
        sondes, meta = load_sondes(t0, t1, info)
    except Exception as exc:                                  # noqa: BLE001
        error(f"IGRA2: {exc!r}")
    ro: list[dict] = []
    if not args.skip_ro:
        days = [d0 + timedelta(days=i) for i in range((d1 - d0).days + 1)]
        info["ro_days_total"] = len(days)
        try:
            ro = load_ro(days, args.max_ro, info)
        except Exception as exc:                              # noqa: BLE001
            error(f"COSMIC-2: {exc!r}")
    st_out, ro_out = fetch_models(sondes, meta, ro, info)

    summary: dict = {"window": {"start": t0.isoformat(), "end": t1.isoformat()}, "sources": info,
                     "definitions": {"similar": f"|dT|<={TOL_T} C and |dTd|<={TOL_TD} C",
                                     "refractivity_within": f"|dN|<={TOL_N} %", "rh_saturated": RH_SAT,
                                     "saturated_layer_base_max_m": SAT_BASE_MAX_M, "leads_h": list(LEADS),
                                     "sonde_levels": SONDE_LEVELS, "common_levels": COMMON, "native": NATIVE}}
    sonde_rows: list[dict] = []
    ro_rows: list[dict] = []
    try:
        res, sonde_rows = score_sondes(sondes, st_out)
        summary["radiosonde"] = {"stations": meta, **res}
    except Exception as exc:                                  # noqa: BLE001
        error(f"scoring radiosondes: {exc!r}")
    if ro:
        try:
            res, ro_rows = score_ro(ro, ro_out)
            summary["ro"] = res
        except Exception as exc:                              # noqa: BLE001
            error(f"scoring RO: {exc!r}")
    summary["openmeteo"] = {"requests": LEDGER.requests, "weight": round(LEDGER.weight, 1),
                            "failed": LEDGER.failed, "stopped": LEDGER.stop, "forecast_hours_used": USE_FH}
    summary["errors"] = ERRORS
    for r in sonde_rows:
        r["valid"] = datetime.fromtimestamp(r["valid"], UTC).strftime("%Y-%m-%dT%H:%MZ")
    write_csv(os.path.join(args.out, "radiosonde_levels.csv"), sonde_rows)
    write_csv(os.path.join(args.out, "ro_levels.csv"), ro_rows)
    write_csv(os.path.join(args.out, "ro_profiles.csv"),
              [{"id": p["id"], "time": p["time"].isoformat(), "lat": round(p["lat"], 3), "lon": round(p["lon"], 3),
                "perigee_lat": round(p["plat"], 3), "perigee_lon": round(p["plon"], 3),
                "lowest_km": round(p["lowest_km"], 3), "background": p["anc"], "lead_h": p.get("lead")}
               for p in ro])
    with open(os.path.join(args.out, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1, default=str)
    with open(os.path.join(args.out, "report.md"), "w", encoding="utf-8") as f:
        f.write(report_md(summary))
    step_summary(summary, t_start)
    log(f"done in {(time.time() - t_start) / 60:.1f} min; {len(ERRORS)} errors")
    return 0 if (summary.get("radiosonde") or summary.get("ro")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
