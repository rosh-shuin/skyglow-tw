#!/usr/bin/env python3
"""Radiosondes around Taiwan (NOAA NCEI NWSTG GTS BUFR archive) and FORMOSAT-7/COSMIC-2 radio-occultation profiles
(UCAR CDAAC near-real-time wetPf2 and bfrPrf) compared with archived runs of ECMWF IFS 0.25°, GFS and ICON
(Open-Meteo Single Runs API).

Runs on GitHub Actions (the machine that wrote it cannot reach these hosts). Writes to --out: matched CSVs,
summary.json, report.md and run_log.txt. No credentials: NWSTG BUFR (NOAA NCEI), COSMIC-2 (UCAR COSMIC Program) and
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
import io
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

import numpy as np
import requests

UTC = timezone.utc
H = 3600

MODELS = ["ecmwf_ifs025", "ncep_gfs_seamless", "dwd_icon_seamless"]
LABEL = {"ecmwf_ifs025": "ECMWF IFS 0.25°", "ncep_gfs_seamless": "GFS", "dwd_icon_seamless": "ICON",
         "jma_msm": "JMA MSM"}
ALL_LEVELS = [1000, 975, 950, 925, 900, 850, 800, 700, 600, 500, 400, 300]
# Open-Meteo's Single Runs archive keeps only the standard levels 1000/925/850/700/600/500/400/300... for every model:
# the run of 2026-12-05 got null at 975/950/900/800 hPa for GFS and ICON too, so all models use the same levels.
NATIVE = {m: [1000, 925, 850, 700, 600, 500, 400, 300] for m in MODELS}
COMMON = [1000, 925, 850, 700, 600, 500, 400, 300]
SONDE_LEVELS = [p for p in COMMON if p >= 500]          # radiosonde scores: 1000-500 hPa
LOW, MID = [1000, 925, 850], [700, 600, 500]
FEATURE_COMMON = [1000, 925, 850, 700]                   # cloud-sea features from 1000 to 700 hPa
RH_SAT = 95.0                                            # skyglow-tw config/scoring.yaml sea.saturated_rh
SAT_BASE_MAX_M = 2500.0
TOL_T, TOL_TD, TOL_N = 1.0 + 1e-6, 2.0 + 1e-6, 2.0   # +1e-6: ties at exactly 1.0 / 2.0 count as within
LEADS = (12, 24)
TW_CENTER = (23.7, 121.0)
RO_BOX = (19.0, 28.5, 116.0, 126.0)                      # lat min, lat max, lon min, lon max
HEIGHT_BINS = [(0.0, 2.0), (2.0, 5.0), (5.0, 10.0)]
NEAR_ALL = {47918: (24.34, 124.16), 59134: (24.48, 118.08), 58847: (26.08, 119.28), 59316: (23.35, 116.68),
            58665: (28.62, 121.42), 98223: (18.18, 120.53), 45004: (22.31, 114.17), 47936: (26.21, 127.69)}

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


# ------------------------------------------------------------------------------------------------ radiosondes (GTS BUFR)

# Taiwan's own soundings are not in any open archive for 2026: IGRA2 stops in 2023 for TAIBEI 58968 and HUALIAN
# 59362, and NOAA's NWSTG GTS BUFR archive for October 2026 holds no Taiwan centre or station (probe, 2026-12-05).
# So the stations within SONDE_MAX_KM of Taiwan that are in that archive stand in for them.
NWSTG = "https://www.ncei.noaa.gov/data/nws-global-upper-air-bufr/archive/"
HDR = re.compile(rb"([A-Z]{4}[0-9]{2}) ([A-Z]{4}) ([0-9]{6})")
SONDE_MAX_KM = 500.0
NEAR: dict[int, tuple[float, float]] = {}
SONDE_CENTRES = {"BABJ", "RJTD", "VHHH", "RPMM", "BCGZ", "BCLZ", "RKSL"}
NAMES = {47918: "石垣島 Ishigakijima", 59134: "廈門 Xiamen", 58847: "福州 Fuzhou", 59316: "汕頭 Shantou",
         47936: "那霸 Naha", 45004: "香港 King's Park", 98223: "Laoag", 58665: "洪家 Hongjia", 47909: "名瀨 Naze"}


def split_gts(data: bytes):
    """(bulletin header, BUFR message) pairs from a GTS file ('****nnn****' + 'TTAAii CCCC YYGGgg' + BUFR...7777)."""
    i = 0
    while True:
        j = data.find(b"BUFR", i)
        if j < 0 or j + 8 > len(data):
            return
        length = int.from_bytes(data[j + 4:j + 7], "big")
        if data[j + 7] in (2, 3, 4) and 30 < length < 20_000_000 and data[j + length - 4:j + length] == b"7777":
            m = None
            for m in HDR.finditer(data, max(0, j - 90), j):
                pass
            yield (m.group(0).decode() if m else ""), data[j:j + length]
            i = j + length
        else:
            i = j + 4


def _vals(h, key: str) -> list:
    import eccodes
    try:
        return list(eccodes.codes_get_array(h, key))
    except Exception:                                         # noqa: BLE001
        return []


def _ok(v) -> bool:
    return v is not None and abs(float(v)) < 1e90 and float(v) != 2147483647


def temp_profiles(msg: bytes, near: dict, st: Counter) -> list[dict]:
    """Soundings of the wanted stations in one BUFR TEMP message (uncompressed or compressed, any subset count)."""
    import eccodes
    h = eccodes.codes_new_from_message(msg)
    try:
        if eccodes.codes_get(h, "dataCategory") != 2:
            return []
        eccodes.codes_set(h, "unpack", 1)
        nsub = int(eccodes.codes_get(h, "numberOfSubsets"))
        comp = int(eccodes.codes_get(h, "compressedData"))
        blk, stn = _vals(h, "blockNumber"), _vals(h, "stationNumber")
        if not blk or not stn:
            return []
        if len(blk) == 1 and nsub > 1:
            blk, stn = blk * nsub, stn * nsub
        want = []
        for k in range(min(nsub, len(blk), len(stn))):
            if _ok(blk[k]) and _ok(stn[k]) and int(blk[k]) * 1000 + int(stn[k]) in near:
                want.append((k, int(blk[k]) * 1000 + int(stn[k])))
        if not want:
            return []
        out = []
        if comp == 0 or nsub == 1:
            for k, wmo in want:
                pre = f"/subsetNumber={k + 1}/" if nsub > 1 else ""
                cols = {c: _vals(h, pre + c) for c in ("pressure", "airTemperature", "dewpointTemperature",
                                                      "nonCoordinateGeopotentialHeight")}
                head = {c: (_vals(h, pre + c) or [None])[0] for c in ("year", "month", "day", "hour", "minute",
                                                                       "latitude", "longitude")}
                out.append(_assemble(wmo, head, cols, st))
        else:
            names = []
            it = eccodes.codes_bufr_keys_iterator_new(h)
            while eccodes.codes_bufr_keys_iterator_next(it):
                names.append(eccodes.codes_bufr_keys_iterator_get_name(it))
            eccodes.codes_bufr_keys_iterator_delete(it)
            n_occ = sum(1 for n in names if re.fullmatch(r"#\d+#pressure", n))
            per = {c: [] for c in ("pressure", "airTemperature", "dewpointTemperature",
                                   "nonCoordinateGeopotentialHeight")}
            for c in per:
                for i in range(1, n_occ + 1):
                    v = _vals(h, f"#{i}#{c}")
                    per[c].append(v * nsub if len(v) == 1 else v)
            for k, wmo in want:
                cols = {c: [occ[k] if k < len(occ) else None for occ in per[c]] for c in per}
                head = {}
                for c in ("year", "month", "day", "hour", "minute", "latitude", "longitude"):
                    v = _vals(h, c)
                    head[c] = (v[k] if k < len(v) else v[0]) if v else None
                out.append(_assemble(wmo, head, cols, st))
        return [o for o in out if o]
    finally:
        eccodes.codes_release(h)


def _assemble(wmo: int, head: dict, cols: dict, st: Counter) -> dict | None:
    try:
        launch = datetime(int(head["year"]), int(head["month"]), int(head["day"]), int(head["hour"]),
                          int(head["minute"]) if _ok(head.get("minute")) else 0, tzinfo=UTC)
    except (TypeError, ValueError):
        st["sonde_no_time"] += 1
        return None
    base = launch.replace(hour=0 if launch.hour < 12 else 12, minute=0)
    nominal = min((base, base + timedelta(hours=12)), key=lambda c: abs((c - launch).total_seconds()))
    if abs((nominal - launch).total_seconds()) > 3 * H:
        st["sonde_off_synoptic"] += 1
        return None
    P, T, D, Z = (cols.get(c) or [] for c in ("pressure", "airTemperature", "dewpointTemperature",
                                                "nonCoordinateGeopotentialHeight"))
    levels = []
    for i, p in enumerate(P):
        if not _ok(p) or p <= 0:
            continue
        t = T[i] if i < len(T) and _ok(T[i]) else None
        d = D[i] if i < len(D) and _ok(D[i]) else None
        z = Z[i] if i < len(Z) and _ok(Z[i]) else None
        levels.append({"p": float(p) / 100.0, "t": None if t is None else float(t) - 273.15,
                       "td": None if d is None else float(d) - 273.15, "z": None if z is None else float(z)})
    return {"wmo": wmo, "time": nominal, "launch": launch, "levels": levels,
            "lat": float(head["latitude"]) if _ok(head.get("latitude")) else None,
            "lon": float(head["longitude"]) if _ok(head.get("longitude")) else None}


def fill_heights(levels: list[dict]) -> int:
    """Fill missing geopotential heights level by level with the hypsometric equation (virtual temperature from T
    and Td), starting from the levels that report a height. levels are sorted by pressure, highest first."""
    def tv(L):
        t = L["t"] + 273.15
        if L["td"] is None:
            return t
        e = es(L["td"])
        q = 0.622 * e / max(L["p"] - 0.378 * e, 1.0)
        return t * (1 + 0.61 * q)
    filled = 0
    for order in (range(1, len(levels)), range(len(levels) - 2, -1, -1)):
        for i in order:
            j = i - 1 if order.step == 1 else i + 1
            a, b = levels[j], levels[i]
            if b["z"] is None and a["z"] is not None and a["t"] is not None and b["t"] is not None:
                b["z"] = a["z"] + 29.27 * 0.5 * (tv(a) + tv(b)) * math.log(a["p"] / b["p"])
                filled += 1
    return filled


def nwstg_month_url(year: int, month: int) -> str | None:
    r = http_get(NWSTG)
    names = sorted(set(re.findall(rf'href="(Upperair-BUFR_d{year}{month:02d}_c\d{{8}}\.tar\.gz)"', r.text)))
    return NWSTG + names[-1] if names else None


def load_sondes(t0: datetime, t1: datetime, info: dict) -> tuple[dict, dict]:
    """All soundings in [t0, t1] from NWSTG monthly BUFR tarballs for stations within SONDE_MAX_KM of Taiwan."""
    import eccodes
    st: Counter = Counter()
    raw: dict[tuple[int, datetime], dict] = {}
    pos: dict[int, tuple[float, float]] = {}
    months = sorted({(t0.year, t0.month), (t1.year, t1.month)})
    t_start = time.time()
    for y, mth in months:
        url = nwstg_month_url(y, mth)
        if not url:
            error(f"NWSTG: no archive for {y}-{mth:02d} yet")
            continue
        info.setdefault("sonde_archives", []).append(url.rsplit("/", 1)[1])
        r = http_get(url, stream=True, timeout=(30, 900))
        r.raw.decode_content = False
        src = Counting(r.raw)
        with tarfile.open(fileobj=src, mode="r|gz") as tf:
            for m in tf:
                if not m.isfile():
                    continue
                data = tf.extractfile(m).read()
                st["members"] += 1
                for hdr, msg in split_gts(data):
                    st["messages"] += 1
                    parts = hdr.split()
                    if len(parts) == 3 and (parts[1] not in SONDE_CENTRES or not parts[0].startswith("IU")):
                        continue
                    st["decoded"] += 1
                    try:
                        profs = temp_profiles(msg, NEAR, st)
                    except Exception as exc:                  # noqa: BLE001
                        st["decode_error"] += 1
                        if st["decode_error"] <= 3:
                            log(f"BUFR decode error in {m.name} {hdr}: {exc!r}")
                        continue
                    for p in profs:
                        if not t0 <= p["time"] <= t1:
                            continue
                        if p["lat"] is not None:
                            pos[p["wmo"]] = (p["lat"], p["lon"])
                        key = (p["wmo"], p["time"])
                        st["profiles"] += 1
                        cur = raw.setdefault(key, {"wmo": p["wmo"], "time": p["time"], "launch": p["launch"],
                                                   "by_p": {}, "parts": 0})
                        cur["parts"] += 1
                        for L in p["levels"]:
                            k = round(L["p"], 1)
                            old = cur["by_p"].get(k)
                            if old is None:
                                cur["by_p"][k] = dict(L)
                            else:
                                for f in ("t", "td", "z"):
                                    if old[f] is None and L[f] is not None:
                                        old[f] = L[f]
        st["bytes"] += src.n
        r.close()
    log(f"NWSTG: {st['members']} files, {st['messages']} messages, {st['decoded']} decoded, "
        f"{st['profiles']} station profiles in window, {st['bytes'] / 1e9:.2f} GB, {time.time() - t_start:.0f} s")
    sondes: dict[str, list[dict]] = defaultdict(list)
    for (wmo, ts), cur in sorted(raw.items(), key=lambda kv: kv[0][1]):
        levels = sorted(cur["by_p"].values(), key=lambda L: -L["p"])
        for L in levels:
            if L["t"] is not None and L["td"] is not None and L["td"] > L["t"]:
                L["td"] = L["t"]
            L["rh"] = rh_from_td(L["t"], L["td"]) if L["t"] is not None and L["td"] is not None else None
            L["sfc"] = False
        if sum(1 for L in levels if L["t"] is not None) < 5:
            continue
        levels = [L for L in levels if L["t"] is not None]
        st["heights_filled"] += fill_heights(levels)
        levels[0]["sfc"] = True
        sondes[str(wmo)].append({"id": str(wmo), "time": ts, "levels": levels, "psfc": levels[0]["p"],
                                 "parts": cur["parts"], "n_levels": len(levels)})
    info["sonde_counts"] = dict(st)
    meta = {}
    for sid, snds in sondes.items():
        la, lo = pos.get(int(sid), NEAR[int(sid)])
        meta[sid] = {"id": sid, "name": NAMES.get(int(sid), ""), "lat": la, "lon": lo,
                     "km_from_taiwan": round(dist_km(TW_CENTER, (la, lo))), "n": len(snds),
                     "median_levels": int(np.median([s["n_levels"] for s in snds])),
                     "first": snds[0]["time"].isoformat(), "last": snds[-1]["time"].isoformat()}
        ex = snds[len(snds) // 2]
        show = [L for L in ex["levels"] if round(L["p"]) in (1000, 925, 850, 700, 500)]
        log(f"  {sid} {meta[sid]['name']} {meta[sid]['km_from_taiwan']} km: {len(snds)} soundings, median "
            f"{meta[sid]['median_levels']} levels; {ex['time']:%m-%d %HZ}: " + ", ".join(
                f"{L['p']:.0f}hPa z={L['z']} T={None if L['t'] is None else round(L['t'], 1)} "
                f"Td={None if L['td'] is None else round(L['td'], 1)}" for L in show))
    return dict(sondes), meta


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


# ------------------------------------------------------------------------------------------------ CWA skew-T charts

# Taiwan's own soundings: the CWA climate portal (climate.cwa.gov.tw/SkewTDiagram, from 2024-09-08) publishes only
# skew-T GIF charts, so T and Td are read off the chart. Geometry measured on SKW___000_26120500_46692.gif
# (950 x 950): isobars at y = 831.0 - 330.8 ln(1000/p) (100..1000 hPa rows 69..831 all within 0.6 px), isotherms at
# 45 degrees, 9.917 px per C with T = -20 C at x = 156 on the bottom frame (y = 862; the 5 C yellow/white band edges
# fall within 1 px of it), dry adiabats every 10 C of potential temperature drawn in the same blue as the T curve,
# Td in red. Each chart prints K index and Total Totals, which are recomputed from the digitised 850/700/500 hPa
# values as a check (that chart: K 16.4 vs printed 16.7, TT 39.3 vs 39.6).
CWA_SKEWT = "https://climate.cwa.gov.tw/archive/SkewT/{ym}/SKW___000_{ymdh}_{sid}.gif"
CWA_STATIONS = {"46692": ("臺北（板橋）", 24.9993, 121.4338), "46699": ("花蓮", 23.9770, 121.6050),
                "46695": ("彭佳嶼", 25.6280, 122.0797)}
CH_Y1000, CH_YSCALE = 831.0, 330.8
CH_X0, CH_YB, CH_CPX, CH_SKEW = 156.0, 862.0, 9.917, 1.0
CH_LEFT, CH_RIGHT, CH_TOP, CH_BOTTOM = 157, 750, 70, 860
CH_BOX = (548, 0, 760, 300)                 # printed index box (x0, y0, x1, y1), ignored when tracing
CH_LEVELS = [1000, 925, 850, 700, 600, 500, 400, 300]
CH_STATIC_BLUE = [(284, 299, 532, 547), (463, 477, 378, 392), (621, 635, 230, 244)]   # fixed pure-blue marks on every chart


def ch_y(p: float) -> float:
    return CH_Y1000 - CH_YSCALE * math.log(1000.0 / p)


def ch_p(y: float) -> float:
    return 1000.0 * math.exp((y - CH_Y1000) / CH_YSCALE)


def ch_t(x: float, y: float) -> float:
    return -20.0 + (x - CH_X0 - CH_SKEW * (CH_YB - y)) / CH_CPX


def ch_x(t: float, y: float) -> float:
    return CH_X0 + CH_CPX * (t + 20.0) + CH_SKEW * (CH_YB - y)


def _row_runs(row: np.ndarray) -> list[tuple[int, int]]:
    xs = np.flatnonzero(row)
    if xs.size == 0:
        return []
    cut = np.flatnonzero(np.diff(xs) > 1)
    return list(zip(np.r_[xs[0], xs[cut + 1]].tolist(), np.r_[xs[cut], xs[-1]].tolist()))


def _merged_runs(row: np.ndarray, gap: int = 2) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for a, b in _row_runs(row):
        if out and a - out[-1][1] - 1 <= gap:
            out[-1] = (out[-1][0], b)
        else:
            out.append((a, b))
    return out


def _td_at_level(red: np.ndarray, tmask: np.ndarray, p: float) -> tuple[float | None, float | None]:
    """Td at pressure p straight from the red pixels: red is used for nothing but the Td curve, so every red run on
    the level's row belongs to it (several runs or a long one = a nearly flat stretch, reported as uncertainty).
    Where no red is near the level the curve is either hidden under the T line (saturated: Td = T) or missing."""
    y = ch_y(p)
    yr = int(round(y))
    for r in (yr, yr - 1, yr + 1):
        runs = _merged_runs(red[r])
        if runs:
            a, b = runs[0][0], runs[-1][1]
            if a <= CH_LEFT + 1:
                return None, None                             # runs into the left frame: too dry to read
            return ch_t((a + b) / 2, y), (b - a) / 2 / CH_CPX
    rb = next((r for r in range(yr + 2, min(CH_BOTTOM, yr + 120) + 1) if _merged_runs(red[r])), None)
    ra = next((r for r in range(yr - 2, max(CH_TOP, yr - 120) - 1, -1) if _merged_runs(red[r])), None)
    if rb is None or ra is None:
        return None, None
    xb = float(np.mean(_merged_runs(red[rb])[0]))
    xa = float(np.mean(_merged_runs(red[ra])[-1]))
    tb, ta = _t_row(tmask, rb), _t_row(tmask, ra)
    t_here = _t_at_level(tmask, red, p)[0]
    if tb is not None and ta is not None and t_here is not None and abs(xb - tb) <= 8 and abs(xa - ta) <= 8:
        return t_here, 0.2                                    # red hidden under the T line: saturated
    if rb - ra > 16:
        return None, None
    f = (rb - y) / (rb - ra)
    return ch_t(xb + f * (xa - xb), y), abs(xa - xb) / 2 / CH_CPX


def _long_components(mask: np.ndarray, min_rows: int, radius: int = 3) -> np.ndarray:
    """Keep the pixel groups (pixels within `radius` px count as connected: the T line's pure-colour core is broken
    every few rows where other lines cross it) that span at least min_rows rows, dropping strays."""
    ys, xs = np.nonzero(mask)
    pts = set(zip(ys.tolist(), xs.tolist()))
    seen: set = set()
    keep = np.zeros_like(mask)
    offsets = [(dy, dx) for dy in range(-radius, radius + 1) for dx in range(-radius, radius + 1) if dy or dx]
    for p in list(pts):
        if p in seen:
            continue
        seen.add(p)
        stack, members = [p], []
        while stack:
            y, x = stack.pop()
            members.append((y, x))
            for dy, dx in offsets:
                q = (y + dy, x + dx)
                if q in pts and q not in seen:
                    seen.add(q)
                    stack.append(q)
        rows = [y for y, _ in members]
        if max(rows) - min(rows) + 1 >= min_rows:
            for y, x in members:
                keep[y, x] = True
    return keep


def _t_row(tmask: np.ndarray, y: int) -> float | None:
    """x of the T line on row y: the run there, or with several runs the one nearest the line's run on nearby rows."""
    runs = _merged_runs(tmask[y])
    if not runs:
        return None
    if len(runs) == 1:
        return (runs[0][0] + runs[0][1]) / 2
    ref = [(_merged_runs(tmask[r])[0][0] + _merged_runs(tmask[r])[0][1]) / 2
           for r in range(y - 6, y + 7) if r != y and 0 <= r < tmask.shape[0] and len(_merged_runs(tmask[r])) == 1]
    if not ref:
        return None
    m = float(np.median(ref))
    a, b = min(runs, key=lambda r: abs((r[0] + r[1]) / 2 - m))
    return (a + b) / 2


