"""Camera judges: turn captured frames into 'did it happen' labels, and learn from spot checks.

Each phenomenon family has
  * a window feature vector computed per camera,
  * a provisional rule (hand-set thresholds, used until enough checked windows exist), and
  * a learned judge: logistic regression on the same features, fitted per camera against human
    labels (source 'report'), with k-fold out-of-fold predictions so its agreement is not in-sample.

Labels are written as source 'webcam' (火燒雲), 'webcam_sea' (雲海) or 'webcam_glaze' (琉璃光).
Whether they are used for calibration is decided elsewhere (backtest.allowed_sources): each source
must first agree with human reports on enough windows, unless the user opts out of that check.
"""
from __future__ import annotations

import math

from .. import db
from ..geo import sun
from ..models import calibrate
from . import fire_color

FAMILY_OF = {"FIRE_SS": "FIRE", "FIRE_SR": "FIRE", "SEA": "SEA", "GLAZE": "GLAZE"}
SOURCE = {"FIRE": "webcam", "SEA": "webcam_sea", "GLAZE": "webcam_glaze"}
NAMES = {
    "FIRE": ["warm_gain", "colorfulness_gain", "brightness_gain"],
    "SEA": ["sea_signal", "white_z", "edge_z", "contrast_z", "sat_z", "fog_share"],
    "GLAZE": ["glow_signal", "ground_v_z", "bright_z", "ground_warm"],
}
SEA_KEYS = (("ground", "white_frac"), ("ground", "edge"), ("global", "std_v"), ("global", "sat_mean"),
            ("global", "white_frac"), ("global", "edge"))
GLAZE_KEYS = (("ground", "mean_v"), ("ground", "bright_frac"), ("ground", "edge"))


def _get(f: dict, path) -> float | None:
    v = f
    for k in path:
        v = (v or {}).get(k)
    return None if v is None else float(v)


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    m = len(s) // 2
    return s[m] if len(s) % 2 else 0.5 * (s[m - 1] + s[m])


def robust(xs: list[float]) -> tuple[float, float] | None:
    if len(xs) < 5:
        return None
    med = _median(xs)
    mad = _median([abs(x - med) for x in xs]) * 1.4826
    return med, max(mad, 1e-3)


def frames_of(conn, window_id: str) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in conn.execute("SELECT * FROM frame WHERE window_id=? AND ok=1 ORDER BY ts", (window_id,)):
        d = dict(r)
        d["f"] = db.loads(d.get("features")) or {}
        out.setdefault(d["camera_id"], []).append(d)
    return out


class Baselines:
    """Per-camera robust medians of daytime (SEA) and night (GLAZE) frame statistics."""

    def __init__(self, conn, now: int, days: int = 30, min_frames: int = 30):
        self.conn, self.now, self.days, self.min_frames = conn, now, days, min_frames
        self.cache: dict[tuple, dict | None] = {}

    def get(self, camera_id: str, family: str) -> dict | None:
        key = (camera_id, family)
        if key not in self.cache:
            keys = SEA_KEYS if family == "SEA" else GLAZE_KEYS
            vals: dict[tuple, list[float]] = {k: [] for k in keys}
            n = 0
            for r in self.conn.execute(
                    """SELECT features FROM frame WHERE camera_id=? AND ok=1 AND features IS NOT NULL AND ts>=?
                    AND ts<=? AND phenomenon=?""",
                    (camera_id, self.now - self.days * 86400, self.now, family)):
                f = db.loads(r["features"]) or {}
                n += 1
                for k in keys:
                    v = _get(f, k)
                    if v is not None:
                        vals[k].append(v)
            if n < self.min_frames:
                self.cache[key] = None
            else:
                self.cache[key] = {k: robust(v) for k, v in vals.items()}
        return self.cache[key]


def _z(v: float | None, stat, cap: float = 10.0) -> float:
    if v is None or stat is None:
        return 0.0
    return max(-cap, min(cap, (v - stat[0]) / stat[1]))


