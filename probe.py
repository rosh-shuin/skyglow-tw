#!/usr/bin/env python3
"""One-off probe: directory layout of NCEI's NWSTG global upper-air BUFR archive, Taiwan stations in one day of it,
and the internal layout of COSMIC-2 NRT wetPf2 files. Writes results/probe_log.txt."""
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
TW = {46692, 46699, 46734, 46741, 46750, 46780, 46810, 58968, 59362, 59158, 59553, 59554, 59792}


def log(*a):
    s = " ".join(str(x) for x in a)
    print(s, flush=True)
    LOG.write(s + "\n")
    LOG.flush()


def listing(url):
    r = S.get(url, timeout=60)
    hrefs = [h for h in re.findall(r'href="([^"?#]+)"', r.text) if not h.startswith(("/", "http", "..", "mailto"))]
    log(f"GET {url} -> {r.status_code}, {len(r.content)} bytes, {len(hrefs)} links: {hrefs[:40]} ... {hrefs[-10:]}")
    return r, hrefs


def probe_bufr():
    base = "https://www.ncei.noaa.gov/data/nws-global-upper-air-bufr/archive/"
    url = base
    hrefs = []
    for depth in range(5):
        r, hrefs = listing(url)
        if r.status_code != 200 or not hrefs:
            return
        dirs = [h for h in hrefs if h.endswith("/")]
        if not dirs:
            break
        pick = None
        for want in ("20261201", "202612", "2026"):
            got = sorted(d for d in dirs if want in d)
            if got:
                pick = got[0] if want == "20261201" else got[-1]
                break
        if pick is None and depth >= 1:
            got = sorted(d for d in dirs if d.strip("/") in ("12", "01"))
            pick = got[-1] if got else None
        url = url + (pick or sorted(dirs)[-1])
    files = [h for h in hrefs if not h.endswith("/")]
    log("files in", url, ":", files[:80])
    target = next((f for f in files if "20261201" in f), None) or (sorted(files)[-1] if files else None)
    if not target:
        return
    t = time.time()
    r = S.get(url + target, timeout=(30, 600))
    log(f"downloaded {target}: HTTP {r.status_code}, {len(r.content) / 1e6:.1f} MB in {time.time() - t:.0f} s, "
        f"head {r.content[:16]!r}")
    if r.status_code != 200:
        return
    data = r.content
    if target.endswith(".gz"):
        import gzip
        data = gzip.decompress(data)
    elif target.endswith((".tar", ".tgz", ".tar.gz")):
        pass
    path = os.path.join(tempfile.gettempdir(), "probe.bufr")
    with open(path, "wb") as f:
        f.write(data)
    if data[:4] != b"BUFR" and b"BUFR" not in data[:200]:
        try:
            import io
            tf = tarfile.open(fileobj=io.BytesIO(r.content))
            names = tf.getnames()
            log("tar members:", len(names), names[:20])
        except Exception as exc:                              # noqa: BLE001
            log("not BUFR and not tar:", repr(exc))
        return
    decode_bufr(path)