def _saturated_x(tmask: np.ndarray, red: np.ndarray, yr: int) -> float | None:
    """Where the T line is missing on row yr but the Td line is there and touches the T line at both ends of the
    gap, the T line lies hidden under the Td line (saturated layer): return the Td line's x on that row."""
    runs = _merged_runs(red[yr])
    if not runs:
        return None
    rb = next((r for r in range(yr + 1, min(CH_BOTTOM, yr + 120) + 1) if _t_row(tmask, r) is not None), None)
    ra = next((r for r in range(yr - 1, max(CH_TOP, yr - 120) - 1, -1) if _t_row(tmask, r) is not None), None)
    if rb is None or ra is None:
        return None
    for r in (rb, ra):
        xt = _t_row(tmask, r)
        red_r = [run for rr in (r - 1, r, r + 1) for run in _merged_runs(red[min(CH_BOTTOM, max(CH_TOP, rr))])]
        # the two lines (about 3 px wide each) touch: T's centre within 5 px of the nearest edge of a Td run
        if not red_r or min(max(0.0, a - xt, xt - b) for a, b in red_r) > 5:
            return None
    return (runs[-1][0] + runs[-1][1]) / 2


def _t_at_level(tmask: np.ndarray, red: np.ndarray, p: float) -> tuple[float | None, float | None]:
    y = ch_y(p)
    yr = int(round(y))
    for r in (yr, yr - 1, yr + 1):
        x = _t_row(tmask, r)
        if x is not None:
            return ch_t(x, y), 0.15
    for r in (yr, yr - 1, yr + 1):
        xs = _saturated_x(tmask, red, r)
        if xs is not None:
            return ch_t(xs, y), 0.3
    below = next(((r, x) for r in range(yr + 2, yr + 9) if (x := _t_row(tmask, r)) is not None), None)
    above = next(((r, x) for r in range(yr - 2, yr - 9, -1) if (x := _t_row(tmask, r)) is not None), None)
    if below is None or above is None:
        return None, None
    f = (below[0] - y) / (below[0] - above[0])
    return ch_t(below[1] + f * (above[1] - below[1]), y), abs(above[1] - below[1]) / 2 / CH_CPX


