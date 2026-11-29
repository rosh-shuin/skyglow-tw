from __future__ import annotations

import math
import random

from .. import db, timeutil
from ..features import fire, glaze, sea
from ..geo import sun
from ..mathutil import clip, median, quantile, std, weighted_mean
from . import registry
from .calibrate import Calibrator


def model_weights(settings, params: dict) -> dict[str, float]:
    w = {m["id"]: float(m.get("weight", 1.0)) for m in settings.models["models"]}
    prov = settings.models.get("providers") or {}
    if prov.get("meteoblue"):
        w["meteoblue"] = float(prov["meteoblue"].get("weight", 1.0))
    if prov.get("cwa_wrf"):
        w[prov["cwa_wrf"].get("model", "cwa_wrf3")] = float(prov["cwa_wrf"].get("weight", 1.0))
    for k, v in (params.get("model_weights") or {}).items():
        if k in w:
            w[k] = float(v)
    return w


def shadow_members(settings) -> set[str]:
    """Members that are scored and stored, but left out of the published score until backtests show that adding
    them lowers the Brier score (see `evaluate_shadows`)."""
    out = {m["id"] for m in settings.models["models"] if m.get("shadow")}
    prov = settings.models.get("providers") or {}
    if prov.get("meteoblue") and prov["meteoblue"].get("shadow", True):
        out.add("meteoblue")
    if prov.get("cwa_wrf") and prov["cwa_wrf"].get("shadow", True):
        out.add(prov["cwa_wrf"].get("model", "cwa_wrf3"))
    return out


def is_active(name: str, shadows: set[str], params: dict) -> bool:
    return name not in shadows or bool(((params.get("shadow") or {}).get(name) or {}).get("active"))


def paired_briers(per_window: list[dict[str, float]], min_n: int) -> tuple[dict[str, float], dict[str, int]]:
    """Brier per member, compared on matched windows.

    A member that only covers some windows (meteoblue) is judged against the other members on the
    same windows, then put on the common scale; equals the plain Brier when every member covers
    every window.
    """
    refs = [sum(e.values()) / len(e) for e in per_window if e]
    if not refs:
        return {}, {}
    base = sum(refs) / len(refs)
    diffs: dict[str, list[float]] = {}
    for e in per_window:
        if not e:
            continue
        r = sum(e.values()) / len(e)
        for m, v in e.items():
            diffs.setdefault(m, []).append(v - r)
    counts = {m: len(v) for m, v in diffs.items()}
    return {m: base + sum(v) / len(v) for m, v in diffs.items() if len(v) >= min_n}, counts


def weight_gaps(per_window: list[dict[str, float]], days: list[str], briers: dict[str, float], n_boot: int = 1000,
                ci: float = 0.95, seed: int = 0) -> dict[str, list[float]]:
    """Each member's Brier gap to the best member on the windows both cover, [mean, low, high], the interval from
    resampling whole days: windows of one morning share the weather and are not independent (2026-11-29: 24 of the 46
    sunrise windows came from one morning)."""
    if not briers:
        return {}
    best = min(briers, key=briers.get)
    rng = random.Random(seed)
    out: dict[str, list[float]] = {best: [0.0, 0.0, 0.0]}
    for m in briers:
        if m == best:
            continue
        by_day: dict[str, list[float]] = {}
        for e, d in zip(per_window, days):
            if m in e and best in e:
                by_day.setdefault(d, []).append(e[m] - e[best])
        if not by_day:
            continue
        tot = [sum(v) for v in by_day.values()]
        cnt = [len(v) for v in by_day.values()]
        k = len(tot)
        boots = []
        for _ in range(n_boot):
            idx = [rng.randrange(k) for _ in range(k)]
            boots.append(sum(tot[i] for i in idx) / sum(cnt[i] for i in idx))
        boots.sort()
        lo = boots[int((1 - ci) / 2 * n_boot)]
        hi = boots[min(n_boot - 1, int((1 + ci) / 2 * n_boot))]
        out[m] = [round(sum(tot) / sum(cnt), 5), round(lo, 5), round(hi, 5)]
    return out


class Composite:
    def __init__(self, primary, fallbacks: list):
        self.primary = primary
        self.fallbacks = [f for f in fallbacks if f is not None]
        self.data = {**{k: None for f in self.fallbacks for k in f.data}, **primary.data}

    def at(self, var: str, t: float):
        if var in self.primary.data:
            v = self.primary.at(var, t)
            if v is not None:
                return v
        vals = [f.at(var, t) for f in self.fallbacks]
        vals = [v for v in vals if v is not None]
        return sum(vals) / len(vals) if vals else None


