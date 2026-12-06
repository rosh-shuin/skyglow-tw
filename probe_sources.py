"""Probe data sources for the short-range cloud-sea model (2026-12-06).

1. Himawari-9 L2 cloud products on AWS (NOAA open data): file layout, variables, chunking, projection, and the cost
   of reading only the pixels around Taiwan with HTTP range requests.
2. Station history: robots.txt and service roots of CODiS and the Civil IoT Taiwan SensorThings services.
Writes <out>/probe_sources/report.md and details.json.
"""
from __future__ import annotations

import argparse
import io
import json
import math
import time
from pathlib import Path

import h5py
import numpy as np
import requests

S = requests.Session()
S.headers["User-Agent"] = "skyglow-tw research probe (github.com/rosh-shuin/skyglow-tw)"
BUCKET = "https://noaa-himawari9.s3.amazonaws.com"


class RangeFile(io.RawIOBase):
    """Read-only file over HTTP range requests with a block cache; counts bytes fetched."""

    def __init__(self, url: str, block: int = 1 << 20):
        self.url, self.block, self.pos, self.cache, self.fetched, self.requests = url, block, 0, {}, 0, 0
        r = S.head(url, timeout=60)
        r.raise_for_status()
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

    def _blk(self, i):
        if i not in self.cache:
            a = i * self.block
            b = min(self.size, a + self.block) - 1
            r = S.get(self.url, headers={"Range": f"bytes={a}-{b}"}, timeout=120)
            r.raise_for_status()
            self.cache[i] = r.content
            self.fetched += len(r.content)
            self.requests += 1
        return self.cache[i]

    def readinto(self, buf):
        n = min(len(buf), self.size - self.pos)
        if n <= 0:
            return 0
        out, p = bytearray(), self.pos
        while len(out) < n:
            i, o = divmod(p, self.block)
            chunk = self._blk(i)[o:o + n - len(out)]
            out += chunk
            p += len(chunk)
        buf[:n] = out
        self.pos += n
        return n


def list_keys(prefix):
    import xml.etree.ElementTree as ET
    r = S.get(BUCKET, params={"list-type": "2", "prefix": prefix}, timeout=60)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    ns = root.tag.split("}")[0] + "}" if root.tag.startswith("{") else ""
    return [(c.find(ns + "Key").text, c.find(ns + "Size").text) for c in root.iter(ns + "Contents")]


def describe(h: h5py.File) -> dict:
    out = {"attrs": {k: str(v)[:200] for k, v in h.attrs.items()}, "datasets": {}}

    def visit(name, obj):
        if isinstance(obj, h5py.Dataset):
            out["datasets"][name] = {"shape": obj.shape, "dtype": str(obj.dtype), "chunks": obj.chunks,
                                     "compression": obj.compression,
                                     "attrs": {k: (v.tolist() if hasattr(v, "tolist") else str(v))
                                               for k, v in obj.attrs.items() if k not in ("DIMENSION_LIST", "REFERENCE_LIST")}}
    h.visititems(visit)
    return out


def geos_index(lat, lon, x, y, h_sat, lon0, a, b):
    """Pixel indices for lat/lon on a fixed grid with scan-angle coordinates x, y (radians, GOES-R convention)."""
    lat_r, lon_r = math.radians(lat), math.radians(lon - lon0)
    e2 = (a * a - b * b) / (a * a)
    phi_c = math.atan((b * b) / (a * a) * math.tan(lat_r))
    rc = b / math.sqrt(1 - e2 * math.cos(phi_c) ** 2)
    H = h_sat + a
    sx = H - rc * math.cos(phi_c) * math.cos(lon_r)
    sy = -rc * math.cos(phi_c) * math.sin(lon_r)
    sz = rc * math.sin(phi_c)
    yy = math.atan(sz / sx)
    xx = math.asin(-sy / math.sqrt(sx * sx + sy * sy + sz * sz))
    return int(np.argmin(np.abs(x - xx))), int(np.argmin(np.abs(y - yy))), xx, yy


def himawari(details: dict, lines: list):
    keys = list_keys("AHI-L2-FLDK-Clouds/2026/12/05/1200/")
    lines += ["## Himawari-9 L2 clouds, 2026-12-05 12:00 UTC", ""] + [f"- {k} ({int(s) / 1e6:.0f} MB)" for k, s in keys]
    details["files"] = keys
    for key, size in keys:
        t0 = time.time()
        f = RangeFile(f"{BUCKET}/{key}")
        try:
            with h5py.File(f, "r") as h:
                d = describe(h)
                details[key.split("/")[-1][:8]] = d
                lines += ["", f"### {key.split('/')[-1][:8]}: {len(d['datasets'])} datasets; metadata read "
                              f"{f.fetched / 1e6:.1f} MB in {f.requests} requests, {time.time() - t0:.1f} s"]
                for name, ds in d["datasets"].items():
                    lines.append(f"- `{name}` {ds['shape']} {ds['dtype']} chunks={ds['chunks']} comp={ds['compression']} "
                                 f"attrs={ {k: v for k, v in ds['attrs'].items() if k in ('long_name', 'units', 'scale_factor', 'add_offset', '_FillValue', 'flag_values', 'flag_meanings', 'valid_range')} }")
        except Exception as exc:  # noqa: BLE001 - report everything
            lines.append(f"- open failed: {exc!r}")
    return keys