def digitize_skewt(rgb: np.ndarray) -> dict:
    """T and Td (C) at CH_LEVELS from a CWA skew-T chart, with each value's half-width uncertainty (C)."""
    R, G, B = (rgb[..., i].astype(np.int16) for i in range(3))
    area = np.zeros(R.shape, dtype=bool)
    area[CH_TOP:CH_BOTTOM + 1, CH_LEFT:CH_RIGHT + 1] = True
    area[CH_BOX[1]:CH_BOX[3], CH_BOX[0]:CH_BOX[2]] = False
    # line cores only: T is drawn in pure (2, 2, 254) and Td in (255, 0, 0); dry adiabats and the CAPE/CIN hatching are
    # lighter blues, so they drop out here. Isolated core-coloured pixels (where a thin line happens to hit the pure
    # colour) are removed by requiring a neighbour in the row above or below, and short pieces by requiring each
    # connected piece of the T line to span 13 rows.
    red = (R >= 240) & (G <= 30) & (B <= 30) & area
    blue = (R <= 5) & (G <= 5) & (B >= 245) & area
    nb = np.zeros_like(blue)
    for dx in (-1, 0, 1):
        nb[1:, :] |= np.roll(blue, dx, axis=1)[:-1, :]
        nb[:-1, :] |= np.roll(blue, dx, axis=1)[1:, :]
    blue &= nb
    out: dict = {"ok": False}
    for y0, y1, x0, x1 in CH_STATIC_BLUE:
        blue[y0:y1 + 1, x0:x1 + 1] = False
    tmask = _long_components(blue, 13)
    rows_t = np.flatnonzero(tmask.any(axis=1))
    if rows_t.size == 0:
        out["why"] = "no T line"
        return out
    y_sfc = int(rows_t.max())
    if y_sfc < ch_y(1050) - 60:
        out["why"] = "T line does not reach the surface"
        return out
    y_red = next((y for y in range(CH_BOTTOM, CH_BOTTOM - 80, -1) if red[y].any()), None)
    x_sfc = _t_row(tmask, y_sfc)
    out.update({"ok": True, "p_sfc_T": round(ch_p(y_sfc), 1),
                "T_sfc": None if x_sfc is None else round(ch_t(x_sfc, y_sfc), 2),
                "Td_sfc": None if y_red is None else round(ch_t(float(np.mean(_merged_runs(red[y_red])[0])), y_red), 2),
                "t_top_p": round(ch_p(int(rows_t.min())), 1), "levels": {}})
    for p in CH_LEVELS:
        if ch_y(p) > y_sfc + 1:
            continue                                          # below the surface
        t, ut = _t_at_level(tmask, red, p)
        td, utd = _td_at_level(red, tmask, p)
        if t is not None and td is not None and td > t + 0.3:
            td = t                                            # curves touching: saturated
        out["levels"][p] = {"t": t, "td": td, "u_t": ut, "u_td": utd}
    return out