def fire_vector(frames: list[dict], window: dict, base_min: int, cfg: dict) -> tuple[list[float], dict] | None:
    baseline = window["ref_ts"] - base_min if window["phenomenon"] == "FIRE_SS" else window["ref_ts"] + base_min
    res = fire_color.grade_frames(frames, baseline, cfg)
    if res is None:
        return None
    good = [f for f in frames if f.get("mean_v") is not None]
    base = min(good, key=lambda f: abs(f["ts"] - baseline))
    peak = max(good, key=lambda f: f["mean_v"])
    return [res["warm_gain"], res["colorfulness_gain"] / 100.0, peak["mean_v"] - base["mean_v"]], res


def sea_vector(frames: list[dict], window: dict, base: dict | None, lat: float, lon: float,
               min_alt: float, min_frames: int, fog_max_sky_sat: float = 0.12) -> list[float] | None:
    if base is None:
        return None
    day = [f for f in frames if sun.geometric_elevation(lat, lon, f["ts"]) >= min_alt]
    if len(day) < min_frames:
        return None
    sig, wz, ez, cz, sz, fog = [], [], [], [], [], 0
    for fr in day:
        f = fr["f"]
        w = _z(_get(f, ("ground", "white_frac")), base.get(("ground", "white_frac")))
        e = _z(_get(f, ("ground", "edge")), base.get(("ground", "edge")))
        c = _z(_get(f, ("global", "std_v")), base.get(("global", "std_v")))
        s = _z(_get(f, ("global", "sat_mean")), base.get(("global", "sat_mean")))
        gw = _z(_get(f, ("global", "white_frac")), base.get(("global", "white_frac")))
        ge = _z(_get(f, ("global", "edge")), base.get(("global", "edge")))
        sky_sat = _get(f, ("sky", "sat_mean"))
        # In cloud: the whole frame is grey, white and smooth — the sky too (a sea of clouds keeps a coloured sky).
        if sky_sat is not None and sky_sat < fog_max_sky_sat and gw >= 1.0 and ge <= -1.0:
            fog += 1
        sig.append(w - e)
        wz.append(w)
        ez.append(e)
        cz.append(c)
        sz.append(s)
    return [max(sig), _median(wz), _median(ez), _median(cz), _median(sz), fog / len(day)]


def glaze_vector(frames: list[dict], base: dict | None, min_frames: int) -> list[float] | None:
    if base is None or len(frames) < min_frames:
        return None
    sig, vz, bz, warm = [], [], [], []
    for fr in frames:
        f = fr["f"]
        v = _z(_get(f, ("ground", "mean_v")), base.get(("ground", "mean_v")))
        b = _z(_get(f, ("ground", "bright_frac")), base.get(("ground", "bright_frac")))
        sig.append(v - max(b, 0.0))
        vz.append(v)
        bz.append(b)
        warm.append(_get(f, ("ground", "warm_ratio")) or 0.0)
    return [max(sig), _median(vz), _median(bz), _median(warm)]


def rule(family: str, vec: list[float], extra: dict | None, cfg: dict) -> tuple[int, int | None]:
    """Provisional thresholds (scoring.yaml labels.rules). Returns (occurred, grade)."""
    r = cfg.get("rules") or {}
    if family == "FIRE":
        return extra["occurred"], extra["grade"]
    if family == "SEA":
        sea = r.get("sea", {})
        if vec[5] >= float(sea.get("max_fog_share", 0.5)) or vec[0] < float(sea.get("min_signal", 3.0)):
            return 0, 0
        return 1, 2 if vec[0] >= float(sea.get("strong_signal", 5.0)) else 1
    glaze = r.get("glaze", {})
    if vec[0] < float(glaze.get("min_signal", 3.0)):
        return 0, 0
    return 1, 2 if vec[0] >= float(glaze.get("strong_signal", 5.0)) else 1


