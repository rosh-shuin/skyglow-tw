from __future__ import annotations

import colorsys
import math
from pathlib import Path


def frame_stats(path: Path | str, sky_box=(0.0, 0.0, 1.0, 0.5), size=(160, 90)) -> dict:
    from PIL import Image

    with Image.open(path) as im:
        im = im.convert("RGB")
        w, h = im.size
        x0, y0 = int(sky_box[0] * w), int(sky_box[1] * h)
        x1, y1 = max(int(sky_box[2] * w), x0 + 1), max(int(sky_box[3] * h), y0 + 1)
        small = im.crop((x0, y0, x1, y1)).resize(size)
        px = list(small.get_flattened_data() if hasattr(small, "get_flattened_data") else small.getdata())
    n = len(px)
    rg = [r - g for r, g, _ in px]
    yb = [0.5 * (r + g) - b for r, g, b in px]
    m_rg, m_yb = sum(rg) / n, sum(yb) / n
    s_rg = math.sqrt(sum((v - m_rg) ** 2 for v in rg) / n)
    s_yb = math.sqrt(sum((v - m_yb) ** 2 for v in yb) / n)
    colorfulness = math.sqrt(s_rg ** 2 + s_yb ** 2) + 0.3 * math.sqrt(m_rg ** 2 + m_yb ** 2)
    warm = 0
    vsum = 0.0
    for r, g, b in px:
        hue, sat, val = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        vsum += val
        deg = hue * 360.0
        if sat >= 0.35 and val >= 0.25 and (deg <= 50.0 or deg >= 280.0):
            warm += 1
    return {"colorfulness": colorfulness, "warm_ratio": warm / n, "mean_v": vsum / n}


def grade_frames(frames: list[dict], baseline_ts: int, cfg: dict) -> dict | None:
    good = [f for f in frames if f["ok"] and f["mean_v"] is not None and f["mean_v"] >= cfg["min_mean_v"]]
    if len(good) < cfg["min_frames"]:
        return None
    base = min(good, key=lambda f: abs(f["ts"] - baseline_ts))
    best = None
    for f in good:
        dw = f["warm_ratio"] - base["warm_ratio"]
        dm = f["colorfulness"] - base["colorfulness"]
        cand = (dw + dm / 100.0, dw, dm, f["ts"])
        if best is None or cand > best:
            best = cand
    _, dw, dm, ts = best
    t1, t2, t3 = cfg["fire_grade_thresholds"]
    if dm < cfg["fire_min_colorfulness_gain"] or dw < t1:
        grade = 0
    elif dw < t2:
        grade = 1
    elif dw < t3:
        grade = 2
    else:
        grade = 3
    return {"grade": grade, "occurred": int(grade >= 1), "peak_ts": ts if grade >= 1 else None, "warm_gain": dw,
            "colorfulness_gain": dm, "n_frames": len(good), "baseline_ts": base["ts"]}