def ocr_indices(rgb: np.ndarray) -> dict:
    """K index and Total Totals printed in the chart's box ('K. INDX.= 16.7  TOTAL.= 39.6', 5th line), read with
    tesseract when it is installed. Used only to report how closely the digitised values reproduce them."""
    import shutil
    import subprocess
    import tempfile
    from PIL import Image
    if not shutil.which("tesseract"):
        return {}
    out: dict = {}
    with tempfile.TemporaryDirectory() as tmp:
        for top in (138, 136, 140):
            crop = rgb[top:top + 17, 551:751].astype(float).mean(axis=2).astype(np.uint8)
            im = Image.fromarray(crop).resize((crop.shape[1] * 4, crop.shape[0] * 4), Image.LANCZOS)
            im = im.point(lambda v: 0 if v < 150 else 255)
            canvas = Image.new("L", (im.width + 40, im.height + 40), 255)
            canvas.paste(im, (20, 20))
            path = os.path.join(tmp, "line.png")
            canvas.save(path)
            try:
                txt = subprocess.run(["tesseract", path, "stdout", "--psm", "7", "-c",
                                      "tessedit_char_whitelist=0123456789.-=KINDXTOAL "],
                                     capture_output=True, text=True, timeout=60).stdout.strip()
            except Exception:                                 # noqa: BLE001
                continue
            nums = re.findall(r"-?\d{1,3}\.\d", txt)
            if "TOTAL" in txt.upper() and len(nums) >= 2:
                return {"text": txt, "K": float(nums[0]), "TT": float(nums[1])}
            out.setdefault("text", txt)
        # other box layouts (46695 prints LFC, EL, CAPE and CIN too): read the whole box, take the TOTAL line
        crop = rgb[70:300, 551:751].astype(float).mean(axis=2).astype(np.uint8)
        im = Image.fromarray(crop).resize((crop.shape[1] * 4, crop.shape[0] * 4), Image.LANCZOS)
        im = im.point(lambda v: 0 if v < 150 else 255)
        canvas = Image.new("L", (im.width + 40, im.height + 40), 255)
        canvas.paste(im, (20, 20))
        path = os.path.join(tmp, "box.png")
        canvas.save(path)
        try:
            txt = subprocess.run(["tesseract", path, "stdout", "--psm", "6", "-c",
                                  "tessedit_char_whitelist=0123456789.-=KINDXTOAL "],
                                 capture_output=True, text=True, timeout=60).stdout
        except Exception:                                     # noqa: BLE001
            return out
        for line in txt.splitlines():
            nums = re.findall(r"-?\d{1,3}\.\d", line)
            if "TOTAL" in line.upper() and len(nums) >= 2:
                return {"text": line.strip(), "K": float(nums[0]), "TT": float(nums[1])}
    return out