def subset_test(keys, details, lines):
    """Read a 160 x 160 pixel window around Taiwan from the cloud-height and cloud-mask files."""
    for key, _ in keys:
        tag = key.split("/")[-1][:8]
        f = RangeFile(f"{BUCKET}/{key}")
        t0 = time.time()
        try:
            with h5py.File(f, "r") as h:
                names = list(h.keys())
                xs = next((n for n in ("x", "X", "lon_index") if n in h), None)
                proj = next((h[n] for n in h if "projection" in n.lower() or n.lower().startswith("goes_imager")), None)
                info = {"top_level": names}
                if xs and "y" in h and proj is not None:
                    x = h["x"][:] * h["x"].attrs.get("scale_factor", 1.0) + h["x"].attrs.get("add_offset", 0.0)
                    y = h["y"][:] * h["y"].attrs.get("scale_factor", 1.0) + h["y"].attrs.get("add_offset", 0.0)
                    pa = {k: (float(v) if np.ndim(v) == 0 else v.tolist()) for k, v in proj.attrs.items()
                          if isinstance(v, (int, float, np.number, np.ndarray))}
                    info["projection"] = pa
                    hs = pa.get("perspective_point_height"); lon0 = pa.get("longitude_of_projection_origin")
                    a = pa.get("semi_major_axis"); b = pa.get("semi_minor_axis")
                    pts = {"合歡山": (24.14, 121.28), "阿里山": (23.51, 120.81), "台北": (25.03, 121.56), "台東": (22.75, 121.15)}
                    idx = {k: geos_index(la, lo, x, y, hs, lon0, a, b)[:2] for k, (la, lo) in pts.items()}
                    info["pixel_index"] = idx
                    i0 = min(v[0] for v in idx.values()) - 40; i1 = max(v[0] for v in idx.values()) + 40
                    j0 = min(v[1] for v in idx.values()) - 40; j1 = max(v[1] for v in idx.values()) + 40
                    info["window"] = [j0, j1, i0, i1]
                    before = f.fetched
                    for name in names:
                        ds = h[name]
                        if isinstance(ds, h5py.Dataset) and ds.ndim == 2 and ds.shape[0] > 1000:
                            t1 = time.time(); arr = ds[j0:j1, i0:i1]
                            info.setdefault("reads", {})[name] = {"MB": round((f.fetched - before) / 1e6, 2),
                                                                  "s": round(time.time() - t1, 1),
                                                                  "min": float(np.nanmin(arr)), "max": float(np.nanmax(arr))}
                            before = f.fetched
                info["total_MB"] = round(f.fetched / 1e6, 1); info["seconds"] = round(time.time() - t0, 1)
                details.setdefault("subset", {})[tag] = info
                lines += ["", f"### subset {tag}", "```", json.dumps(info, ensure_ascii=False, default=str)[:3000], "```"]
        except Exception as exc:  # noqa: BLE001
            lines.append(f"- subset {tag} failed: {exc!r}")


def stations(details, lines):
    lines += ["", "## Station history services", ""]
    base = "https://sta.colife.org.tw/STA_Weather/v1.0"
    urls = ["https://codis.cwa.gov.tw/", "https://codis.cwa.gov.tw/StationData",
            f"{base}/Things?$filter=name eq 'C2H950'&$expand=Datastreams($select=name,description,unitOfMeasurement,phenomenonTime)",
            f"{base}/Things?$filter=name eq '467530'&$expand=Datastreams($select=name,description,unitOfMeasurement,phenomenonTime)",
            f"{base}/Things?$filter=name eq 'C0UB90'&$expand=Datastreams($select=name,description,unitOfMeasurement,phenomenonTime)"]
    res = {}
    for u in urls:
        try:
            r = S.get(u, timeout=40)
            res[u] = {"status": r.status_code, "type": r.headers.get("content-type", ""), "body": r.text[:600]}
        except requests.RequestException as exc:
            res[u] = {"error": repr(exc)[:200]}
        lines.append(f"- {u}: {res[u].get('status', res[u].get('error'))} {res[u].get('body', '')[:300]!r}")
        time.sleep(1)
    # history depth: observations of the first humidity datastream of C2H950 on a past day
    try:
        r = S.get(f"{base}/Things", params={"$filter": "name eq 'C2H950'", "$expand": "Datastreams($select=@iot.id,name)"}, timeout=60)
        ds = r.json()["value"][0]["Datastreams"]
        lines.append(f"- C2H950 datastreams: {[d['name'] for d in ds]}")
        hum = [d for d in ds if "HUMD" in d["name"].upper() or "濕" in d["name"] or "RH" in d["name"].upper()]
        for d in (hum or ds)[:2]:
            for day in ("2026-04-05", "2026-10-15", "2026-12-05"):
                q = {"$filter": f"phenomenonTime ge {day}T00:00:00Z and phenomenonTime lt {day}T06:00:00Z",
                     "$top": "20", "$orderby": "phenomenonTime asc", "$select": "phenomenonTime,result"}
                rr = S.get(f"{base}/Datastreams({d['@iot.id']})/Observations", params=q, timeout=60)
                v = rr.json().get("value", []) if rr.ok else []
                lines.append(f"- {d['name']} {day}: HTTP {rr.status_code}, {len(v)} obs, first {v[:2]}")
                time.sleep(1)
    except Exception as exc:  # noqa: BLE001
        lines.append(f"- STA history probe failed: {exc!r}")
    details["stations"] = res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="results")
    a = ap.parse_args()
    out = Path(a.out) / "probe_sources"
    out.mkdir(parents=True, exist_ok=True)
    details, lines = {}, ["# Data-source probe for the short-range model", ""]
    try:
        keys = himawari(details, lines)
        subset_test(keys, details, lines)
    except Exception as exc:  # noqa: BLE001
        lines.append(f"himawari failed: {exc!r}")
    try:
        stations(details, lines)
    except Exception as exc:  # noqa: BLE001
        lines.append(f"stations failed: {exc!r}")
    (out / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "details.json").write_text(json.dumps(details, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
