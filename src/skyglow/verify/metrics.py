from __future__ import annotations

import math
import random


def _w(w, n):
    return list(w) if w is not None else [1.0] * n


def brier(p, y, w=None) -> float | None:
    w = _w(w, len(p))
    s = sum(w)
    if s <= 0:
        return None
    return sum(wi * (pi - yi) ** 2 for pi, yi, wi in zip(p, y, w)) / s


def logloss(p, y, w=None, eps: float = 1e-4) -> float | None:
    w = _w(w, len(p))
    s = sum(w)
    if s <= 0:
        return None
    total = 0.0
    for pi, yi, wi in zip(p, y, w):
        q = min(max(pi, eps), 1 - eps)
        total -= wi * (yi * math.log(q) + (1 - yi) * math.log(1 - q))
    return total / s


def auc(p, y, w=None) -> float | None:
    w = _w(w, len(p))
    pos_w = sum(wi for yi, wi in zip(y, w) if yi == 1)
    neg_w = sum(wi for yi, wi in zip(y, w) if yi == 0)
    if pos_w <= 0 or neg_w <= 0:
        return None
    rows = sorted(zip(p, y, w), key=lambda t: t[0])
    num = 0.0
    cum_neg = 0.0
    i = 0
    while i < len(rows):
        j = i
        while j < len(rows) and rows[j][0] == rows[i][0]:
            j += 1
        gpos = sum(r[2] for r in rows[i:j] if r[1] == 1)
        gneg = sum(r[2] for r in rows[i:j] if r[1] == 0)
        num += gpos * (cum_neg + 0.5 * gneg)
        cum_neg += gneg
        i = j
    return num / (pos_w * neg_w)


def average_precision(p, y, w=None) -> float | None:
    w = _w(w, len(p))
    total_pos = sum(wi for yi, wi in zip(y, w) if yi == 1)
    if total_pos <= 0:
        return None
    rows = sorted(zip(p, y, w), key=lambda t: -t[0])
    tp = fp = 0.0
    ap = 0.0
    prev_recall = 0.0
    i = 0
    while i < len(rows):
        j = i
        while j < len(rows) and rows[j][0] == rows[i][0]:
            j += 1
        for _, yi, wi in rows[i:j]:
            if yi == 1:
                tp += wi
            else:
                fp += wi
        recall = tp / total_pos
        precision = tp / (tp + fp) if tp + fp > 0 else 0.0
        ap += (recall - prev_recall) * precision
        prev_recall = recall
        i = j
    return ap


def reliability(p, y, w=None, bins: int = 10) -> list[dict]:
    w = _w(w, len(p))
    out = []
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        sel = [(pi, yi, wi) for pi, yi, wi in zip(p, y, w) if lo <= pi < hi or (b == bins - 1 and pi >= 1.0)]
        sw = sum(s[2] for s in sel)
        if sw > 0:
            out.append({"lo": lo, "hi": hi, "n": len(sel), "w": sw,
                        "mean_p": sum(s[0] * s[2] for s in sel) / sw, "freq": sum(s[1] * s[2] for s in sel) / sw})
    return out


def ece(p, y, w=None, bins: int = 10) -> float | None:
    rel = reliability(p, y, w, bins)
    tot = sum(r["w"] for r in rel)
    if tot <= 0:
        return None
    return sum(r["w"] / tot * abs(r["mean_p"] - r["freq"]) for r in rel)


def precision_recall(p, y, w=None, threshold: float = 0.5) -> tuple[float | None, float | None]:
    w = _w(w, len(p))
    tp = sum(wi for pi, yi, wi in zip(p, y, w) if pi >= threshold and yi == 1)
    fp = sum(wi for pi, yi, wi in zip(p, y, w) if pi >= threshold and yi == 0)
    fn = sum(wi for pi, yi, wi in zip(p, y, w) if pi < threshold and yi == 1)
    precision = tp / (tp + fp) if tp + fp > 0 else None
    recall = tp / (tp + fn) if tp + fn > 0 else None
    return precision, recall


def summarize(p, y, w, clim) -> dict:
    b = brier(p, y, w)
    bc = brier(clim, y, w)
    prec, rec = precision_recall(p, y, w)
    return {
        "n": len(p),
        "brier": b,
        "brier_clim": bc,
        "bss": None if b is None or not bc else 1.0 - b / bc,
        "logloss": logloss(p, y, w),
        "auc": auc(p, y, w),
        "pr_auc": average_precision(p, y, w),
        "ece": ece(p, y, w),
        "reliability": reliability(p, y, w),
        "precision": prec,
        "recall": rec,
    }


def psi(reference, current, bins: int = 10, lo: float = 0.0, hi: float = 100.0, eps: float = 1e-4) -> float | None:
    if not reference or not current:
        return None

    def hist(xs):
        counts = [0] * bins
        for x in xs:
            i = int((x - lo) / (hi - lo) * bins)
            counts[min(bins - 1, max(0, i))] += 1
        return [c / len(xs) for c in counts]

    a, e = hist(current), hist(reference)
    return sum((ai - ei) * math.log((ai + eps) / (ei + eps)) for ai, ei in zip(a, e))


def bootstrap_mean_ci(values, weights, n: int = 1000, seed: int = 7, level: float = 0.95):
    k = len(values)
    if k == 0:
        return None, None, None
    rng = random.Random(seed)
    stats = []
    for _ in range(n):
        idx = [rng.randrange(k) for _ in range(k)]
        sw = sum(weights[i] for i in idx)
        stats.append(sum(values[i] * weights[i] for i in idx) / sw if sw > 0 else 0.0)
    stats.sort()
    a = (1 - level) / 2
    mean = sum(v * wt for v, wt in zip(values, weights)) / sum(weights)
    return mean, stats[int(a * n)], stats[min(n - 1, int((1 - a) * n))]