def load_sondes_cwa(t0: datetime, t1: datetime, info: dict) -> tuple[dict, dict]:
    from PIL import Image
    st: Counter = Counter()
    sondes: dict[str, list[dict]] = defaultdict(list)
    qc_rows: list[dict] = []
    t = t0
    times = []
    while t <= t1:
        times.append(t)
        t += timedelta(hours=12)
    t_start = time.time()
    for sid in CWA_STATIONS:
        for ts in times:
            url = CWA_SKEWT.format(ym=f"{ts:%Y%m}", ymdh=f"{ts:%y%m%d%H}", sid=sid)
            try:
                r = http_get(url, timeout=(20, 60))
            except RuntimeError as exc:
                st["fetch_error"] += 1
                if st["fetch_error"] <= 3:
                    log(str(exc))
                continue
            if r.status_code != 200 or not r.content.startswith(b"GIF"):
                st[f"missing_{r.status_code}"] += 1
                continue
            st["charts"] += 1
            st["bytes"] += len(r.content)
            rgb = np.asarray(Image.open(io.BytesIO(r.content)).convert("RGB"))
            if rgb.shape[:2] != (950, 950):
                st["unexpected_size"] += 1
                continue
            dig = digitize_skewt(rgb)
            ocr = ocr_indices(rgb)
            row = {"station": sid, "valid": f"{ts:%Y-%m-%dT%HZ}", "ok": dig.get("ok"), "why": dig.get("why", ""),
                   "T_sfc": dig.get("T_sfc"), "Td_sfc": dig.get("Td_sfc"), "p_sfc": dig.get("p_sfc_T"),
                   "K_printed": ocr.get("K"), "TT_printed": ocr.get("TT"), "K_digit": None, "TT_digit": None,
                   "check": "no OCR"}
            lv = dig.get("levels") or {}
            if dig.get("ok"):
                # the check uses exactly what the scoring uses: readings with a half-width above 1 C are dropped
                g = {p: dict(lv.get(p) or {}) for p in (850, 700, 500)}
                for v in g.values():
                    if (v.get("u_t") or 0) > 1.0:
                        v["t"] = None
                    if (v.get("u_td") or 0) > 1.0:
                        v["td"] = None
                if all(g[p].get("t") is not None for p in g) and g[850].get("td") is not None \
                        and g[700].get("td") is not None:
                    k = (g[850]["t"] - g[500]["t"]) + g[850]["td"] - (g[700]["t"] - g[700]["td"])
                    tt = g[850]["t"] + g[850]["td"] - 2 * g[500]["t"]
                    row["K_digit"], row["TT_digit"] = round(k, 2), round(tt, 2)
                    if ocr.get("K") is not None and ocr.get("TT") is not None and -40 <= ocr["K"] <= 60 \
                            and 0 <= ocr["TT"] <= 75:
                        row["check"] = "within 1 C" if max(abs(k - ocr["K"]), abs(tt - ocr["TT"])) <= 1.0 \
                            else "differs"
            for p in CH_LEVELS:
                v = lv.get(p) or {}
                row[f"T{p}"] = None if v.get("t") is None else round(v["t"], 2)
                row[f"Td{p}"] = None if v.get("td") is None else round(v["td"], 2)
                row[f"uT{p}"] = None if v.get("u_t") is None else round(v["u_t"], 2)
                row[f"uTd{p}"] = None if v.get("u_td") is None else round(v["u_td"], 2)
            st[f"check_{row['check']}"] += 1
            st[f"shown_{sid}"] += 1
            if st[f"shown_{sid}"] <= 2 or (row["check"] == "differs" and st["shown_differs"] < 12):
                st["shown_differs"] += row["check"] == "differs"
                log(f"  {sid} {ts:%m-%d %HZ}: surface T {dig.get('T_sfc')} Td {dig.get('Td_sfc')} at "
                    f"{dig.get('p_sfc_T')} hPa; " + ", ".join(
                        f"{p}: {None if v['t'] is None else round(v['t'], 1)}/"
                        f"{None if v['td'] is None else round(v['td'], 1)}" for p, v in lv.items())
                    + f"; K {row['K_digit']} vs printed {ocr.get('K')}, TT {row['TT_digit']} vs {ocr.get('TT')}; "
                    f"OCR '{ocr.get('text', '')[:160]}'")
            qc_rows.append(row)
            if not dig.get("ok"):
                continue
            levels = []
            for p, v in sorted(lv.items(), key=lambda kv: -kv[0]):
                if v["t"] is None or (v["u_t"] or 0) > 1.0:
                    st["level_T_ambiguous"] += v["t"] is not None
                    continue
                td = v["td"]
                if td is not None and (v["u_td"] or 0) > 1.0:
                    td = None                                 # nearly flat stretch of the Td line at this level
                    st["level_Td_ambiguous"] += 1
                levels.append({"p": float(p), "t": v["t"], "td": td, "z": None, "sfc": False,
                               "rh": rh_from_td(v["t"], td) if td is not None else None})
            if len(levels) >= 4:
                sondes[sid].append({"id": sid, "time": ts, "levels": levels, "psfc": dig.get("p_sfc_T"),
                                    "n_levels": len(levels)})
            time.sleep(0.3)
    info["cwa_counts"] = dict(st)
    info["cwa_qc"] = qc_rows
    log(f"CWA skew-T: {st['charts']} charts ({st['bytes'] / 1e6:.1f} MB) in {time.time() - t_start:.0f} s; "
        f"checks {dict((k, v) for k, v in st.items() if k.startswith('check_'))}; missing "
        f"{dict((k, v) for k, v in st.items() if k.startswith('missing_'))}")
    meta = {}
    for sid, snds in sondes.items():
        name, la, lo = CWA_STATIONS[sid]
        meta[sid] = {"id": sid, "name": name, "lat": la, "lon": lo, "n": len(snds),
                     "first": snds[0]["time"].isoformat(), "last": snds[-1]["time"].isoformat()}
    return dict(sondes), meta


