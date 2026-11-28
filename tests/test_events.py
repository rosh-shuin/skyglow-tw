from __future__ import annotations

import pytest

from skyglow.mathutil import interp_at
from skyglow.models.physics import paired_briers
from skyglow.verify import events, metrics


def test_contingency_scores_match_hand_calculation():
    s = events.scores(20, 10, 5, 65)
    assert s["pod"] == pytest.approx(0.8)
    assert s["far"] == pytest.approx(1 / 3)
    assert s["pofd"] == pytest.approx(10 / 75)
    assert s["csi"] == pytest.approx(20 / 35)
    assert s["bias"] == pytest.approx(1.2)
    assert s["pss"] == pytest.approx(0.8 - 10 / 75)
    assert s["hss"] == pytest.approx(0.625)
    assert s["ets"] == pytest.approx(12.5 / 27.5)


def test_sweep_finds_separating_threshold():
    p = [0.1, 0.2, 0.3, 0.6, 0.7, 0.9]
    y = [0, 0, 0, 1, 1, 1]
    rows, best = events.sweep(p, y, [1.0] * 6)
    assert len(rows) == len(events.THRESHOLDS)
    assert best["pss"] == pytest.approx(1.0)
    assert 0.3 < best["threshold"] <= 0.6


def test_economic_value_perfect_and_useless():
    y = [1, 0, 0, 0, 1, 0, 0, 0, 0, 0]
    perfect = events.economic_value([float(v) for v in y], y, [1.0] * 10)
    assert perfect and all(v["value"] == pytest.approx(1.0) for v in perfect.values())
    flat = events.economic_value([0.5] * 10, y, [1.0] * 10)
    assert all(v["value"] <= 1e-9 for v in flat.values())


def test_murphy_decomposition_adds_up_for_binned_forecasts():
    p = [0.1] * 10 + [0.9] * 10
    y = [1] + [0] * 9 + [1] * 8 + [0] * 2
    w = [1.0] * 20
    m = events.murphy(p, y, w)
    assert m["reliability"] - m["resolution"] + m["uncertainty"] == pytest.approx(metrics.brier(p, y, w))


def test_percentile_rank_and_timing():
    assert events.percentile_rank(5, [1, 2, 3, 4, 6]) == pytest.approx(0.8)
    assert events.percentile_rank(3, [3, 3]) == pytest.approx(0.5)
    assert events.percentile_rank(1, []) is None
    rows = [{"window_id": "a", "issue_time": 1, "y": 1, "peak_ts": 1000, "obs_peak_ts": 1000 + 300},
            {"window_id": "b", "issue_time": 1, "y": 1, "peak_ts": 1000, "obs_peak_ts": 1000 + 1500},
            {"window_id": "b", "issue_time": 2, "y": 1, "peak_ts": 1000, "obs_peak_ts": 1000 + 1500},
            {"window_id": "c", "issue_time": 1, "y": 0, "peak_ts": 1000, "obs_peak_ts": None}]
    t = events.timing(rows)
    assert t["n"] == 2 and t["hit_rate"] == pytest.approx(0.5) and t["median_err_min"] == pytest.approx(15.0)
    rows.append({"window_id": "b", "issue_time": 3, "y": 1, "peak_ts": 1000 + 1200, "obs_peak_ts": 1000 + 1500})
    assert events.timing(rows)["hit_rate"] == pytest.approx(1.0)


def test_interpolation_bridges_three_hour_steps_only():
    times = [0, 3600, 7200, 10800, 14400, 18000, 21600]
    vals = [0.0, None, None, 30.0, None, None, None]
    assert interp_at(times, vals, 3600) == pytest.approx(10.0)
    assert interp_at(times, vals, 10800) == pytest.approx(30.0)
    assert interp_at(times, vals, 14400) is None
    assert interp_at(times, [0.0, None, None, None, None, 50.0, None], 7200) is None


def test_paired_briers_do_not_punish_partial_members_for_hard_days():
    windows = [{"A": 0.0, "B": 0.1}, {"A": 0.0, "B": 0.1},
               {"A": 0.8, "B": 0.9, "C": 0.8}, {"A": 0.8, "B": 0.9, "C": 0.8}]
    b, n = paired_briers(windows, 2)
    assert b["A"] == pytest.approx(0.4) and b["B"] == pytest.approx(0.5)
    assert b["C"] == pytest.approx(0.4416667 - 0.0333333, abs=1e-6)
    assert n == {"A": 4, "B": 4, "C": 2}
    assert "C" not in paired_briers(windows, 3)[0]
