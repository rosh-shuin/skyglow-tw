from __future__ import annotations


def var(name: str, level: int) -> str:
    return f"{name}_{level}hPa"


def build(series, levels: list[int], t: float) -> list[dict]:
    rows = []
    for p in levels:
        z = series.at(var("geopotential_height", p), t)
        rh = series.at(var("relative_humidity", p), t)
        if z is None or rh is None:
            continue
        rows.append({"p": p, "z": z, "rh": rh, "t": series.at(var("temperature", p), t),
                     "ws": series.at(var("wind_speed", p), t)})
    rows.sort(key=lambda r: r["z"])
    return rows


def at_height(rows: list[dict], key: str, z: float, reach_m: float = 300.0) -> float | None:
    pts = [(r["z"], r[key]) for r in rows if r.get(key) is not None]
    if not pts:
        return None
    if z <= pts[0][0]:
        return pts[0][1] if pts[0][0] - z <= reach_m else None
    if z >= pts[-1][0]:
        return pts[-1][1] if z - pts[-1][0] <= reach_m else None
    for (z0, v0), (z1, v1) in zip(pts, pts[1:]):
        if z0 <= z <= z1:
            return v0 if z1 == z0 else v0 + (v1 - v0) * (z - z0) / (z1 - z0)
    return None


def saturated_layers(rows: list[dict], rh_sat: float) -> list[tuple[float, float]]:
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


def saturated_count(series, levels: list[int], t: float, rh_sat: float) -> int:
    n = 0
    for p in levels:
        rh = series.at(var("relative_humidity", p), t)
        if rh is not None and rh >= rh_sat:
            n += 1
    return n