# ------------------------------------------------------------------------------------------------ COSMIC-2 RO

C2_DIR = "https://data.cosmic.ucar.edu/gnss-ro/cosmic2/nrt/level2/{y}/{doy:03d}/"
OCC_ID = re.compile(r"(C2E\d\.\d{4}\.\d{3}\.\d{2}\.\d{2}\.[A-Z]\d{2})")
MISSING = 1e90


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


def _gfloat(ds, name):
    """CDAAC 1D-Var files keep numbers as text such as '24.321, Nominal latitude (degrees North)'."""
    v = _gattr(ds, name)
    if v is None:
        return None
    try:
        return float(str(v).split(",")[0])
    except ValueError:
        return None


def _arr(ds, name):
    if name not in ds.variables:
        return None
    a = np.asarray(np.ma.filled(ds.variables[name][:].astype(float), np.nan), dtype=float).ravel()
    a[a <= -998.0] = np.nan
    return a


def read_wetpf2(ds, member: str, st: Counter) -> dict | None:
    lat, lon = _gfloat(ds, "lat"), _gfloat(ds, "lon")
    if lat is None or lon is None:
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
    m = OCC_ID.search(member) or OCC_ID.search(str(_gattr(ds, "fileStamp") or ""))
    if not m:
        st["no_id"] += 1
        return None
    t = None
    d = str(_gattr(ds, "date") or "")
    try:
        t = datetime.strptime(d[:19], "%Y-%m-%d_%H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        y, doy, hh, mm = (int(x) for x in m.group(1).split(".")[1:5])
        t = datetime(y, 1, 1, tzinfo=UTC) + timedelta(days=doy - 1, hours=hh, minutes=mm)
    z = _arr(ds, "MSL_alt")
    pres, temp, vp, ref = _arr(ds, "Pres"), _arr(ds, "Temp"), _arr(ds, "Vp"), _arr(ds, "ref")
    plat, plon = _arr(ds, "lat"), _arr(ds, "lon")
    if z is None or pres is None or temp is None:
        st["no_vars"] += 1
        return None
    sel = np.isfinite(z) & (z >= -0.5) & (z <= 12.0)
    good = sel & np.isfinite(temp) & np.isfinite(pres)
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

    fgs = str(_gattr(ds, "fgsPrf") or "")
    st["kept"] += 1
    return {"id": m.group(1), "time": t, "lat": mlat, "lon": mlon, "plat": lat, "plon": lon,
            "z": z[sel], "p": cut(pres), "t": cut(temp), "vp": cut(vp), "ref": cut(ref),
            "lowest_km": float(np.min(z[good])), "terrain_km": _gfloat(ds, "terrain_height"),
            "anc": {"echPrf": "ECMWF", "avnPrf": "GFS"}.get(fgs[:6], fgs[:6] or "?"),
            "n_obs_z": None, "n_obs": None}


def _stream_tar(url: str, st: Counter, key: str):
    r = http_get(url, stream=True, timeout=(30, 600))
    if r.status_code != 200:
        r.close()
        raise RuntimeError(f"HTTP {r.status_code} for {url}")
    r.raw.decode_content = False
    src = Counting(r.raw)
    try:
        with tarfile.open(fileobj=src, mode="r|gz") as tf:
            for m in tf:
                if m.isfile():
                    f = tf.extractfile(m)
                    if f is not None:
                        yield m.name, f
    finally:
        r.close()
        st[key] += src.n


def ro_day(day: date, st: Counter) -> list[dict]:
    import netCDF4
    base = C2_DIR.format(y=day.year, doy=day.timetuple().tm_yday)
    tag = f"{day.year}_{day.timetuple().tm_yday:03d}"
    out: dict[str, dict] = {}
    for name, f in _stream_tar(f"{base}wetPf2_nrt_{tag}.tar.gz", st, "bytes_wetPf2"):
        if "wetPf2" not in os.path.basename(name):
            continue
        st["members"] += 1
        blob = f.read()
        try:
            ds = netCDF4.Dataset("wetPf2", mode="r", memory=blob)
        except Exception as exc:                              # noqa: BLE001
            st["open_error"] += 1
            if st["open_error"] <= 3:
                log(f"cannot open {name} ({len(blob)} bytes, {blob[:4]!r}): {exc!r}")
            continue
        try:
            prof = read_wetpf2(ds, name, st)
        finally:
            ds.close()
        if prof:
            out[prof["id"]] = prof
    if not out:
        return []
    # observed refractivity (Abel inversion, as sent to weather centres in BUFR), only for the profiles kept above
    for name, f in _stream_tar(f"{base}bfrPrf_nrt_{tag}.tar.gz", st, "bytes_bfrPrf"):
        m = OCC_ID.search(os.path.basename(name))
        if not m or m.group(1) not in out:
            continue
        try:
            z, n = read_bfrprf(f.read())
        except Exception as exc:                              # noqa: BLE001
            st["bufr_error"] += 1
            if st["bufr_error"] <= 3:
                log(f"cannot decode {name}: {exc!r}")
            continue
        if len(z) >= 10:
            out[m.group(1)]["n_obs_z"], out[m.group(1)]["n_obs"] = z, n
            st["with_bufr_N"] += 1
    return list(out.values())


def read_bfrprf(blob: bytes) -> tuple[np.ndarray, np.ndarray]:
    """Heights (km) and refractivity (N) from a CDAAC radio-occultation BUFR message (WMO template 3 10 026):
    'height' has one value per level and 'atmosphericRefractivity' two (value, then its error)."""
    import eccodes
    j = blob.find(b"BUFR")
    h = eccodes.codes_new_from_message(blob[j:])
    try:
        eccodes.codes_set(h, "unpack", 1)
        hz = np.asarray(eccodes.codes_get_array(h, "height"), dtype=float)
        rn = np.asarray(eccodes.codes_get_array(h, "atmosphericRefractivity"), dtype=float)
    finally:
        eccodes.codes_release(h)
    if len(rn) != 2 * len(hz):
        raise ValueError(f"{len(hz)} heights but {len(rn)} refractivity values")
    n = rn[0::2]
    ok = (np.abs(hz) < 1e6) & (hz > -1000) & (np.abs(n) < MISSING) & (n > 0)
    z, n = hz[ok] / 1000.0, n[ok]
    k = np.argsort(z)
    return z[k], n[k]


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
            log(f"COSMIC-2 {day}: {len(got)} profiles in box ({time.time() - t_start:.0f} s, "
                f"{(st['bytes_wetPf2'] + st['bytes_bfrPrf']) / 1e9:.2f} GB so far, {st['members']} members, "
                f"{st['with_bufr_N']} with BUFR refractivity so far)")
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
    # is wetPf2 'ref' the analysis (consistent with its own T, P, e) or the observation? and how far from BUFR N?
    d_self, d_bufr = [], []
    for p in chosen:
        ok = np.isfinite(p["ref"]) & np.isfinite(p["t"]) & np.isfinite(p["p"]) & np.isfinite(p["vp"]) & (p["z"] < 10)
        if ok.any():
            tk = p["t"][ok] + 273.15
            calc = 77.6 * p["p"][ok] / tk + 3.73e5 * p["vp"][ok] / tk ** 2
            d_self.append(float(np.median(np.abs(calc - p["ref"][ok]) / p["ref"][ok] * 100)))
        if p["n_obs"] is not None:
            for zk, rv in zip(p["z"][ok], p["ref"][ok]):
                nb = ro_n_at(p, float(zk))
                if nb is not None and zk < 10:
                    d_bufr.append((rv - nb) / nb * 100)
    info["ro_ref_vs_own_TPe_median_abs_pct"] = r3(np.median(d_self)) if d_self else None
    info["ro_ref_minus_bufrN_pct"] = {"median": r3(np.median(d_bufr)), "p90_abs": r3(np.percentile(np.abs(d_bufr), 90)),
                                      "n": len(d_bufr)} if d_bufr else None
    info["ro_with_bufr_N"] = sum(1 for p in chosen if p["n_obs"] is not None)
    log(f"  wetPf2 ref vs its own T/P/e: median |diff| {info['ro_ref_vs_own_TPe_median_abs_pct']} %; "
        f"wetPf2 ref minus BUFR N: {info['ro_ref_minus_bufrN_pct']}")
    if chosen:
        ex = chosen[0]
        k = np.argsort(ex["z"])
        sample = [(round(float(ex["z"][i]), 2), round(float(ex["p"][i]), 1), round(float(ex["t"][i]), 1),
                   ro_n_at(ex, float(ex["z"][i]))) for i in k[:: max(1, len(k) // 6)]]
        log(f"  example {ex['id']} {ex['time']:%Y-%m-%d %H:%M} ({ex['lat']:.2f},{ex['lon']:.2f}) "
            f"lowest {ex['lowest_km']:.2f} km, background {ex['anc']}; (z km, P, T, N_bufr): {sample}")
    return chosen


def ro_n_at(prof: dict, zkm: float) -> float | None:
    if prof.get("n_obs") is None:
        return None
    z, n = prof["n_obs_z"], prof["n_obs"]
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
    if z1 - z0 > 0.6:
        return None
    f = 0.0 if z1 == z0 else (zkm - z0) / (z1 - z0)
    return float(math.exp(math.log(n[j - 1]) + f * (math.log(n[j]) - math.log(n[j - 1]))))


def ro_z_at_p(prof: dict, p: float) -> float | None:
    P, Z = prof["p"], prof["z"]
    ok = np.isfinite(P) & (P > 0) & np.isfinite(Z)
    if ok.sum() < 2:
        return None
    lp, z = np.log(P[ok]), Z[ok]
    k = np.argsort(lp)
    lp, z = lp[k], z[k]
    x = math.log(p)
    if x < lp[0] or x > lp[-1]:
        return None
    return float(np.interp(x, lp, z))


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
                        if all(v is None for v in (items[0]["data"].get(f"temperature_{levels[0]}hPa") or [None])):
                            info.setdefault("om_empty_runs", {}).setdefault(model, []).append(f"{run:%m-%d %H}Z")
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
    zmod: dict = defaultdict(list)
    for (sid, v, lead, model), prof in st_out.items():
        for p, m in prof.items():
            zmod[(sid, v, p)].append(m["z"])
    for k, o in obs_cache.items():
        if o and o.get("z") is None and zmod.get(k):
            o["z"] = float(np.mean(zmod[k]))                  # chart soundings carry no heights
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
        for tag in ("common",):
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
                zp = ro_z_at_p(prof, p)
                observed = (prof.get("n_obs") is not None and zp is not None
                            and zp >= float(prof["n_obs_z"][0]))
                rows.append({"id": prof["id"], "time": prof["time"].isoformat(), "lead": prof["lead"],
                             "lat": round(prof["lat"], 3), "lon": round(prof["lon"], 3), "model": m, "p": p,
                             "z_km": round(zkm, 3), "N_obs": n_obs, "N_model": refractivity(p, x["t"], x["rh"]),
                             "T_ro": None if tp is None else tp["t"], "Td_ro": None if tp is None else tp["td"],
                             "Tm": x["t"], "Tdm": x["td"], "RHm": x["rh"], "observed_level": observed})
    res: dict = {"n_profiles": len(ro),
                 "lowest_km_quantiles": [round(float(q), 2) for q in np.percentile([p["lowest_km"] for p in ro],
                                                                                   [10, 25, 50, 75, 90])]
                 if ro else None,
                 "lowest_bufr_km_quantiles": [round(float(q), 2) for q in np.percentile(
                     [float(p["n_obs_z"][0]) for p in ro if p["n_obs"] is not None], [10, 25, 50, 75, 90])]
                 if any(p["n_obs"] is not None for p in ro) else None,
                 "background": dict(Counter(p["anc"] for p in ro)),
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
    # wetPf2 temperature / dew point: 1D-Var retrieval whose first guess is ECMWF (fgsPrf = echPrf). Below the lowest
    # observed refractivity it is the first guess itself, so the headline uses observed levels only.
    for tag, only_obs in (("wetpf2_skewt", True), ("wetpf2_skewt_all_levels", False)):
        by2: dict = defaultdict(dict)
        for r in rows:
            if (r["T_ro"] is not None and r["Td_ro"] is not None and r["p"] in COMMON and r["p"] >= 500
                    and (r["observed_level"] or not only_obs)):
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
        res[tag] = W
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
        src_txt = ("氣象署探空斜溫圖判讀" if info.get("sonde_source") == "cwa"
                   else "NOAA NWSTG GTS BUFR，台灣周邊 500 km 內測站")
        ok.append(f"探空：{len(so['stations'])} 站、{sum(s['n'] for s in so['stations'].values())} 次（{src_txt}）")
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
        f"COSMIC-2 下載 {(info.get('ro_counts', {}).get('bytes_wetPf2', 0) + info.get('ro_counts', {}).get('bytes_bfrPrf', 0)) / 1e9:.2f} GB；耗時 {(time.time() - t_start) / 60:.0f} 分鐘", "",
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
    ap.add_argument("--sondes", choices=("nwstg", "cwa"), default="nwstg",
                    help="nwstg: GTS BUFR stations near Taiwan; cwa: Taiwan's own soundings read off CWA skew-T charts")
    ap.add_argument("--models", default=",".join(MODELS),
                    help="Open-Meteo model ids, comma separated; all of them are scored on the same soundings and levels")
    args = ap.parse_args()
    MODELS[:] = [m.strip() for m in args.models.split(",") if m.strip()]   # in place: every function reads this list
    for m in MODELS:
        NATIVE.setdefault(m, [1000, 925, 850, 700, 600, 500, 400, 300])
        LABEL.setdefault(m, m)
    t_start = time.time()
    os.makedirs(args.out, exist_ok=True)
    NEAR.update({k: v for k, v in NEAR_ALL.items() if dist_km(TW_CENTER, v) <= SONDE_MAX_KM})
    LOGF = open(os.path.join(args.out, "run_log.txt"), "w", encoding="utf-8")
    LEDGER.cap = args.om_cap
    d0, d1 = date.fromisoformat(args.start), date.fromisoformat(args.end)
    t0 = datetime(d0.year, d0.month, d0.day, tzinfo=UTC)
    t1 = datetime(d1.year, d1.month, d1.day, 12, tzinfo=UTC)
    info: dict = {}
    log(f"window {t0:%Y-%m-%d %H}Z – {t1:%Y-%m-%d %H}Z")

    sondes, meta = {}, {}
    info["sonde_source"] = args.sondes
    try:
        sondes, meta = (load_sondes_cwa if args.sondes == "cwa" else load_sondes)(t0, t1, info)
    except Exception as exc:                                  # noqa: BLE001
        error(f"radiosondes: {exc!r}")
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
    write_csv(os.path.join(args.out, "cwa_chart_qc.csv"), info.pop("cwa_qc", []))
    with open(os.path.join(args.out, "summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1, default=str)
    with open(os.path.join(args.out, "report.md"), "w", encoding="utf-8") as f:
        f.write(report_md(summary))
    step_summary(summary, t_start)
    log(f"done in {(time.time() - t_start) / 60:.1f} min; {len(ERRORS)} errors")
    return 0 if (summary.get("radiosonde") or summary.get("ro")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