def path_mean(points: list[dict], path_data: dict, models: list[str], t: float) -> list[dict]:
    per = [path_values(points, path_data, m, t) for m in models]
    out = []
    for i, pt in enumerate(points):
        merged = dict(pt)
        for key in ("low", "mid", "high", "precip"):
            vals = [p[i][key] for p in per if p[i][key] is not None]
            merged[key] = sum(vals) / len(vals) if vals else None
        out.append(merged)
    return out


def path_values(points: list[dict], path_data: dict, model: str, t: float) -> list[dict]:
    out = []
    for pt in points:
        s = (path_data.get((pt["grid_lat"], pt["grid_lon"])) or {}).get(model)
        vals = {"low": None, "mid": None, "high": None, "precip": None}
        if s is not None:
            vals = {"low": s.at("cloud_cover_low", t), "mid": s.at("cloud_cover_mid", t),
                    "high": s.at("cloud_cover_high", t), "precip": s.at("precipitation", t)}
        out.append({**pt, **vals})
    return out


def aod_values(points: list[dict], aq_data: dict, t: float) -> list[float]:
    out = []
    for pt in points:
        s = (aq_data.get((pt["grid_lat"], pt["grid_lon"])) or {}).get("default")
        v = s.at("aerosol_optical_depth", t) if s is not None else None
        if v is not None:
            out.append(v)
    return out