class Context:
    def __init__(self, conn, settings, now: int):
        self.conn, self.settings, self.now = conn, settings, now
        self.cfg = settings.scoring["labels"]
        self.base = Baselines(conn, now, int(self.cfg.get("baseline_days", 30)), int(self.cfg.get("baseline_min_frames", 30)))
        self.sites = {s.id: s for s in settings.sites}
        self.models = (db.loads(db.get_meta(conn, "judges")) or {})
        ccfg = (settings.camera_cfg or {}).get("capture") or {}
        self.min_alt = float(ccfg.get("sea_min_sun_alt_deg", -3.0))
        self.base_min = int(settings.scoring["fire"]["capture_baseline_min"] * 60)


def window_vector(ctx: Context, window: dict, camera_id: str, frames: list[dict]):
    fam = FAMILY_OF[window["phenomenon"]]
    site = ctx.sites.get(window["site_id"])
    min_frames = int(ctx.cfg.get("min_frames", 5)) if fam == "FIRE" else int(ctx.cfg.get("min_frames_hourly", 3))
    if fam == "FIRE":
        out = fire_vector(frames, window, ctx.base_min, ctx.cfg)
        return (out[0], out[1]) if out else (None, None)
    base = ctx.base.get(camera_id, fam)
    if fam == "SEA":
        fog_sat = float(((ctx.cfg.get("rules") or {}).get("sea") or {}).get("fog_max_sky_sat", 0.12))
        return sea_vector(frames, window, base, site.lat, site.lon, ctx.min_alt, min_frames, fog_sat), None
    return glaze_vector(frames, base, min_frames), None


def predict(model: dict, vec: list[float]) -> float:
    x = [1.0] + [(v - m) / s for v, m, s in zip(vec, model["mean"], model["std"])]
    return calibrate.predict(model["beta"], x)


def judge(ctx: Context, window: dict) -> dict | None:
    fam = FAMILY_OF[window["phenomenon"]]
    per = []
    for cam_id, frames in frames_of(ctx.conn, window["window_id"]).items():
        vec, extra = window_vector(ctx, window, cam_id, frames)
        if vec is None:
            continue
        model = ((ctx.models.get(fam) or {}).get(cam_id))
        if model:
            p = model.get("oof", {}).get(window["window_id"])
            p = predict(model, vec) if p is None else p
            occ = int(p >= 0.5)
            grade = (max(1, (extra or {}).get("grade") or 1) if fam == "FIRE" else 1) if occ else 0
            per.append({"camera": cam_id, "p": p, "occurred": occ, "grade": grade, "how": "learned",
                        "quality": model["cv_acc"], "extra": extra})
        else:
            occ, grade = rule(fam, vec, extra, ctx.cfg)
            per.append({"camera": cam_id, "p": 0.75 if occ else 0.25, "occurred": occ, "grade": grade, "how": "rule",
                        "quality": float(ctx.cfg.get("rule_quality", 0.3)), "extra": extra})
    if not per:
        return None
    best = max(per, key=lambda d: d["p"])
    peak = (best.get("extra") or {}).get("peak_ts") if best["occurred"] else None
    note = "; ".join(f"{d['camera']}:{d['how']} p={d['p']:.2f}" for d in per)
    return {"source": SOURCE[fam], "occurred": best["occurred"], "grade": best["grade"], "peak_ts": peak,
            "quality": max(d["quality"] for d in per), "annotator": f"{best['how']}:{best['camera']}", "note": note,
            "p": best["p"], "cameras": per}