def decode_bufr(path):
    import eccodes
    n = 0
    ids = Counter()
    shown = 0
    with open(path, "rb") as fh:
        while True:
            try:
                h = eccodes.codes_bufr_new_from_file(fh)
            except Exception as exc:                          # noqa: BLE001
                log("decode error:", repr(exc))
                break
            if h is None:
                break
            n += 1
            try:
                eccodes.codes_set(h, "unpack", 1)
                try:
                    blk = eccodes.codes_get_array(h, "blockNumber")
                    stn = eccodes.codes_get_array(h, "stationNumber")
                except Exception:                             # noqa: BLE001
                    continue
                for b, s in zip(blk, stn):
                    wmo = int(b) * 1000 + int(s)
                    ids[wmo] += 1
                    if wmo in TW and shown < 4:
                        shown += 1
                        keys = []
                        it = eccodes.codes_bufr_keys_iterator_new(h)
                        while eccodes.codes_bufr_keys_iterator_next(it):
                            keys.append(eccodes.codes_bufr_keys_iterator_get_name(it))
                        eccodes.codes_bufr_keys_iterator_delete(it)
                        uniq = sorted({k.split("#")[-1] for k in keys})
                        log(f"Taiwan message {wmo}: {len(keys)} keys; distinct names: {uniq[:120]}")
                        vals = {}
                        for k in ("typicalDate", "typicalTime", "year", "month", "day", "hour", "minute",
                                  "latitude", "longitude", "heightOfStationGroundAboveMeanSeaLevel",
                                  "numberOfSubsets", "compressedData", "unexpandedDescriptors"):
                            try:
                                v = eccodes.codes_get_array(h, k)
                                vals[k] = list(v[:6]) if hasattr(v, "__len__") else v
                            except Exception:                 # noqa: BLE001
                                pass
                        log("  header values:", vals)
                        for k in ("pressure", "airTemperature", "dewpointTemperature",
                                  "nonCoordinateGeopotentialHeight", "extendedVerticalSoundingSignificance",
                                  "relativeHumidity", "timePeriod"):
                            try:
                                v = eccodes.codes_get_array(h, k)
                                log(f"  {k}: n={len(v)} first {list(v[:12])}")
                            except Exception as exc:          # noqa: BLE001
                                log(f"  {k}: {exc!r}")
            finally:
                eccodes.codes_release(h)
    tw = {k: v for k, v in ids.items() if k in TW or 46600 <= k < 46900}
    log(f"BUFR messages {n}, stations {len(ids)}, Taiwan-ish {tw}")
    log("block 46/58/59 sample:", sorted(k for k in ids if 46000 <= k < 47000)[:40],
        sorted(k for k in ids if 58900 <= k < 59000)[:20], sorted(k for k in ids if 59300 <= k < 59400)[:20])


def probe_wetpf2():
    import netCDF4
    url = "https://data.cosmic.ucar.edu/gnss-ro/cosmic2/nrt/level2/2026/335/wetPf2_nrt_2026_335.tar.gz"
    r = S.get(url, stream=True, timeout=(30, 600))
    log("wetPf2", r.status_code, r.headers.get("Content-Length"), r.headers.get("Content-Encoding"))
    r.raw.decode_content = False
    magic = Counter()
    shown = 0
    with tarfile.open(fileobj=r.raw, mode="r|gz") as tf:
        for i, m in enumerate(tf):
            if not m.isfile():
                continue
            blob = tf.extractfile(m).read()
            magic[blob[:4]] += 1
            if shown < 3 or (blob[:4] != magic.most_common(1)[0][0] and shown < 5):
                shown += 1
                log(f"member {m.name} size {len(blob)} magic {blob[:8]!r}")
                ds = None
                try:
                    ds = netCDF4.Dataset("m", mode="r", memory=blob)
                    log("  opened in memory")
                except Exception as exc:                      # noqa: BLE001
                    log("  memory open failed:", repr(exc))
                    p = os.path.join(tempfile.gettempdir(), "probe.nc")
                    with open(p, "wb") as f:
                        f.write(blob)
                    try:
                        ds = netCDF4.Dataset(p)
                        log("  opened from file")
                    except Exception as exc2:                 # noqa: BLE001
                        log("  file open failed:", repr(exc2))
                if ds is not None:
                    log("  format", ds.data_model, "dims", {k: len(v) for k, v in ds.dimensions.items()})
                    log("  global attrs", {k: (str(ds.getncattr(k))[:60]) for k in ds.ncattrs()})
                    for k, v in ds.variables.items():
                        a = v[:]
                        log(f"  var {k} {v.dimensions} {v.dtype} attrs {dict((x, str(v.getncattr(x))[:30]) for x in v.ncattrs())} "
                            f"first {a.ravel()[:4].tolist()} last {a.ravel()[-2:].tolist()}")
                    ds.close()
            if i > 3000:
                break
    log("magic counts over first members:", dict(magic))


for fn in (probe_wetpf2, probe_bufr):
    try:
        fn()
    except Exception as exc:                                  # noqa: BLE001
        log(f"{fn.__name__} failed: {exc!r}")
