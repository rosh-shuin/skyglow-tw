"""Per-frame image statistics used by the camera judges.

Every region is resized to a fixed grid first, so the numbers do not depend on camera resolution.
Colourfulness is Hasler and Suesstrunk's metric; a pixel is warm when saturated and red to orange or magenta.
"""
from __future__ import annotations

import colorsys
import math
from pathlib import Path

SKY_BOX = (0.0, 0.0, 1.0, 0.45)
GROUND_BOX = (0.0, 0.55, 1.0, 1.0)


def region_stats(im, box, size=(160, 90)) -> dict:
    w, h = im.size
    x0, y0 = int(box[0] * w), int(box[1] * h)
    x1, y1 = max(int(box[2] * w), x0 + 1), max(int(box[3] * h), y0 + 1)
    small = im.crop((x0, y0, x1, y1)).resize(size)
    px = list(small.getdata()) if not hasattr(small, "get_flattened_data") else list(small.get_flattened_data())
    n = len(px)
    rg = [r - g for r, g, b in px]
    yb = [0.5 * (r + g) - b for r, g, b in px]
    m_rg, m_yb = sum(rg) / n, sum(yb) / n
    s_rg = math.sqrt(sum((v - m_rg) ** 2 for v in rg) / n)
    s_yb = math.sqrt(sum((v - m_yb) ** 2 for v in yb) / n)
    colorfulness = math.sqrt(s_rg ** 2 + s_yb ** 2) + 0.3 * math.sqrt(m_rg ** 2 + m_yb ** 2)
    warm = white = bright = 0
    vals, sats = [], []
    for r, g, b in px:
        hue, sat, val = colorsys.rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        vals.append(val)
        sats.append(sat)
        deg = hue * 360.0
        if sat >= 0.35 and val >= 0.25 and (deg <= 50.0 or deg >= 280.0):
            warm += 1
        if sat < 0.15 and val > 0.65:
            white += 1
        if val > 0.9:
            bright += 1
    mean_v = sum(vals) / n
    std_v = math.sqrt(sum((v - mean_v) ** 2 for v in vals) / n)
    cols, rows = size
    edge_sum, edge_n = 0.0, 0
    for y in range(rows):
        base = y * cols
        for x in range(cols):
            v = vals[base + x]
            if x + 1 < cols:
                edge_sum += abs(v - vals[base + x + 1])
                edge_n += 1
            if y + 1 < rows:
                edge_sum += abs(v - vals[base + cols + x])
                edge_n += 1
    return {"colorfulness": colorfulness, "warm_ratio": warm / n, "mean_v": mean_v, "std_v": std_v,
            "sat_mean": sum(sats) / n, "white_frac": white / n, "bright_frac": bright / n,
            "edge": edge_sum / edge_n if edge_n else 0.0}


def frame_features(path: Path | str, sky_box=SKY_BOX, ground_box=GROUND_BOX) -> dict:
    from PIL import Image

    with Image.open(path) as im:
        im = im.convert("RGB")
        sky = region_stats(im, sky_box)
        ground = region_stats(im, ground_box)
        whole = region_stats(im, (0.0, 0.0, 1.0, 1.0))
    return {"colorfulness": sky["colorfulness"], "warm_ratio": sky["warm_ratio"], "mean_v": sky["mean_v"],
            "sky": sky, "ground": ground,
            "global": {"std_v": whole["std_v"], "sat_mean": whole["sat_mean"], "edge": whole["edge"],
                       "white_frac": whole["white_frac"], "mean_v": whole["mean_v"]}}


def sky_score(path: Path | str) -> float:
    """Share of the upper frame that looks like open sky (bright, smooth) — ranks discovery candidates."""
    from PIL import Image

    with Image.open(path) as im:
        im = im.convert("RGB")
        top = region_stats(im, (0.0, 0.0, 1.0, 0.35), size=(64, 24))
    smooth = max(0.0, 1.0 - top["edge"] / 0.08)
    return round(min(1.0, top["mean_v"] / 0.6) * smooth, 3)