def label_windows(conn, settings, now: int, days: float = 3.0) -> int:
    ctx = Context(conn, settings, now)
    delay = int(float(ctx.cfg.get("delay_min", 30)) * 60)
    rows = conn.execute(
        """SELECT * FROM event_window w WHERE w.end_ts<=? AND w.end_ts>=?
        AND EXISTS (SELECT 1 FROM frame f WHERE f.window_id=w.window_id AND f.ok=1)""",
        (now - delay, now - int(days * 86400))).fetchall()
    n = 0
    for w in rows:
        res = judge(ctx, dict(w))
        if res is None:
            continue
        conn.execute(
            """INSERT OR REPLACE INTO label(window_id, source, site_id, phenomenon, target_key, occurred, grade, peak_ts,
            quality, positive_only, annotator, note, created_at) VALUES (?,?,?,?,?,?,?,?,?,0,?,?,?)""",
            (w["window_id"], res["source"], w["site_id"], w["phenomenon"], w["target_key"], res["occurred"],
             res["grade"], res["peak_ts"], res["quality"], res["annotator"], res["note"][:500], now))
        n += 1
    conn.commit()
    return n


def _folds(n: int, k: int) -> list[list[int]]:
    return [list(range(i, n, k)) for i in range(k)]


def fit_all(conn, settings, now: int, days: int = 365) -> dict:
    """Nightly: per family and camera, fit the learned judge against human reports."""
    ctx = Context(conn, settings, now)
    ctx.models = {}
    min_n = int(ctx.cfg.get("judge_min_windows", 20))
    min_class = int(ctx.cfg.get("judge_min_per_class", 5))
    ridge = float(ctx.cfg.get("judge_ridge", 1.0))
    reports = conn.execute(
        """SELECT l.window_id, l.occurred, w.* FROM label l JOIN event_window w ON w.window_id=l.window_id
        WHERE l.source='report' AND l.positive_only=0 AND w.end_ts>=?""", (now - days * 86400,)).fetchall()
    data: dict[tuple, list] = {}
    for r in reports:
        w = dict(r)
        for cam_id, frames in frames_of(conn, w["window_id"]).items():
            vec, _ = window_vector(ctx, w, cam_id, frames)
            if vec is not None:
                data.setdefault((FAMILY_OF[w["phenomenon"]], cam_id), []).append((w["window_id"], vec, int(r["occurred"])))
    models: dict = {}
    summary: dict = {}
    for (fam, cam_id), items in data.items():
        y = [it[2] for it in items]
        npos = sum(y)
        info = {"n": len(items), "n_pos": npos}
        if len(items) < min_n or npos < min_class or len(items) - npos < min_class:
            summary.setdefault(fam, {})[cam_id] = {**info, "status": "waiting for checked windows"}
            continue
        k = len(NAMES[fam])
        mean = [sum(it[1][j] for it in items) / len(items) for j in range(k)]
        std = [max(1e-6, math.sqrt(sum((it[1][j] - mean[j]) ** 2 for it in items) / len(items))) for j in range(k)]
        x = [[1.0] + [(it[1][j] - mean[j]) / std[j] for j in range(k)] for it in items]
        oof: dict[str, float] = {}
        for fold in _folds(len(items), min(5, npos, len(items) - npos)):
            hold = set(fold)
            tx = [x[i] for i in range(len(x)) if i not in hold]
            ty = [y[i] for i in range(len(x)) if i not in hold]
            beta = calibrate.fit(tx, ty, [1.0] * len(tx), ridge)
            for i in fold:
                oof[items[i][0]] = calibrate.predict(beta, x[i])
        acc = sum(1 for it in items if int(oof[it[0]] >= 0.5) == it[2]) / len(items)
        beta = calibrate.fit(x, y, [1.0] * len(x), ridge)
        models.setdefault(fam, {})[cam_id] = {"names": NAMES[fam], "mean": mean, "std": std, "beta": beta,
                                              "cv_acc": round(acc, 4), "trained_at": now, "oof": oof, **info}
        summary.setdefault(fam, {})[cam_id] = {**info, "cv_acc": round(acc, 4),
                                               "status": "learned" if acc >= float(ctx.cfg.get("judge_min_accuracy", 0.85))
                                               else "learned, below accuracy bar"}
    db.set_meta(conn, "judges", db.dumps(models))
    db.set_meta(conn, "judges_summary", db.dumps(summary))
    conn.commit()
    return summary
