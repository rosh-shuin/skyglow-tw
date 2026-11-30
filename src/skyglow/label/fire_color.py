"""Fire grade from a window's frames: the warmest, most colourful frame against the one nearest the baseline time."""
from __future__ import annotations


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
