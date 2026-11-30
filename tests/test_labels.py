from __future__ import annotations

import pytest

from skyglow import timeutil
from skyglow.label import fire_color, reports

SITES = {"s25160_121433", "s25177_121521"}


def test_parse_fire_and_sea_rows():
    d = reports.parse_row({"site_id": "s25160_121433", "phenomenon": "fire_ss", "date": "2026-11-18", "grade": "2",
                           "peak_time": "17:14"}, SITES)
    assert d["window_id"] == "s25160_121433|FIRE_SS|2026-11-18"
    assert d["occurred"] == 1
    assert timeutil.iso_local(d["peak_ts"]) == "2026-11-18T17:14+08:00"
    s = reports.parse_row({"site_id": "s25177_121521", "phenomenon": "SEA", "date": "2026-11-19", "hour": "6", "grade": "0"},
                          SITES)
    assert s["window_id"] == "s25177_121521|SEA|2026-11-19T06"
    assert s["occurred"] == 0


@pytest.mark.parametrize("row", [
    {"site_id": "nowhere", "phenomenon": "SEA", "date": "2026-11-19", "hour": "6", "grade": "1"},
    {"site_id": "s25177_121521", "phenomenon": "RAINBOW", "date": "2026-11-19", "grade": "1"},
    {"site_id": "s25177_121521", "phenomenon": "SEA", "date": "2026-11-19", "grade": "1"},
    {"site_id": "s25177_121521", "phenomenon": "FIRE_SS", "date": "2026-11-19", "grade": "5"},
])
def test_parse_rejects_bad_rows(row):
    with pytest.raises((ValueError, TypeError)):
        reports.parse_row(row, SITES)


def test_import_is_idempotent(conn, tmp_path):
    csv_path = tmp_path / "reports.csv"
    csv_path.write_text(
        "site_id,phenomenon,date,hour,grade,peak_time,positive_only,annotator,note\n"
        "s25160_121433,FIRE_SS,2026-11-18,,2,17:14,0,me,\n"
        "s25177_121521,SEA,2026-11-19,6,0,,,me,\n"
        "nowhere,SEA,2026-11-19,6,0,,,me,\n", encoding="utf-8")
    n, errors = reports.import_csv(conn, csv_path, SITES, 100, 1.0)
    assert n == 2 and len(errors) == 1 and "第 4 行" in errors[0]
    n2, _ = reports.import_csv(conn, csv_path, SITES, 200, 1.0)
    assert n2 == 0


def _image(path, color_top, color_bottom):
    from PIL import Image

    im = Image.new("RGB", (320, 180))
    for y in range(180):
        t = y / 179
        c = tuple(int(a + (b - a) * t) for a, b in zip(color_top, color_bottom))
        for x in range(320):
            im.putpixel((x, y), c)
    im.save(path)
    return path


def test_frame_features_rank_warm_sky(tmp_path):
    pytest.importorskip("PIL")
    from skyglow.label import image_features

    gray = image_features.frame_features(_image(tmp_path / "g.png", (120, 125, 130), (110, 112, 115)))
    warm = image_features.frame_features(_image(tmp_path / "w.png", (230, 90, 40), (180, 60, 120)))
    assert warm["warm_ratio"] > 0.9 > gray["warm_ratio"]
    assert warm["colorfulness"] > gray["colorfulness"] + 20


def test_grade_frames_finds_peak():
    cfg = {"min_mean_v": 0.04, "min_frames": 5, "fire_grade_thresholds": [0.03, 0.10, 0.25],
           "fire_min_colorfulness_gain": 5.0}
    frames = [{"ok": 1, "ts": 1000 + 120 * i, "mean_v": 0.4, "warm_ratio": w, "colorfulness": 20 + 100 * w}
              for i, w in enumerate([0.0, 0.01, 0.05, 0.2, 0.35, 0.15, 0.02])]
    res = fire_color.grade_frames(frames, 1000, cfg)
    assert res["grade"] == 3 and res["peak_ts"] == 1000 + 120 * 4
    flat = [dict(f, warm_ratio=0.0, colorfulness=20.0) for f in frames]
    assert fire_color.grade_frames(flat, 1000, cfg)["grade"] == 0
