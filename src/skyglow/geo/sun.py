from __future__ import annotations

import math
from datetime import date

import astral.moon
from astral import Observer
from astral.sun import azimuth, elevation, sunrise, sunset

from ..mathutil import R_EARTH_KM
from ..timeutil import TPE, to_utc

STD_DEPRESSION_DEG = 0.833
SYNODIC_DAYS = 29.530588


def sun_event(lat: float, lon: float, elev_m: float, d: date, kind: str) -> int | None:
    ob = Observer(latitude=lat, longitude=lon, elevation=max(0.0, float(elev_m or 0.0)))
    fn = sunset if kind == "sunset" else sunrise
    try:
        return int(fn(ob, date=d, tzinfo=TPE).timestamp())
    except ValueError:
        return None


def sun_azimuth(lat: float, lon: float, ts: float) -> float:
    return float(azimuth(Observer(latitude=lat, longitude=lon), to_utc(ts)))


def geometric_elevation(lat: float, lon: float, ts: float) -> float:
    return float(elevation(Observer(latitude=lat, longitude=lon), to_utc(ts), with_refraction=False))


def time_at_depression(lat: float, lon: float, ref_ts: int, depression_deg: float, setting: bool) -> int | None:
    target = -depression_deg
    lo, hi = (ref_ts - 3600, ref_ts + 5400) if setting else (ref_ts - 5400, ref_ts + 3600)

    def f(t: float) -> float:
        return geometric_elevation(lat, lon, t) - target

    flo, fhi = f(lo), f(hi)
    if flo == 0:
        return int(lo)
    if flo * fhi > 0:
        return None
    for _ in range(40):
        mid = (lo + hi) / 2
        fm = f(mid)
        if (fm > 0) == (flo > 0):
            lo, flo = mid, fm
        else:
            hi = mid
        if hi - lo < 1:
            break
    return int(round((lo + hi) / 2))


def depression_at(lat: float, lon: float, ts: float) -> float:
    return -geometric_elevation(lat, lon, ts)


def theta_max_rad(cloud_km: float, block_km: float, dist_km: float = 0.0) -> float:
    if cloud_km <= block_km:
        return dist_km / R_EARTH_KM
    return math.acos((R_EARTH_KM + block_km) / (R_EARTH_KM + cloud_km)) + dist_km / R_EARTH_KM


def ray_height_km(cloud_km: float, x_km: float, theta_local_rad: float) -> float:
    c = math.cos(x_km / R_EARTH_KM - theta_local_rad)
    if c <= 0:
        return math.inf
    return (R_EARTH_KM + cloud_km) * math.cos(theta_local_rad) / c - R_EARTH_KM


def moon_state(lat: float, lon: float, ts: float) -> tuple[float, float]:
    ob = Observer(latitude=lat, longitude=lon)
    dt = to_utc(ts)
    alt = float(astral.moon.elevation(ob, dt))
    age = float(astral.moon.phase(dt.date()))
    illum = (1.0 - math.cos(2.0 * math.pi * age / SYNODIC_DAYS)) / 2.0
    return alt, illum
