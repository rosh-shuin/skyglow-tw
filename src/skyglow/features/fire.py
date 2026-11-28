from __future__ import annotations

import math

from ..geo import sun
from ..mathutil import R_EARTH_KM, clip, ramp
from . import profile

COMPONENTS = ("canvas", "path", "overhead", "clarity", "geom")


def canvas_curve(c: float, pts: list) -> float:
    if c <= pts[0][0]:
        return float(pts[0][1])
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if c <= x1:
            return ramp(c, x0, x1, y0, y1)
    return float(pts[-1][1])


def terrain_factor(h_deg: float | None, g: dict) -> float:
    """1 when the terrain horizon toward the sun is at most free_deg, falling linearly to blocked_factor at
    blocked_deg and above. No horizon profile: 1 (no adjustment)."""
    if h_deg is None:
        return 1.0
    lo, hi, low = float(g["free_deg"]), float(g["blocked_deg"]), float(g["blocked_factor"])
    return 1.0 - (1.0 - low) * clip((h_deg - lo) / (hi - lo), 0.0, 1.0)


def transmittance(path: list[dict], h_km: float, d_rep: float, theta: float, low_top_km: float,
                  scale_km: float, rain_mm: float, rain_factor: float) -> tuple[float, int]:
    theta_local = theta - d_rep / R_EARTH_KM
    if theta_local <= 0:
        return 1.0, 0
    total = 1.0
    counted = 0
    for pt in path:
        x = pt["dist_km"] - d_rep
        if x <= 0 or pt.get("low") is None:
            continue
        if sun.ray_height_km(h_km, x, theta_local) >= low_top_km:
            continue
        counted += 1
        total *= (1.0 - clip(pt["low"] / 100.0, 0.0, 1.0)) ** (pt["spacing_km"] / scale_km)
        if pt.get("precip") is not None and pt["precip"] > rain_mm:
            total *= rain_factor
    return total, counted


def canvas_cover(series, path: list[dict], t: float, cfg: dict):
    by_dist = {pt["dist_km"]: pt for pt in path}
    rows = []
    for d, w in zip(cfg["canvas_distances_km"], cfg["canvas_weights"]):
        d = float(d)
        if d == 0:
            m, h = series.at("cloud_cover_mid", t), series.at("cloud_cover_high", t)
        else:
            pt = by_dist.get(d)
            if pt is None:
                continue
            m, h = pt.get("mid"), pt.get("high")
        if m is None or h is None:
            continue
        m, h = clip(m / 100.0, 0, 1), clip(h / 100.0, 0, 1)
        rows.append((d, float(w), m, h, 1.0 - (1.0 - m) * (1.0 - h)))
    if not rows or rows[0][0] != 0.0:
        return None
    wsum = sum(r[1] for r in rows)
    cover = sum(r[1] * r[4] for r in rows) / wsum
    mbar = sum(r[1] * r[2] for r in rows) / wsum
    hbar = sum(r[1] * r[3] for r in rows) / wsum
    wc = sum(r[1] * r[4] for r in rows)
    d_rep = sum(r[1] * r[4] * r[0] for r in rows) / wc if wc > 1e-3 else 0.0
    if mbar + hbar > 0.01:
        h_rep = (mbar * cfg["mid_height_km"] + hbar * cfg["high_height_km"]) / (mbar + hbar)
    else:
        h_rep = float(cfg["mid_height_km"])
    return {"canvas_cover": cover, "mid_mean": mbar, "high_mean": hbar, "h_rep_km": h_rep, "d_rep_km": d_rep,
            "canvas_samples": len(rows)}


def low_overhead(series, levels: list[int], t: float, elev_m: float, low_pct: float, cfg: dict) -> tuple[float, str]:
    rows = profile.build(series, levels, t)
    if not rows:
        return clip(low_pct / 100.0, 0, 1), "low_cover"
    layers = profile.saturated_layers(rows, cfg["saturated_rh"])
    if any(b <= elev_m <= top for b, top in layers):
        return 1.0, "in_cloud"
    above = [L for L in layers if elev_m < L[0] < elev_m + 3000]
    below = [L for L in layers if L[1] < elev_m]
    if elev_m >= cfg["elevated_min_m"] and below and not above:
        return 0.0, "cloud_below"
    return clip(low_pct / 100.0, 0, 1), "low_cover"


def clarity(aod: float | None, pm25: float | None, rh2m: float | None, cfg: dict) -> tuple[float, dict]:
    c = cfg["clarity"]
    f_aod = 1.0 if aod is None else ramp(aod, c["aod"][0], c["aod"][1], 1.0, c["aod"][2])
    f_pm = 1.0 if pm25 is None else ramp(pm25, c["pm25"][0], c["pm25"][1], 1.0, c["pm25"][2])
    f_rh = 1.0 if rh2m is None else ramp(rh2m, c["rh2m"][0], c["rh2m"][1], 1.0, c["rh2m"][2])
    return max(c["floor"], f_aod * f_pm * f_rh), {"f_aod": f_aod, "f_pm25": f_pm, "f_rh2m": f_rh}


