#!/usr/bin/env python3
"""Probe 2: Taiwan radiosondes inside NCEI's NWSTG monthly upper-air BUFR tarball (October 2026), and the layout of
COSMIC-2 NRT bfrPrf (BUFR refractivity) files. Writes results/probe_log.txt."""
import argparse
import os
import re
import tarfile
import tempfile
import time
from collections import Counter

import requests

ap = argparse.ArgumentParser()
ap.add_argument("--out", default="results")
args = ap.parse_args()
os.makedirs(args.out, exist_ok=True)
LOG = open(os.path.join(args.out, "probe_log.txt"), "w", encoding="utf-8")
S = requests.Session()
S.headers["User-Agent"] = "skyglow-tw sounding comparison (+https://github.com/rosh-shuin/skyglow-tw)"
TW_BLOCKS = (46, 58, 59)


def log(*a):
    s = " ".join(str(x) for x in a)
    print(s, flush=True)
    LOG.write(s + "\n")
    LOG.flush()


def keys_of(h):
    import eccodes
    out = []
    it = eccodes.codes_bufr_keys_iterator_new(h)
    while eccodes.codes_bufr_keys_iterator_next(it):
        out.append(eccodes.codes_bufr_keys_iterator_get_name(it))
    eccodes.codes_bufr_keys_iterator_delete(it)
    return out


def arr(h, k, n=12):
    import eccodes
    try:
        v = eccodes.codes_get_array(h, k)
        return f"n={len(v)} {list(v[:n])}"
    except Exception as exc:                                  # noqa: BLE001
        return repr(exc)[:80]


def decode_file(path, ids, shown, tw_seen):
    import eccodes
    n = 0
    with open(path, "rb") as fh:
        while True:
            try:
                h = eccodes.codes_bufr_new_from_file(fh)
            except Exception as exc:                          # noqa: BLE001
                log("  decode error", repr(exc)[:200])
                break
            if h is None:
                break
            n += 1
            try:
                try:
                    cat = eccodes.codes_get(h, "dataCategory")
                except Exception:                             # noqa: BLE001
                    cat = None
                if cat != 2:
                    continue
                eccodes.codes_set(h, "unpack", 1)
                try:
                    blk = eccodes.codes_get_array(h, "blockNumber")
                    stn = eccodes.codes_get_array(h, "stationNumber")
                except Exception:                             # noqa: BLE001
                    continue
                for b, s in zip(blk, stn):
                    try:
                        wmo = int(b) * 1000 + int(s)
                    except (TypeError, ValueError, OverflowError):
                        continue
                    ids[wmo] += 1
                    if int(b) in TW_BLOCKS and (wmo // 100 in (466, 467, 468, 589, 593) or int(b) == 46):
                        tw_seen[wmo] += 1
                        if shown[0] < 3:
                            shown[0] += 1
                            ks = keys_of(h)
                            log(f"  Taiwan-area message {wmo}: subsets {arr(h, 'numberOfSubsets', 3)}, "
                                f"{len(ks)} keys; names {sorted({k.split('#')[-1] for k in ks})[:150]}")
                            for k in ("year", "month", "day", "hour", "minute", "latitude", "longitude",
                                      "heightOfStationGroundAboveMeanSeaLevel", "radiosondeType",
                                      "unexpandedDescriptors"):
                                log(f"   {k}: {arr(h, k, 6)}")
                            for k in ("pressure", "nonCoordinateGeopotentialHeight", "airTemperature",
                                      "dewpointTemperature", "relativeHumidity",
                                      "extendedVerticalSoundingSignificance", "timePeriod",
                                      "latitudeDisplacement"):
                                log(f"   {k}: {arr(h, k, 14)}")
            finally:
                eccodes.codes_release(h)
    return n


def probe_nwstg(max_members=400):
    url = "https://www.ncei.noaa.gov/data/nws-global-upper-air-bufr/archive/Upperair-BUFR_d202610_c20261111.tar.gz"
    t = time.time()
    r = S.get(url, stream=True, timeout=(30, 900))
    log("NWSTG", r.status_code, r.headers.get("Content-Length"))
    r.raw.decode_content = False
    ids, tw_seen, shown = Counter(), Counter(), [0]
    nmsg = nmem = 0
    path = os.path.join(tempfile.gettempdir(), "m.bin")
    with tarfile.open(fileobj=r.raw, mode="r|gz") as tf:
        for m in tf:
            if not m.isfile():
                continue
            nmem += 1
            data = tf.extractfile(m).read()
            if nmem <= 2:
                log(f" member {m.name} {len(data)} bytes; head {data[:120]!r}")
                log(f"  ascii headers: {re.findall(rb'[A-Z]{4}[0-9]{2} [A-Z]{4} [0-9]{6}', data)[:15]}")
            with open(path, "wb") as f:
                f.write(data)
            nmsg += decode_file(path, ids, shown, tw_seen)
            if nmem >= max_members:
                break
    log(f"NWSTG: {nmem} members, {nmsg} messages, {len(ids)} stations in {time.time() - t:.0f} s; "
        f"Taiwan-area {dict(tw_seen)}")
    log(" block 46:", sorted(k for k in ids if 46000 <= k < 47000))
    log(" 589xx/593xx:", sorted(k for k in ids if 58900 <= k < 59000 or 59300 <= k < 59400))


def probe_bfrprf():
    url = "https://data.cosmic.ucar.edu/gnss-ro/cosmic2/nrt/level2/2026/288/bfrPrf_nrt_2026_288.tar.gz"
    r = S.get(url, stream=True, timeout=(30, 600))
    log("bfrPrf", r.status_code, r.headers.get("Content-Length"))
    if r.status_code != 200:
        return
    r.raw.decode_content = False
    import eccodes
    path = os.path.join(tempfile.gettempdir(), "b.bufr")
    n = 0
    with tarfile.open(fileobj=r.raw, mode="r|gz") as tf:
        for m in tf:
            if not m.isfile():
                continue
            n += 1
            data = tf.extractfile(m).read()
            if n <= 2:
                log(f" member {m.name} {len(data)} bytes head {data[:40]!r}")
                with open(path, "wb") as f:
                    f.write(data)
                with open(path, "rb") as fh:
                    h = eccodes.codes_bufr_new_from_file(fh)
                    if h is None:
                        log("  no BUFR message")
                        continue
                    eccodes.codes_set(h, "unpack", 1)
                    ks = keys_of(h)
                    log(f"  {len(ks)} keys; names {sorted({k.split('#')[-1] for k in ks})}")
                    for k in ("year", "month", "day", "hour", "minute", "second", "latitude", "longitude",
                              "height", "atmosphericRefractivity", "geopotentialHeight", "nonCoordinatePressure",
                              "airTemperature", "specificHumidity", "impactParameter", "bendingAngle",
                              "percentConfidence", "satelliteIdentifier", "earthLocalRadiusOfCurvature"):
                        log(f"   {k}: {arr(h, k, 10)}")
                    for k in ("#1#atmosphericRefractivity", "#2#atmosphericRefractivity", "#1#height",
                              "#1#latitude", "#2#latitude"):
                        log(f"   {k}: {arr(h, k, 4)}")
                    eccodes.codes_release(h)
    log(f"bfrPrf members: {n}")


for fn in (probe_bfrprf, probe_nwstg):
    try:
        fn()
    except Exception as exc:                                  # noqa: BLE001
        log(f"{fn.__name__} failed: {exc!r}")