def score_window(win, settings, data: dict, lightpaths: dict, params: dict) -> dict | None:
    site = win.site
    site_models = (data.get("site") or {}).get(site.key)
    if not site_models:
        return None
    aq_models = (data.get("aq") or {}).get(site.key)
    aq = aq_models.get("default") if aq_models else None
    levels = settings.models["lower_levels"]
    sc = settings.scoring
    delta = float(params.get("peak_offset_deg", sc["fire"]["peak_offset_deg"]))
    models = [m for m in (data.get("models") or settings.model_ids) if m in site_models]
    per: dict[str, dict] = {}

    def fire_member(series, path, pts):
        r = fire.compute(win, series, path, aq, aod_values(pts, data.get("aq") or {}, win.ref_ts), sc["fire"],
                         levels, delta)
        if r is not None and r["features"]["path_points_with_data"] < max(1, len(pts) // 2):
            r["components"]["path"] = float(sc["fire"]["path_missing_value"])
            r["features"]["path_missing"] = True
            r["score"] = 100.0
            for k in fire.COMPONENTS:
                r["score"] *= max(0.0, r["components"][k]) ** sc["fire"]["exponents"][k]
        return r

    for m in models:
        s = site_models.get(m)
        if s is None:
            continue
        if win.is_fire:
            pts = lightpaths.get(win.window_id, [])
            r = fire_member(s, path_values(pts, data.get("path") or {}, m, win.ref_ts), pts)
        elif win.phenomenon == "SEA":
            r = sea.compute(site, s, levels, sc["sea"], win.start_ts + 1800)
        else:
            t = win.start_ts + 1800
            r = glaze.compute(site, s, levels, sc["sea"], sc["glaze"], t,
                              sun.geometric_elevation(site.lat, site.lon, t), sun.moon_state(site.lat, site.lon, t))
        if r is not None:
            per[m] = r
    mb_cfg = (settings.models.get("providers") or {}).get("meteoblue") or {}
    mb_series = (data.get("meteoblue") or {}).get(site.key)
    mb_age = (data.get("meteoblue_age") or {}).get(site.key)
    fresh = mb_age is None or mb_age <= float(mb_cfg.get("max_age_hours", 48))
    if mb_series is not None and fresh and win.phenomenon in (mb_cfg.get("phenomena") or []) and win.is_fire:
        pts = lightpaths.get(win.window_id, [])
        comp = Composite(mb_series, [site_models.get(m) for m in models])
        r = fire_member(comp, path_mean(pts, data.get("path") or {}, models, win.ref_ts), pts)
        if r is not None:
            r["features"]["source"] = "meteoblue clouds + Open-Meteo profile/path mean"
            r["features"]["meteoblue_age_h"] = mb_age
            per["meteoblue"] = r
    if not per:
        return None
    weights = model_weights(settings, params)
    shadows = shadow_members(settings)
    names = [m for m in per if is_active(m, shadows, params)]
    if not names:
        return None
    ws = [weights.get(m, 1.0) for m in names]
    scores = [per[m]["score"] for m in names]
    score = weighted_mean(scores, ws)
    if score is None:
        score = sum(scores) / len(scores)
    spread = std(scores)
    lo_std, hi_std = sc["ensemble"]["confidence_std"]
    if len(names) < 2 or spread > hi_std:
        conf = "low"
    elif spread <= lo_std:
        conf = "high"
    else:
        conf = "medium"
    if any(per[m]["features"].get("path_missing") for m in names):
        conf = "low"
    comps = {k: weighted_mean([per[m]["components"].get(k) for m in names], ws) for k in per[names[0]]["components"]}
    out = {"per_model": per, "score": score, "spread": spread, "n_models": len(names), "confidence": conf,
           "components": comps, "weights": dict(zip(names, ws)), "peak_ts": None, "peak_lo_ts": None,
           "peak_hi_ts": None, "light_edge_ts": None, "shadow": [m for m in per if m not in names]}
    if win.is_fire:
        peaks = [(per[m]["peak_ts"], w) for m, w in zip(names, ws) if per[m].get("peak_ts") is not None]
        if peaks:
            out["peak_ts"] = int(round(sum(p * w for p, w in peaks) / sum(w for _, w in peaks)))
            pad = int(sc["fire"]["peak_pad_min"] * 60)
            r10 = float(params.get("peak_resid_p10_min") or 0.0)
            r90 = float(params.get("peak_resid_p90_min") or 0.0)
            out["peak_lo_ts"] = int(min(p for p, _ in peaks) - pad + min(0.0, r10) * 60)
            out["peak_hi_ts"] = int(max(p for p, _ in peaks) + pad + max(0.0, r90) * 60)
        lit = [per[m]["light_edge_ts"] for m in names if per[m].get("light_edge_ts") is not None]
        if lit:
            out["light_edge_ts"] = int(round(sum(lit) / len(lit)))
    return out


def evaluate_shadows(scored: list, shadows: set[str], weights: dict, previous: dict, min_n: int, n_boot: int,
                     now: int) -> dict:
    """For each background member: does adding it to the weighted mean lower the Brier score?

    Compared on the same labelled windows, with and without the member; the member counts in the published score
    only when the 95% bootstrap interval of the difference lies below zero over at least `min_n` windows."""
    from ..verify import metrics

    out = {}
    for m in sorted(shadows):
        diffs, bw, bo = [], [], []
        for base_row, scores, y, cal in scored:
            if m not in scores:
                continue
            act = {k: v for k, v in scores.items() if k not in shadows or ((previous.get(k) or {}).get("active") and k != m)}
            if not act:
                continue
            res = []
            for members in (act, {**act, m: scores[m]}):
                ws = [weights.get(k, 1.0) for k in members]
                sc = weighted_mean(list(members.values()), ws)
                if sc is None:
                    sc = sum(members.values()) / len(members)
                res.append(cal.eval_prob({**base_row, "score": sc, "spread": std(list(members.values()))}))
            e_without, e_with = (res[0] - y) ** 2, (res[1] - y) ** 2
            diffs.append(e_with - e_without)
            bw.append(e_with)
            bo.append(e_without)
        st = {"n": len(diffs), "active": False, "updated": now}
        if diffs:
            mean, lo, hi = metrics.bootstrap_mean_ci(diffs, [1.0] * len(diffs), n=n_boot)
            st.update(diff_mean=mean, diff_ci=[lo, hi], brier_with=sum(bw) / len(bw), brier_without=sum(bo) / len(bo))
            st["active"] = len(diffs) >= min_n and hi is not None and hi < 0
        out[m] = st
    return out


def _latest_prediction(conn, window_id: str, before: int):
    return conn.execute(
        "SELECT * FROM prediction WHERE window_id=? AND issue_time<=? ORDER BY issue_time DESC LIMIT 1",
        (window_id, before),
    ).fetchone()


def learn(conn, settings, now: int, notes: list[str]) -> str | None:
    from ..verify import backtest

    sc = settings.scoring
    lcfg = sc["learning"]
    ecfg = sc["ensemble"]
    champ = registry.champion(conn, registry.PHYSICS)
    params = db.loads(champ["params"])
    new = dict(params)
    allowed, _ = backtest.allowed_sources(conn, sc["calibration"])

    deltas, resid = [], []
    rows = conn.execute(
        """SELECT l.window_id, l.peak_ts AS obs, l.source, l.positive_only, w.start_ts, s.lat, s.lon
        FROM label l JOIN event_window w ON w.window_id=l.window_id JOIN site s ON s.site_id=w.site_id
        WHERE l.occurred=1 AND l.peak_ts IS NOT NULL AND w.phenomenon IN ('FIRE_SS','FIRE_SR') AND w.ref_ts>=?""",
        (now - int(lcfg["delta_days"] * 86400),),
    ).fetchall()
    seen = set()
    for r in rows:
        if r["window_id"] in seen or (r["source"] not in allowed and not (r["source"] == "report" and r["positive_only"])):
            continue
        pred = _latest_prediction(conn, r["window_id"], r["start_ts"])
        if pred is None or pred["peak_ts"] is None:
            continue
        snaps = conn.execute("SELECT model, features FROM feature_snapshot WHERE issue_time=? AND window_id=?",
                             (pred["issue_time"], r["window_id"])).fetchall()
        tmax = [db.loads(s["features"]).get("theta_max_deg") for s in snaps]
        tmax = [v for v in tmax if v is not None]
        if not tmax:
            continue
        seen.add(r["window_id"])
        obs_dep = sun.depression_at(r["lat"], r["lon"], r["obs"])
        deltas.append(sum(tmax) / len(tmax) - obs_dep)
        resid.append((r["obs"] - pred["peak_ts"]) / 60.0)
    if len(deltas) >= lcfg["delta_min_events"]:
        lo, hi = lcfg["delta_bounds"]
        new["peak_offset_deg"] = clip(median(deltas), lo, hi)
        new["peak_resid_p10_min"] = quantile(resid, 0.1)
        new["peak_resid_p90_min"] = quantile(resid, 0.9)
        new["peak_events"] = len(deltas)
        notes.append(f"最紅時刻的太陽高度偏移依 {len(deltas)} 次事件更新為 {new['peak_offset_deg']:.2f}°")

    per_window, scored, n_windows = scored_windows(conn, settings, now, allowed)
    n_days = len({timeutil.date_key(meta["ref_ts"]) for meta, *_ in scored})
    if n_windows >= ecfg["weight_min_windows"] and per_window and n_days < int(ecfg.get("weight_min_days", 10)):
        notes.append(f"模式權重：{n_windows} 個事件窗只來自 {n_days} 天，天數不足 {ecfg.get('weight_min_days', 10)}，不調整")
    elif n_windows >= ecfg["weight_min_windows"] and per_window:
        briers, counts = paired_briers(per_window, int(ecfg["weight_min_windows"]))
        if briers:
            # A member loses weight only by the part of its gap to the best member that the data support: the low
            # end of the gap's interval (whole days resampled). A gap whose interval reaches 0 changes nothing.
            # (The first version used the raw gap: on 2026-11-29, 101 windows gave ICON 2.15, IFS 0.63, GFS 0.22
            # although the IFS gap was within noise.)
            days = [timeutil.date_key(meta["ref_ts"]) for meta, *_ in scored]
            gaps = weight_gaps(per_window, days, briers, int(ecfg.get("weight_bootstrap", 1000)),
                               float(ecfg.get("weight_ci", 0.95)))
            tau = float(ecfg["weight_tau"])
            raw = {m: math.exp(-max(0.0, gaps.get(m, [0, 0, 0])[1]) / tau) for m in briers}
            shadows = shadow_members(settings)
            pub = [m for m in raw if m not in shadows] or list(raw)   # published members average 1
            mean = sum(raw[m] for m in pub) / len(pub)
            new["model_weights"] = {**params.get("model_weights", {}), **{m: v / mean for m, v in raw.items()}}
            new["model_brier"] = briers
            new["model_windows"] = counts
            new["model_brier_gap"] = gaps
            new["model_days"] = len(set(days))
            notes.append(f"模式權重依 {n_windows} 個事件窗（{len(set(days))} 天）更新")
    return _finish_learn(conn, settings, now, notes, params, new, scored, champ["model_version"])


def scored_windows(conn, settings, now: int, allowed: list[str]):
    """Labelled windows of the last `ensemble.weight_days`, each with its last forecast before the window: the
    per-member squared errors (for member weights) and what the background-member comparison needs."""
    from ..verify import backtest

    ecfg = settings.scoring["ensemble"]
    cutoff = now - int(ecfg["weight_days"] * 86400)
    fam_of = registry.family_of(settings)
    cals = {f: Calibrator(registry.champion(conn, f)) for f in registry.FAMILIES}
    labels = backtest.best_labels(conn, allowed)
    per_window: list[dict[str, float]] = []
    scored: list[tuple[dict, dict, int, object]] = []
    n_windows = 0
    for wid, lab in labels.items():
        w = conn.execute("SELECT * FROM event_window WHERE window_id=? AND ref_ts>=?", (wid, cutoff)).fetchone()
        if w is None:
            continue
        pred = _latest_prediction(conn, wid, w["start_ts"])
        if pred is None:
            continue
        site_type = conn.execute("SELECT site_type FROM site WHERE site_id=?", (w["site_id"],)).fetchone()[0]
        cal = cals[fam_of[w["phenomenon"]]]
        snaps = conn.execute("SELECT model, score FROM feature_snapshot WHERE issue_time=? AND window_id=?",
                             (pred["issue_time"], wid)).fetchall()
        if not snaps:
            continue
        n_windows += 1
        aux_row = conn.execute("SELECT data FROM aux_feature WHERE issue_time=? AND window_id=?",
                               (pred["issue_time"], wid)).fetchone()
        base_row = {"lead_h": pred["lead_h"], "spread": pred["spread"], "phenomenon": w["phenomenon"],
                    "ref_ts": w["ref_ts"], "site_type": site_type, "aux": db.loads(aux_row[0]) if aux_row else {}}
        errs = {}
        for s in snaps:
            errs[s["model"]] = (cal.eval_prob({**base_row, "score": s["score"]}) - lab["occurred"]) ** 2
        per_window.append(errs)
        scored.append((base_row, {s["model"]: s["score"] for s in snaps if s["score"] is not None},
                       int(lab["occurred"]), cal))
    return per_window, scored, n_windows


def compare_shadows(conn, settings, now: int) -> dict:
    """The background-member comparison on the labels so far, without changing what counts in the score (only the
    nightly run does that). Kept in meta `shadow_eval` for the pages."""
    from ..verify import backtest

    shadows = shadow_members(settings)
    if not shadows:
        return {}
    allowed, _ = backtest.allowed_sources(conn, settings.scoring["calibration"])
    params = registry.physics_params(conn)
    _, scored, _ = scored_windows(conn, settings, now, allowed)
    ecfg = settings.scoring["ensemble"]
    res = evaluate_shadows(scored, shadows, model_weights(settings, params), params.get("shadow") or {},
                           int(ecfg.get("shadow_min_windows", 30)), int(settings.scoring["calibration"]["bootstrap"]), now)
    for m, st in res.items():  # only nightly decides; this run reports the comparison
        st["active"] = bool(((params.get("shadow") or {}).get(m) or {}).get("active"))
    db.set_meta(conn, "shadow_eval", db.dumps(res))
    conn.commit()
    return res


def _finish_learn(conn, settings, now: int, notes: list[str], params: dict, new: dict, scored: list,
                  parent: str) -> str | None:
    sc = settings.scoring
    ecfg = sc["ensemble"]
    shadows = shadow_members(settings)
    if shadows:
        new["shadow"] = evaluate_shadows(scored, shadows, model_weights(settings, new), new.get("shadow") or {},
                                         int(ecfg.get("shadow_min_windows", 30)), int(sc["calibration"]["bootstrap"]),
                                         now)
        db.set_meta(conn, "shadow_eval", db.dumps(new["shadow"]))
        for m, st in new["shadow"].items():
            if st["active"] != bool(((params.get("shadow") or {}).get(m) or {}).get("active")):
                notes.append(f"背景成員 {m} {'開始計入' if st['active'] else '移出'}分數"
                             f"（Brier 變化 {st.get('diff_mean')}，n={st['n']}）")
    changed = abs(new.get("peak_offset_deg", 0) - params.get("peak_offset_deg", 0)) > 0.01 or any(
        abs(new.get("model_weights", {}).get(k, 1.0) - params.get("model_weights", {}).get(k, 1.0)) > 0.01
        for k in set(new.get("model_weights", {})) | set(params.get("model_weights", {}))) or any(
        bool(v.get("active")) != bool(((params.get("shadow") or {}).get(k) or {}).get("active"))
        for k, v in (new.get("shadow") or {}).items())
    if not changed:
        return None
    version = f"physics-{timeutil.stamp(now)}"
    registry.register(conn, version, registry.PHYSICS, "physics", new, now, status="champion", parent=parent)
    registry.promote(conn, registry.PHYSICS, version, now)
    conn.commit()
    return version
