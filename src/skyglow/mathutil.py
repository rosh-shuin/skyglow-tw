from __future__ import annotations

import math
from bisect import bisect_right
from typing import Iterable, Sequence

R_EARTH_KM = 6371.0


def clip(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    z = math.exp(x)
    return z / (1.0 + z)


def logit(p: float, eps: float = 1e-3) -> float:
    p = clip(p, eps, 1.0 - eps)
    return math.log(p / (1.0 - p))


def ramp(x: float, x0: float, x1: float, y0: float, y1: float) -> float:
    if x1 == x0:
        return y1 if x >= x1 else y0
    t = clip((x - x0) / (x1 - x0), 0.0, 1.0)
    return y0 + t * (y1 - y0)


def interp_at(times: Sequence[int], values: Sequence[float | None], t: float,
              max_gap: float = 10800.0) -> float | None:
    n = len(times)
    if n == 0 or t < times[0] or t > times[-1]:
        return None
    i = bisect_right(times, t) - 1
    if times[i] == t and values[i] is not None:
        return float(values[i])
    lo = i
    while lo >= 0 and values[lo] is None:
        lo -= 1
    hi = i + 1
    while hi < n and values[hi] is None:
        hi += 1
    if lo < 0 or hi >= n or times[hi] - times[lo] > max_gap:
        return None
    w = (t - times[lo]) / (times[hi] - times[lo])
    return float(values[lo]) + w * (float(values[hi]) - float(values[lo]))


def weighted_mean(values: Iterable[float | None], weights: Iterable[float]) -> float | None:
    num = 0.0
    den = 0.0
    for v, w in zip(values, weights):
        if v is None or w <= 0:
            continue
        num += v * w
        den += w
    return num / den if den > 0 else None


def std(values: Iterable[float | None]) -> float:
    xs = [v for v in values if v is not None]
    if len(xs) < 2:
        return 0.0
    m = sum(xs) / len(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / len(xs))


def quantile(values: Iterable[float], q: float) -> float | None:
    xs = sorted(values)
    if not xs:
        return None
    pos = (len(xs) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def median(values: Iterable[float]) -> float | None:
    return quantile(values, 0.5)


def destination(lat: float, lon: float, az_deg: float, dist_km: float) -> tuple[float, float]:
    d = dist_km / R_EARTH_KM
    th = math.radians(az_deg)
    p1 = math.radians(lat)
    l1 = math.radians(lon)
    p2 = math.asin(math.sin(p1) * math.cos(d) + math.cos(p1) * math.sin(d) * math.cos(th))
    l2 = l1 + math.atan2(math.sin(th) * math.sin(d) * math.cos(p1), math.cos(d) - math.sin(p1) * math.sin(p2))
    return math.degrees(p2), (math.degrees(l2) + 540.0) % 360.0 - 180.0


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * R_EARTH_KM * math.asin(math.sqrt(a))


def snap(x: float, step: float) -> float:
    return round(round(x / step) * step, 4)
