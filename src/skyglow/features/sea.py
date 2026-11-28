from __future__ import annotations

from ..mathutil import sigmoid
from . import profile

COMPONENTS = ("layer", "top", "flat", "view")


def analyze(rows: list[dict], elev_m: float, rh_sat: float) -> dict:
    below = [r["rh"] for r in rows if r["z"] < elev_m]
    layers = profile.saturated_layers(rows, rh_sat)
    candidates = [L for L in layers if L[0] < elev_m]
    base = top = None
    if candidates:
        base, top = max(candidates, key=lambda L: L[1])
    lapse = wind = rh_above = None
    if top is not None:
        lower = [r for r in rows if r["z"] <= top]
        upper = [r for r in rows if r["z"] > top]
        if lower and upper and lower[-1]["t"] is not None and upper[0]["t"] is not None:
            dz = upper[0]["z"] - lower[-1]["z"]
            if dz > 0:
                lapse = (upper[0]["t"] - lower[-1]["t"]) / dz * 1000.0
        if upper:
            rh_above = upper[0]["rh"]
        wind = profile.at_height(rows, "ws", top)
    return {
        "rh_below_max": max(below) if below else None,
        "cloud_base_m": base,
        "cloud_top_m": top,
        "dz_m": None if top is None else elev_m - top,
        "lapse_above_c_per_km": lapse,
        "wind_top_ms": wind,
        "rh_above_top": rh_above,
        "n_levels": len(rows),
        "n_layers": len(layers),
    }


def components(f: dict, mid: float, high: float, cfg: dict) -> dict:
    l50, ls = cfg["layer"]
    p_layer = 0.0 if f["rh_below_max"] is None else sigmoid((f["rh_below_max"] - l50) / ls)
    if f["dz_m"] is None:
        p_top = 0.0
    else:
        lo, lo_s = cfg["top_low"]
        hi, hi_s = cfg["top_high"]
        p_top = sigmoid((f["dz_m"] - lo) / lo_s) * sigmoid((hi - f["dz_m"]) / hi_s)
    g50, gs = cfg["inversion"]
    p_inv = 0.5 if f["lapse_above_c_per_km"] is None else sigmoid((f["lapse_above_c_per_km"] - g50) / gs)
    w50, ws = cfg["wind"]
    p_wind = 0.5 if f["wind_top_ms"] is None else sigmoid((w50 - f["wind_top_ms"]) / ws)
    v50, vs = cfg["view"]
    mid_high = 100.0 * (1.0 - (1.0 - mid / 100.0) * (1.0 - high / 100.0))
    p_view = sigmoid((v50 - mid_high) / vs)
    return {"layer": p_layer, "top": p_top, "flat": p_inv * p_wind, "view": p_view,
            "p_inversion": p_inv, "p_wind": p_wind, "mid_high_pct": mid_high}


def compute(site, series, levels: list[int], cfg: dict, t: float) -> dict | None:
    rows = profile.build(series, levels, t)
    if len(rows) < 3:
        return None
    mid = series.at("cloud_cover_mid", t)
    high = series.at("cloud_cover_high", t)
    if mid is None or high is None:
        return None
    f = analyze(rows, site.elev_m, cfg["saturated_rh"])
    c = components(f, mid, high, cfg)
    score = 100.0
    for k in COMPONENTS:
        score *= c[k]
    features = {**f, "site_elev_m": site.elev_m, "cloud_cover_low": series.at("cloud_cover_low", t),
                "cloud_cover_mid": mid, "cloud_cover_high": high, "p_inversion": c["p_inversion"],
                "p_wind": c["p_wind"], "mid_high_pct": c["mid_high_pct"]}
    return {"score": score, "components": {k: c[k] for k in COMPONENTS}, "features": features}
