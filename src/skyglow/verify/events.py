from __future__ import annotations

THRESHOLDS = tuple(round(0.05 * i, 2) for i in range(1, 20))
ALPHAS = (0.05, 0.1, 0.2, 0.3, 0.5)


def table(p, y, w, threshold: float) -> tuple[float, float, float, float]:
    a = b = c = d = 0.0
    for pi, yi, wi in zip(p, y, w):
        if pi >= threshold:
            if yi:
                a += wi
            else:
                b += wi
        elif yi:
            c += wi
        else:
            d += wi
    return a, b, c, d


def scores(a: float, b: float, c: float, d: float) -> dict:
    n = a + b + c + d
    pod = a / (a + c) if a + c > 0 else None
    pofd = b / (b + d) if b + d > 0 else None
    random_hits = (a + b) * (a + c) / n if n > 0 else 0.0
    ets_den = a + b + c - random_hits
    hss_den = (a + c) * (c + d) + (a + b) * (b + d)
    return {
        "hits": a, "false_alarms": b, "misses": c, "correct_negatives": d,
        "pod": pod,
        "far": b / (a + b) if a + b > 0 else None,
        "pofd": pofd,
        "csi": a / (a + b + c) if a + b + c > 0 else None,
        "bias": (a + b) / (a + c) if a + c > 0 else None,
        "ets": (a - random_hits) / ets_den if ets_den != 0 else None,
        "pss": pod - pofd if pod is not None and pofd is not None else None,
        "hss": 2 * (a * d - b * c) / hss_den if hss_den > 0 else None,
        "orss": (a * d - b * c) / (a * d + b * c) if a * d + b * c > 0 else None,
    }


def sweep(p, y, w, thresholds=THRESHOLDS) -> tuple[list[dict], dict | None]:
    rows = []
    for t in thresholds:
        s = scores(*table(p, y, w, t))
        s["threshold"] = t
        rows.append(s)
    valid = [r for r in rows if r["pss"] is not None]
    return rows, max(valid, key=lambda r: r["pss"]) if valid else None


def economic_value(p, y, w, alphas=ALPHAS, thresholds=THRESHOLDS) -> dict:
    total = sum(w)
    if total <= 0:
        return {}
    base = sum(wi for yi, wi in zip(y, w) if yi) / total
    if base <= 0 or base >= 1:
        return {}
    out = {}
    for alpha in alphas:
        e_clim = min(alpha, base)
        e_perfect = alpha * base
        if e_clim <= e_perfect:
            continue
        best = None
        for t in thresholds:
            a, b, c, d = table(p, y, w, t)
            hit = a / (a + c) if a + c > 0 else 0.0
            false = b / (b + d) if b + d > 0 else 0.0
            e_fcst = alpha * (hit * base + false * (1 - base)) + (1 - hit) * base
            v = (e_clim - e_fcst) / (e_clim - e_perfect)
            if best is None or v > best[0]:
                best = (v, t)
        out[str(alpha)] = {"value": best[0], "threshold": best[1]}
    return out


def murphy(p, y, w, bins: int = 10) -> dict | None:
    total = sum(w)
    if total <= 0:
        return None
    obar = sum(yi * wi for yi, wi in zip(y, w)) / total
    rel = res = 0.0
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        sel = [(pi, yi, wi) for pi, yi, wi in zip(p, y, w) if lo <= pi < hi or (b == bins - 1 and pi >= 1.0)]
        nk = sum(s[2] for s in sel)
        if nk <= 0:
            continue
        pk = sum(s[0] * s[2] for s in sel) / nk
        ok = sum(s[1] * s[2] for s in sel) / nk
        rel += nk * (pk - ok) ** 2
        res += nk * (ok - obar) ** 2
    return {"reliability": rel / total, "resolution": res / total, "uncertainty": obar * (1 - obar)}


def percentile_rank(value: float, population: list[float]) -> float | None:
    if not population:
        return None
    below = sum(1 for v in population if v < value)
    equal = sum(1 for v in population if v == value)
    return (below + 0.5 * equal) / len(population)


def timing(rows: list[dict], minutes: float = 10.0) -> dict:
    """Peak-time check on observed events, one forecast per window: the last one issued before it started."""
    last: dict = {}
    for r in rows:
        if r.get("y") == 1 and r.get("obs_peak_ts") and r.get("peak_ts"):
            cur = last.get(r["window_id"])
            if cur is None or r["issue_time"] > cur["issue_time"]:
                last[r["window_id"]] = r
    errs = sorted(abs(r["obs_peak_ts"] - r["peak_ts"]) / 60.0 for r in last.values())
    if not errs:
        return {"n": 0}
    mid = len(errs) // 2
    med = errs[mid] if len(errs) % 2 else (errs[mid - 1] + errs[mid]) / 2
    return {"n": len(errs), "within_min": minutes, "hit_rate": sum(1 for e in errs if e <= minutes) / len(errs),
            "median_err_min": med}


def summary(p, y, w) -> dict:
    rows, best = sweep(p, y, w)
    return {"best": best, "value": economic_value(p, y, w), "murphy": murphy(p, y, w),
            "sweep": [{k: r[k] for k in ("threshold", "pod", "far", "csi", "pss", "bias")} for r in rows]}
