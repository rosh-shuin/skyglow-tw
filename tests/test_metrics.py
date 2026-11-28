from __future__ import annotations

import pytest

from skyglow.verify import metrics


def test_brier_and_logloss():
    assert metrics.brier([0.2, 0.8], [0, 1]) == pytest.approx(0.04)
    assert metrics.logloss([0.5, 0.5], [0, 1]) == pytest.approx(0.6931, abs=1e-3)


def test_auc_cases():
    assert metrics.auc([0.1, 0.4, 0.6, 0.9], [0, 0, 1, 1]) == 1.0
    assert metrics.auc([0.9, 0.6, 0.4, 0.1], [0, 0, 1, 1]) == 0.0
    assert metrics.auc([0.5, 0.5], [0, 1]) == 0.5
    assert metrics.auc([0.3, 0.4], [1, 1]) is None


def test_average_precision_perfect():
    assert metrics.average_precision([0.9, 0.8, 0.2, 0.1], [1, 1, 0, 0]) == pytest.approx(1.0)


def test_ece_zero_when_calibrated():
    p = [0.25] * 4 + [0.75] * 4
    y = [1, 0, 0, 0, 1, 1, 1, 0]
    assert metrics.ece(p, y) == pytest.approx(0.0)


def test_bss_against_climatology():
    s = metrics.summarize([0.9, 0.1, 0.9, 0.1], [1, 0, 1, 0], None, [0.5] * 4)
    assert s["brier"] == pytest.approx(0.01)
    assert s["bss"] == pytest.approx(0.96)


def test_psi():
    ref = [i % 100 for i in range(1000)]
    assert metrics.psi(ref, ref) == pytest.approx(0.0)
    assert metrics.psi(ref, [80 + i % 20 for i in range(1000)]) > 0.25


def test_bootstrap_constant():
    mean, lo, hi = metrics.bootstrap_mean_ci([0.2] * 10, [1.0] * 10, n=50)
    assert mean == lo == hi == pytest.approx(0.2)
