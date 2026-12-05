#!/usr/bin/env python3
"""Probe 3: are Taiwan radiosondes in NCEI's NWSTG upper-air BUFR archive (October 2026)? Counts GTS bulletin
headers by originating centre for the whole month, decodes every message of 15 October, and decodes every bulletin
from a Taiwan centre (CCCC starting with RC) or carrying a Taiwan WMO id. Writes results/probe_log.txt."""
import argparse
import os
import re
import tarfile
import time
from collections import Counter, defaultdict

import requests

ap = argparse.ArgumentParser()
ap.add_argument("--out", default="results")
args = ap.parse_args()
os.makedirs(args.out, exist_ok=True)
LOG = open(os.path.join(args.out, "probe_log.txt"), "w", encoding="utf-8")
S = requests.Session()
S.headers["User-Agent"] = "skyglow-tw sounding comparison (+https://github.com/rosh-shuin/skyglow-tw)"
HDR = re.compile(rb"([A-Z]{4}[0-9]{2}) ([A-Z]{4}) ([0-9]{6})")
TW_IDS = {46692, 46699, 46734, 46741, 46750, 46780, 46810, 58968, 59362, 59158, 59553, 59554}


def log(*a):
    s = " ".join(str(x) for x in a)
    print(s, flush=True)
    LOG.write(s + "\n")
    LOG.flush()


def split_messages(data: bytes):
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


def stations(msg: bytes):
    import eccodes
    h = eccodes.codes_new_from_message(msg)
    try:
        if eccodes.codes_get(h, "dataCategory") != 2:
            return [], None
        eccodes.codes_set(h, "unpack", 1)
        try:
            blk = eccodes.codes_get_array(h, "blockNumber")
            stn = eccodes.codes_get_array(h, "stationNumber")
        except Exception:                                     # noqa: BLE001
            return [], None
        ids = []
        for b, s in zip(blk, stn):
            try:
                ids.append(int(b) * 1000 + int(s))
            except (TypeError, ValueError, OverflowError):
                pass
        info = None
        if any(i in TW_IDS for i in ids):
            vals = {}
            for k in ("year", "month", "day", "hour", "minute", "latitude", "longitude",
                      "heightOfStationGroundAboveMeanSeaLevel", "numberOfSubsets", "unexpandedDescriptors"):
                try:
                    v = eccodes.codes_get_array(h, k)
                    vals[k] = [x.item() if hasattr(x, "item") else x for x in v[:6]]
                except Exception:                             # noqa: BLE001
                    pass
            for k in ("pressure", "nonCoordinateGeopotentialHeight", "airTemperature", "dewpointTemperature",
                      "extendedVerticalSoundingSignificance", "timePeriod"):
                try:
                    v = eccodes.codes_get_array(h, k)
                    vals[k] = f"n={len(v)} " + str([round(float(x), 2) for x in v[:12]])
                except Exception as exc:                      # noqa: BLE001
                    vals[k] = repr(exc)[:60]
            info = vals
        return ids, info
    finally:
        eccodes.codes_release(h)


def main():
    url = "https://www.ncei.noaa.gov/data/nws-global-upper-air-bufr/archive/Upperair-BUFR_d202610_c20261111.tar.gz"
    t = time.time()
    r = S.get(url, stream=True, timeout=(30, 900))
    r.raw.decode_content = False
    cccc = Counter()
    ttaa = Counter()
    day_ids = Counter()
    day_hdr = defaultdict(set)
    tw_hits = []
    nmem = nmsg = nerr = 0
    with tarfile.open(fileobj=r.raw, mode="r|gz") as tf:
        for m in tf:
            if not m.isfile():
                continue
            nmem += 1
            data = tf.extractfile(m).read()
            full = os.path.basename(m.name).startswith("20261015")
            for hdr, msg in split_messages(data):
                nmsg += 1
                parts = hdr.split()
                c = parts[1] if len(parts) == 3 else "?"
                cccc[c] += 1
                ttaa[parts[0][:4] if parts else "?"] += 1
                if not (full or c.startswith("RC")):
                    continue
                try:
                    ids, info = stations(msg)
                except Exception:                             # noqa: BLE001
                    nerr += 1
                    continue
                if full:
                    for i in ids:
                        day_ids[i] += 1
                        day_hdr[i].add(hdr)
                if info is not None:
                    tw_hits.append((m.name, hdr, [i for i in ids if i in TW_IDS], info))
                    if len(tw_hits) <= 4:
                        log("TAIWAN", m.name, hdr, [i for i in ids if i in TW_IDS], info)
            if nmem % 500 == 0:
                log(f"... {nmem} members, {nmsg} messages, {time.time() - t:.0f} s")
    log(f"done: {nmem} members, {nmsg} messages, {nerr} decode errors, {time.time() - t:.0f} s")
    log("CCCC starting RC:", {k: v for k, v in cccc.items() if k.startswith("RC")})
    log("top CCCC:", cccc.most_common(60))
    log("TTAA:", ttaa.most_common(30))
    log(f"15 Oct: {len(day_ids)} stations; blocks 46/58/59:",
        {k: (v, sorted(day_hdr[k])[:3]) for k, v in sorted(day_ids.items()) if k // 1000 in (46, 58, 59)})
    log(f"Taiwan hits in month: {len(tw_hits)}; by id:", Counter(i for h in tw_hits for i in h[2]))
    log("Taiwan hit headers:", Counter(h[1].split()[1] if h[1] else "?" for h in tw_hits))


main()
