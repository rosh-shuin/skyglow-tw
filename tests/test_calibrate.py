from __future__ import annotations

import math
import random

import pytest

from skyglow.models import calibrate


def test_solve():
    x = calibrate.solve([[2.0, 1.0], [1.0, 3.0]], [3.0, 5.0])
    assert x == [pytest.approx(0.8), pytest.approx(1.4)]


def test_fit_recovers_coefficients():
    rng = random.Random(1)
    xs, ys = [], []
    for _ in range(4000):
        a = rng.uniform(-3, 3)
        p = 1 / (1 + math.exp(-(-0.5 + 1.5 * a)))
        xs.append([1.0, a])
        ys.append(1 if rng.random() < p else 0)
    beta = calibrate.fit(xs, ys, [1.0] * len(xs), ridge=0.0)
    assert beta[0] == pytest.approx(-0.5, abs=0.15)
    assert beta[1] == pytest.approx(1.5, abs=0.15)


def test_sgd_moves_toward_label():
    beta = [0.0, 0.0]
    new = calibrate.sgd(beta, [[1.0, 1.0]], [1], [1.0], 0.5)
    assert calibrate.predict(new, [1.0, 1.0]) > 0.5


def test_vector_and_names():
    names = calibrate.feature_names("FIRE", ["mountain", "coast_west"])
    assert names[-1] == "type:mountain"
    row = {"score": 50.0, "lead_h": 12.0, "spread": 10.0, "phenomenon": "FIRE_SR", "ref_ts": 1795000000,
           "site_type": "mountain"}
    v = calibrate.vector(names, row)
    assert v[0] == 1.0 and v[1] == pytest.approx(0.0) and v[2] == 0.5 and v[3] == 0.1
    assert v[names.index("sunrise")] == 1.0 and v[-1] == 1.0


def test_rolling_oos_predicts_later_windows():
    rows = []
    rng = random.Random(3)
    for i in range(60):
        s = rng.uniform(5, 95)
        rows.append({"window_id": f"w{i}", "issue_time": i, "ref_ts": 1000 * i, "score": s, "lead_h": 6.0,
                     "spread": 5.0, "phenomenon": "FIRE_SS", "site_type": "x", "y": int(s > 50), "w": 1.0})
    names = calibrate.feature_names("FIRE", ["x"])
    oos = calibrate.rolling_oos(rows, names, 1.0)
    assert oos
    assert min(k[0] for k in oos) >= 30
    good = sum(1 for (i, wid), p in oos.items() if (p > 0.5) == (rows[i]["y"] == 1))
    assert good / len(oos) > 0.9
