from __future__ import annotations

from ..mathutil import destination, snap


def points(lat: float, lon: float, az_deg: float, distances: list[float], snap_deg: float,
           far_snap_deg: float | None = None, near_km: float = 1e9) -> list[dict]:
    """Points along the light path toward the sun. Beyond `near_km` they are snapped to the coarser `far_snap_deg`
    grid: far out, many spots look through the same model grid cells, so their points coincide and are fetched once."""
    out = []
    prev = 0.0
    for d in distances:
        d = float(d)
        la, lo = destination(lat, lon, az_deg, d)
        step = snap_deg if d <= near_km or far_snap_deg is None else far_snap_deg
        out.append({"dist_km": d, "spacing_km": d - prev, "lat": la, "lon": lo,
                    "grid_lat": snap(la, step), "grid_lon": snap(lo, step)})
        prev = d
    return out
