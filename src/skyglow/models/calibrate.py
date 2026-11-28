from __future__ import annotations

import math

from .. import db
from ..features import background as aux
from ..mathutil import logit, sigmoid
from ..timeutil import day_of_year

BASE = ("bias", "logit_s", "lead", "spread", "sin_doy", "cos_doy")
AUX_NAMES = tuple(f"aux:{n}" for n in aux.NAMES)


def feature_names(family: str, site_types) -> list[str]:
    names = list(BASE)
    if family == "FIRE":
        names.append("sunrise")
    types = sorted(set(site_types))
    names += [f"type:{t}" for t in types[1:]]
    return names


def vector(names: list[str], row: dict) -> list[float]:
    ang = 2.0 * math.pi * day_of_year(row["ref_ts"]) / 365.25
    base = {
        "bias": 1.0,
        "logit_s": logit(row["score"] / 100.0, 0.005),
        "lead": row["lead_h"] / 24.0,
        "spread": row["spread"] / 100.0,
        "sin_doy": math.sin(ang),
        "cos_doy": math.cos(ang),
        "sunrise": 1.0 if row["phenomenon"] == "FIRE_SR" else 0.0,
    }
    extra = row.get("aux") or {}
    out = []
    for n in names:
        if n.startswith("type:"):
            out.append(1.0 if row.get("site_type") == n[5:] else 0.0)
        elif n.startswith("aux:"):
            k = n[4:]
            out.append(float(extra.get(k, aux.DEFAULTS.get(k, 0.0))))
        else:
            out.append(base[n])
    return out


def predict(beta: list[float], x: list[float]) -> float:
    return sigmoid(sum(b * v for b, v in zip(beta, x)))


def solve(a: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(m[r][c]))
        if abs(m[piv][c]) < 1e-12:
            raise ValueError("singular system")
        m[c], m[piv] = m[piv], m[c]
        for r in range(c + 1, n):
            f = m[r][c] / m[c][c]
            if f:
                for k in range(c, n + 1):
                    m[r][k] -= f * m[c][k]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (m[r][n] - sum(m[r][k] * x[k] for k in range(r + 1, n))) / m[r][r]
    return x


def fit(x: list[list[float]], y: list[int], w: list[float], ridge: float = 1.0, iters: int = 60,
        tol: float = 1e-9) -> list[float]:
    k = len(x[0])
    beta = [0.0] * k
    for _ in range(iters):
        h = [[0.0] * k for _ in range(k)]
        g = [0.0] * k
        for xi, yi, wi in zip(x, y, w):
            p = predict(beta, xi)
            r = wi * (yi - p)
            s = wi * p * (1.0 - p)
            for a in range(k):
                g[a] += r * xi[a]
                sa = s * xi[a]
                row = h[a]
                for c in range(a, k):
                    row[c] += sa * xi[c]
        for a in range(k):
            for c in range(a):
                h[a][c] = h[c][a]
        for a in range(1, k):
            h[a][a] += ridge
            g[a] -= ridge * beta[a]
        h[0][0] += 1e-6
        step = solve(h, g)
        beta = [b + s for b, s in zip(beta, step)]
        if max(abs(s) for s in step) < tol:
            break
    return beta


def sgd(beta: list[float], x: list[list[float]], y: list[int], w: list[float], lr: float,
        ridge: float = 0.0) -> list[float]:
    beta = list(beta)
    for xi, yi, wi in zip(x, y, w):
        p = predict(beta, xi)
        for a in range(len(beta)):
            reg = ridge * beta[a] if a > 0 else 0.0
            beta[a] += lr * (wi * (yi - p) * xi[a] - reg)
    return beta


class Calibrator:
    def __init__(self, row):
        self.version = row["model_version"]
        self.kind = row["kind"]
        params = db.loads(row["params"]) or {}
        self.names = params.get("names")
        self.beta = params.get("beta")
        self.anchor = params.get("anchor", self.version)

    @property
    def calibrated(self) -> bool:
        return self.kind == "logistic" and bool(self.beta)

    def prob(self, row: dict) -> float | None:
        if not self.calibrated:
            return None
        return predict(self.beta, vector(self.names, row))

    def eval_prob(self, row: dict) -> float:
        p = self.prob(row)
        return row["score"] / 100.0 if p is None else p


def rolling_oos(rows: list[dict], names: list[str], ridge: float, blocks: int = 5,
                min_class: int = 5) -> dict[tuple[int, str], float]:
    order: dict[str, int] = {}
    for r in rows:
        order[r["window_id"]] = min(order.get(r["window_id"], r["ref_ts"]), r["ref_ts"])
    wins = sorted(order, key=order.get)
    n = len(wins)
    start = n // 2
    size = max(1, (n - start + blocks - 1) // blocks)
    out: dict[tuple[int, str], float] = {}
    i = start
    while i < n:
        train_ids = set(wins[:i])
        test_ids = set(wins[i:i + size])
        train = [r for r in rows if r["window_id"] in train_ids]
        pos = sum(1 for r in train if r["y"] == 1)
        if pos >= min_class and len(train) - pos >= min_class:
            beta = fit([vector(names, r) for r in train], [r["y"] for r in train], [r["w"] for r in train], ridge)
            for r in rows:
                if r["window_id"] in test_ids:
                    out[(r["issue_time"], r["window_id"])] = predict(beta, vector(names, r))
        i += size
    return out