def compute(win, series, path: list[dict], aq, aq_path: list[float], cfg: dict, levels: list[int],
            delta_deg: float) -> dict | None:
    site = win.site
    t = win.ref_ts
    low0 = series.at("cloud_cover_low", t)
    if low0 is None:
        return None
    cc = canvas_cover(series, path, t, cfg)
    if cc is None:
        return None
    upper_sat = profile.saturated_count(series, cfg["thick_levels"], t, cfg["saturated_rh"])
    canvas = canvas_curve(cc["canvas_cover"], cfg["canvas_curve"])
    if upper_sat > cfg["thick_max_layers"]:
        canvas *= cfg["thick_factor"]

    theta_max = sun.theta_max_rad(cc["h_rep_km"], cfg["block_height_km"], cc["d_rep_km"])
    theta_peak = clip(theta_max - math.radians(delta_deg), 0.0, theta_max)
    steps = max(2, int(cfg["path_steps"]))
    trans = []
    counted = 0
    for k in range(steps):
        th = theta_peak + (theta_max - theta_peak) * k / (steps - 1)
        tr, n = transmittance(path, cc["h_rep_km"], cc["d_rep_km"], th, cfg["path_low_top_km"],
                              cfg["path_scale_km"], cfg["rain_mm"], cfg["rain_factor"])
        trans.append(tr)
        counted = max(counted, n)
    path_score = sum(trans) / len(trans)

    low_over, low_mode = low_overhead(series, levels, t, site.elev_m, low0, cfg)
    pprob = series.at("precipitation_probability", t)
    precip = series.at("precipitation", t)
    if pprob is not None:
        p_rain = clip(pprob / 100.0, 0, 1)
    elif precip is not None:
        p_rain = clip(precip / cfg["rain_full_mm"], 0, 1)
    else:
        p_rain = 0.0
    overhead = (1.0 - low_over) ** cfg["overhead_gamma"] * (1.0 - p_rain)

    aod = aq.at("aerosol_optical_depth", t) if aq is not None else None
    pm25 = aq.at("pm2_5", t) if aq is not None else None
    rh2m = series.at("relative_humidity_2m", t)
    clar, clar_parts = clarity(aod, pm25, rh2m, cfg)

    g = cfg["geom"]
    # terrain toward the sun, from the DEM horizon profile: low sky hidden behind mountains loses the low canvas
    h_sun = site.horizon_at(win.sun_az)
    geom = terrain_factor(h_sun, g)

    comps = {"canvas": canvas, "path": path_score, "overhead": overhead, "clarity": clar, "geom": geom}
    score = 100.0
    for k in COMPONENTS:
        score *= max(0.0, comps[k]) ** cfg["exponents"][k]

    tmax_deg = math.degrees(theta_max)
    tpeak_deg = math.degrees(theta_peak)
    peak = sun.time_at_depression(site.lat, site.lon, win.ref_ts, tpeak_deg, win.setting)
    lit = sun.time_at_depression(site.lat, site.lon, win.ref_ts, tmax_deg, win.setting)
    lows = [pt["low"] for pt in path if pt.get("low") is not None]
    features = {
        "sun_az_deg": win.sun_az,
        "cloud_cover_low": low0,
        "cloud_cover_mid": series.at("cloud_cover_mid", t),
        "cloud_cover_high": series.at("cloud_cover_high", t),
        "canvas_cover": cc["canvas_cover"],
        "canvas_samples": cc["canvas_samples"],
        "mid_mean": cc["mid_mean"],
        "high_mean": cc["high_mean"],
        "h_rep_km": cc["h_rep_km"],
        "d_rep_km": cc["d_rep_km"],
        "upper_saturated_levels": upper_sat,
        "theta_max_deg": tmax_deg,
        "theta_peak_deg": tpeak_deg,
        "path_transmittance": trans,
        "path_points_blocking": counted,
        "path_low_mean": sum(lows) / len(lows) if lows else None,
        "path_points_with_data": len(lows),
        "low_overhead": low_over,
        "low_overhead_mode": low_mode,
        "rain_prob": p_rain,
        "precipitation": precip,
        "aod": aod,
        "pm2_5": pm25,
        "aod_path_mean": sum(aq_path) / len(aq_path) if aq_path else None,
        "rh2m": rh2m,
        "horizon_deg_at_sun": None if h_sun is None else round(h_sun, 2),
        **clar_parts,
    }
    return {"score": score, "components": comps, "features": features, "peak_ts": peak, "light_edge_ts": lit}
