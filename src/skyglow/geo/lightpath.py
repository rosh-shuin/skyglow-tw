from __future__ import annotations

from ..mathutil import destination, snap


def points(lat: float, lon: float, az_deg: float, distances: list[float], snap_deg: float) -> list[dict]:
    out = []
    prev = 0.0
    for d in distances:
        d = float(d)
        la, lo = destination(lat, lon, az_deg, d)
        out.append({"dist_km": d, "spacing_km": d - prev, "lat": la, "lon": lo,
                    "grid_lat": snap(la, snap_deg), "grid_lon": snap(lo, snap_deg)})
        prev = d
    return out
