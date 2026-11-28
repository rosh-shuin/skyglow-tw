from __future__ import annotations

import json
import math
import random

from datetime import date, datetime, timedelta

from .. import db, timeutil
from ..features import fire as fire_features
from ..models import calibrate, registry
from ..models.calibrate import Calibrator
from ..settings import PHENOMENA
from ..windows import FIRE, make_id
from . import events, metrics

LEAD_BUCKETS = (("0-6", 0.0, 6.0), ("6-12", 6.0, 12.0), ("12-24", 12.0, 24.5))
PRIORITY = {"report": 0, "webcam": 1, "webcam_sea": 1, "webcam_glaze": 1, "obs_station": 2, "obs_metar": 3}
AUTO_SOURCES = ("webcam", "webcam_sea", "webcam_glaze")
OBS_SOURCES = ("obs_station", "obs_metar")  # observed conditions (label.conditions), not sightings
OBS_FOR = {"webcam": "obs_metar", "webcam_sea": "obs_station", "webcam_glaze": "obs_station"}
FAM_ZH = {"FIRE": "火燒雲", "SEA": "雲海", "GLAZE": "琉璃光"}  # wording for system notes on the ops page
SRC_ZH = {"obs_metar": "機場 METAR ", "obs_station": "測站", "webcam": "影像", "report": "回報"}


def label_agreement(conn) -> dict:
    marks = ",".join("?" * (len(AUTO_SOURCES) + 1))
    by: dict[str, dict] = {}
    for r in conn.execute(f"SELECT window_id, source, occurred FROM label WHERE positive_only=0 AND source IN ({marks})",
                          ("report",) + AUTO_SOURCES):
        by.setdefault(r["window_id"], {})[r["source"]] = r["occurred"]
    out = {}
    for src in AUTO_SOURCES:
        pairs = [(v["report"], v[src]) for v in by.values() if "report" in v and src in v]
        out[src] = {"n": len(pairs), "rate": sum(1 for a, b in pairs if a == b) / len(pairs) if pairs else None}
    # The camera judges against observed conditions too: shown for information, it does not let a judge in.
    obs: dict[str, dict] = {}
    for r in conn.execute("SELECT window_id, source, occurred FROM label WHERE positive_only=0 AND source IN (?,?,?,?,?)",
                          AUTO_SOURCES + OBS_SOURCES):
        obs.setdefault(r["window_id"], {})[r["source"]] = r["occurred"]
    for src, ref in OBS_FOR.items():
        pairs = [(v[ref], v[src]) for v in obs.values() if ref in v and src in v]
        out[src]["obs"] = {"source": ref, "n": len(pairs),
                           "rate": sum(1 for a, b in pairs if a == b) / len(pairs) if pairs else None}
    return {"n": out["webcam"]["n"], "rate": out["webcam"]["rate"], "by_source": out}


def allowed_sources(conn, cfg: dict) -> tuple[list[str], dict]:
    """Human reports always count; each camera judge only after agreeing with them (or if the user opts out);
    observed-condition labels count unless `observation_labels` is false (they rank below sightings)."""
    ag = label_agreement(conn)
    trust = bool(cfg.get("trust_unvalidated_judges", False))
    src = ["report"]
    for name, a in ag["by_source"].items():
        if trust or (a["n"] >= cfg["label_agreement_min_n"] and a["rate"] is not None
                     and a["rate"] >= cfg["label_agreement_min"]):
            src.append(name)
    if cfg.get("observation_labels", True):
        src.extend(OBS_SOURCES)
    ag["trust_unvalidated_judges"] = trust
    return src, ag


def calibration_sources(conn, cfg: dict, family: str) -> list[str]:
    """Sources a family's probability may be fitted on: a METAR shows the cloud setting, not the glow, so by
    default the fire family keeps showing its index until sightings (reports, checked camera judges) exist."""
    allowed, _ = allowed_sources(conn, cfg)
    skip = set((cfg.get("calibration_exclude") or {}).get(family) or [])
    return [s for s in allowed if s not in skip]


def best_labels(conn, allowed: list[str]) -> dict:
    best: dict = {}
    for r in conn.execute("SELECT * FROM label WHERE positive_only=0"):
        if r["source"] not in allowed:
            continue
        cur = best.get(r["window_id"])
        if cur is None or PRIORITY.get(r["source"], 9) < PRIORITY.get(cur["source"], 9):
            best[r["window_id"]] = r
    return best


def window_weights(rows: list[dict]) -> list[float]:
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["window_id"]] = counts.get(r["window_id"], 0) + 1
    return [1.0 / counts[r["window_id"]] for r in rows]


def dataset(conn, phenomena, allowed: list[str], min_lead: float = 0.0, since: int | None = None,
            until: int | None = None, origin: str | None = None) -> list[dict]:
    labels = best_labels(conn, allowed)
    if not labels:
        return []
    marks = ",".join("?" * len(phenomena))
    q = f"""SELECT p.*, w.ref_ts, w.start_ts, w.end_ts, s.site_type, a.data AS aux_json FROM prediction p
        JOIN event_window w ON w.window_id=p.window_id JOIN site s ON s.site_id=p.site_id
        LEFT JOIN aux_feature a ON a.issue_time=p.issue_time AND a.window_id=p.window_id
        WHERE p.phenomenon IN ({marks}) AND p.lead_h>=? AND p.issue_time<=w.start_ts"""
    args: list = list(phenomena) + [min_lead]
    if since is not None:
        q += " AND w.ref_ts>=?"
        args.append(since)
    if until is not None:
        q += " AND w.ref_ts<?"
        args.append(until)
    if origin is not None:
        q += " AND p.origin=?"
        args.append(origin)
    rows = []
    for r in conn.execute(q, args):
        lab = labels.get(r["window_id"])
        if lab is None:
            continue
        d = dict(r)
        d["aux"] = db.loads(d.pop("aux_json")) or {}
        d.update({"y": int(lab["occurred"]), "grade": lab["grade"], "label_source": lab["source"],
                  "obs_peak_ts": lab["peak_ts"]})
        rows.append(d)
    for d, w in zip(rows, window_weights(rows)):
        d["w_window"] = w
        d["w"] = w
    return rows


def climatology(rows: list[dict], min_n: int = 10) -> list[float]:
    overall: dict[str, int] = {}
    groups: dict[tuple, dict[str, int]] = {}
    for r in rows:
        overall[r["window_id"]] = r["y"]
        groups.setdefault((r["site_id"], timeutil.month(r["ref_ts"])), {})[r["window_id"]] = r["y"]
    base = sum(overall.values()) / len(overall) if overall else 0.5
    rate = {k: (sum(v.values()) / len(v) if len(v) >= min_n else base) for k, v in groups.items()}
    return [rate[(r["site_id"], timeutil.month(r["ref_ts"]))] for r in rows]


def evaluate(rows: list[dict], probs: list[float], detail: bool = False) -> dict:
    y = [r["y"] for r in rows]
    w = window_weights(rows)
    s = metrics.summarize(probs, y, w, climatology(rows))
    timing = events.timing(rows)
    if detail:
        s["events"] = events.summary(probs, y, w)
        s["timing"] = timing
        strong = [(pr, r) for pr, r in zip(probs, rows) if r.get("grade") is not None]
        if strong:
            sy = [int(r["grade"] >= 2) for _, r in strong]
            s["strong"] = {"n_windows": len({r["window_id"] for _, r in strong}),
                           "n_pos": len({r["window_id"] for (_, r), v in zip(strong, sy) if v}),
                           "auc": metrics.auc([pr for pr, _ in strong], sy, window_weights([r for _, r in strong]))}
    wins = {r["window_id"]: r["y"] for r in rows}
    s["n_windows"] = len(wins)
    s["n_pos"] = sum(wins.values())
    s["peak_err_med_min"] = timing.get("median_err_min")
    src: dict[str, str] = {r["window_id"]: r.get("label_source") for r in rows}
    s["sources"] = {k: sum(1 for v in src.values() if v == k) for k in sorted({v for v in src.values() if v})}
    return s


def _store(conn, date: str, name: str, version: str, bucket: str, s: dict, now: int) -> None:
    extra = {k: s[k] for k in ("events", "timing", "strong", "sources") if k in s}
    conn.execute(
        """INSERT OR REPLACE INTO metric_rollup(date, phenomenon, model_version, lead_bucket, n, n_windows,
        n_pos, brier, brier_clim, bss, logloss, auc, pr_auc, ece, peak_err_med_min, hit_precision,
        hit_recall, reliability, extra, computed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (date, name, version, bucket, s["n"], s["n_windows"], s["n_pos"], s["brier"], s["brier_clim"],
         s["bss"], s["logloss"], s["auc"], s["pr_auc"], s["ece"], s["peak_err_med_min"],
         s["precision"], s["recall"], db.dumps(s["reliability"]), db.dumps(extra) if extra else None, now),
    )


def rollup(conn, settings, now: int, days: int = 30) -> dict:
    cfg = settings.scoring["calibration"]
    allowed, ag = allowed_sources(conn, cfg)
    since = now - days * 86400
    date = timeutil.date_key(now)
    groups = [(p, [p]) for p in PHENOMENA] + [(f, ph) for f, ph in cfg["families"].items() if len(ph) > 1]
    out: dict = {}
    for name, phens in groups:
        rows = dataset(conn, phens, allowed, since=since, origin="live")
        res: dict = {}
        for variant in ("index", "live"):
            vr = rows if variant == "index" else [r for r in rows if r["p"] is not None]
            for bname, lo, hi in (("all", 0.0, 1e9),) + LEAD_BUCKETS:
                sel = [r for r in vr if lo <= r["lead_h"] < hi]
                if not sel:
                    continue
                s = evaluate(sel, [r["p_index"] if variant == "index" else r["p"] for r in sel], detail=bname == "all")
                res.setdefault(variant, {})[bname] = s
                _store(conn, date, name, variant, bname, s, now)
        hind = dataset(conn, phens, allowed, origin="hindcast")
        if hind:
            s = evaluate(hind, [r["p_index"] for r in hind], detail=True)
            res["hindcast"] = {"all": s}
            _store(conn, date, name, "index@hindcast", "all", s, now)
        out[name] = res
    conn.commit()
    return {"window_days": days, "allowed_sources": allowed, "agreement": ag, "groups": out}


def _previous_key(phenomenon: str, key: str) -> str:
    if phenomenon in FIRE:
        return (date.fromisoformat(key) - timedelta(days=1)).isoformat()
    return (datetime.strptime(key, "%Y-%m-%dT%H") - timedelta(days=1)).strftime("%Y-%m-%dT%H")


def _skill(p, y, w) -> dict:
    return {"n": len(p), "brier": metrics.brier(p, y, w), "auc": metrics.auc(p, y, w),
            "best": events.sweep(p, y, w)[1]}


def baselines(conn, settings, now: int, days: int = 90) -> dict:
    cfg = settings.scoring["calibration"]
    allowed, _ = allowed_sources(conn, cfg)
    labels = best_labels(conn, allowed)
    curve = settings.scoring["fire"]["canvas_curve"]
    out: dict = {}
    for ph in PHENOMENA:
        rows = dataset(conn, [ph], allowed, since=now - days * 86400)
        if not rows:
            continue
        y = [r["y"] for r in rows]
        w = window_weights(rows)
        res = {"system_index": _skill([r["p_index"] for r in rows], y, w)}
        pers = []
        for r in rows:
            prev = labels.get(make_id(r["site_id"], ph, _previous_key(ph, r["target_key"])))
            pers.append(None if prev is None else float(prev["occurred"]))
        keep = [i for i, v in enumerate(pers) if v is not None]
        if keep:
            sub = [rows[i] for i in keep]
            res["persistence"] = _skill([pers[i] for i in keep], [y[i] for i in keep], window_weights(sub))
        snaps: dict = {}
        wids = sorted({r["window_id"] for r in rows})
        for i in range(0, len(wids), 400):
            chunk = wids[i:i + 400]
            marks = ",".join("?" * len(chunk))
            for sr in conn.execute(f"SELECT issue_time, window_id, model, score, features FROM feature_snapshot WHERE window_id IN ({marks})", chunk):
                snaps.setdefault((sr["issue_time"], sr["window_id"]), []).append(sr)
        members: dict = {}
        rule: list = []
        for idx, r in enumerate(rows):
            entries = snaps.get((r["issue_time"], r["window_id"]), [])
            vals = []
            for sr in entries:
                members.setdefault(sr["model"], []).append((idx, sr["score"] / 100.0))
                if ph in FIRE:
                    f = db.loads(sr["features"]) or {}
                    if f.get("canvas_cover") is not None and f.get("cloud_cover_low") is not None:
                        vals.append(fire_features.canvas_curve(f["canvas_cover"], curve) * (1 - f["cloud_cover_low"] / 100.0))
            if vals:
                rule.append((idx, sum(vals) / len(vals)))
        for model, pairs in members.items():
            sub = [rows[i] for i, _ in pairs]
            res[f"member:{model}"] = _skill([p for _, p in pairs], [y[i] for i, _ in pairs], window_weights(sub))
        if rule:
            sub = [rows[i] for i, _ in rule]
            res["rule:canvas_x_low"] = _skill([p for _, p in rule], [y[i] for i, _ in rule], window_weights(sub))
        out[ph] = res
    db.set_meta(conn, "baselines", db.dumps(out))
    conn.commit()
    return out


def latest_scores(conn) -> dict[str, dict]:
    out = {}
    for r in conn.execute(
            """SELECT p.window_id, p.score, p.site_id, p.phenomenon, w.ref_ts FROM prediction p
            JOIN event_window w ON w.window_id=p.window_id
            WHERE p.issue_time=(SELECT MAX(p2.issue_time) FROM prediction p2
                                WHERE p2.window_id=p.window_id AND p2.issue_time<=w.start_ts)"""):
        out[r["window_id"]] = dict(r)
    return out


def positive_only(conn, now: int, span_days: int = 30) -> dict:
    labels = conn.execute("SELECT window_id, source FROM label WHERE positive_only=1 AND occurred=1").fetchall()
    if not labels:
        db.set_meta(conn, "positive_only", db.dumps({"n": 0}))
        return {"n": 0}
    scores = latest_scores(conn)
    by_group: dict[tuple, list[dict]] = {}
    for v in scores.values():
        by_group.setdefault((v["site_id"], v["phenomenon"]), []).append(v)
    ranks: dict[str, list[float]] = {}
    for lab in labels:
        ev = scores.get(lab["window_id"])
        if ev is None:
            continue
        pop = [v["score"] for v in by_group.get((ev["site_id"], ev["phenomenon"]), [])
               if v["window_id"] != ev["window_id"] and abs(v["ref_ts"] - ev["ref_ts"]) <= span_days * 86400]
        rank = events.percentile_rank(ev["score"], pop)
        if rank is not None:
            ranks.setdefault(ev["phenomenon"], []).append(rank)
    allr = [x for v in ranks.values() for x in v]
    out = {"n": len(allr),
           "mean_percentile": sum(allr) / len(allr) if allr else None,
           "share_above_median": sum(1 for x in allr if x > 0.5) / len(allr) if allr else None,
           "by_phenomenon": {k: {"n": len(v), "mean_percentile": sum(v) / len(v)} for k, v in ranks.items()}}
    db.set_meta(conn, "positive_only", db.dumps(out))
    conn.commit()
    return out


def consider_challenger(conn, settings, family: str, now: int, notes: list[str]) -> str | None:
    cfg = settings.scoring["calibration"]
    allowed = calibration_sources(conn, cfg, family)
    rows = dataset(conn, cfg["families"][family], allowed, min_lead=cfg["min_lead_hours"])
    half_life = float(cfg["half_life_days"]) * 86400.0
    for r in rows:
        r["w"] = r["w_window"] * 0.5 ** (max(0, now - r["ref_ts"]) / half_life)
    wins = {r["window_id"]: r["y"] for r in rows}
    n_win, n_pos = len(wins), sum(wins.values())
    if n_win < cfg["min_windows"] or n_pos < cfg["min_positives"] or n_win - n_pos < cfg["min_positives"]:
        skipped = sorted(set((cfg.get("calibration_exclude") or {}).get(family) or []))
        notes.append(f"{FAM_ZH.get(family, family)}：機率校準需要 {cfg['min_windows']} 個有標註的事件窗"
                     f"（發生與沒發生各至少 {cfg['min_positives']} 個），目前 {n_win} 個、發生 {n_pos} 次；"
                     f"在那之前頁面顯示指數與觀測比對"
                     + (f"；{'、'.join(SRC_ZH.get(s, s) for s in skipped)}標註只比對、不拿來校準" if skipped else ""))
        return None
    names = calibrate.feature_names(family, [r["site_type"] for r in rows])
    oos = calibrate.rolling_oos(rows, names, cfg["ridge"])
    names, oos, aux_summary = background_variant(rows, names, oos, cfg)
    test = [r for r in rows if (r["issue_time"], r["window_id"]) in oos]
    if not test:
        notes.append(f"{FAM_ZH.get(family, family)}：還沒有樣本外預測可以比較")
        return None
    champ = registry.champion(conn, family)
    cal = Calibrator(champ)
    p_new = [oos[(r["issue_time"], r["window_id"])] for r in test]
    p_old = [cal.eval_prob(r) for r in test]
    m_new = evaluate(test, p_new)
    m_old = evaluate(test, p_old)
    diffs: dict[str, float] = {}
    for r, w, pn, po in zip(test, window_weights(test), p_new, p_old):
        diffs[r["window_id"]] = diffs.get(r["window_id"], 0.0) + w * ((pn - r["y"]) ** 2 - (po - r["y"]) ** 2)
    vals = list(diffs.values())
    mean, ci_lo, ci_hi = metrics.bootstrap_mean_ci(vals, [1.0] * len(vals), n=int(cfg["bootstrap"]))
    buckets_ok = True
    for _, lo, hi in LEAD_BUCKETS:
        idx = [i for i, r in enumerate(test) if lo <= r["lead_h"] < hi]
        if not idx:
            continue
        sub = [test[i] for i in idx]
        bn = metrics.brier([p_new[i] for i in idx], [r["y"] for r in sub], window_weights(sub))
        bo = metrics.brier([p_old[i] for i in idx], [r["y"] for r in sub], window_weights(sub))
        if bn is not None and bo is not None and bn > bo + cfg["max_lead_bucket_worse"]:
            buckets_ok = False
    n_test = m_new["n_windows"]
    if not cal.calibrated:
        promote = (n_test >= cfg["first_promote_min_windows"] and (m_new["bss"] or -1.0) > 0
                   and m_new["ece"] is not None and m_new["ece"] <= cfg["publish_max_ece"])
    else:
        weekly = timeutil.to_local(now).weekday() == int(cfg["challenger_weekday"])
        promote = (weekly and n_test >= cfg["promote_min_windows"] and ci_hi is not None and ci_hi < 0
                   and buckets_ok and (m_new["ece"] or 1.0) <= (m_old["ece"] or 1.0) + cfg["max_ece_worse"])
    beta = calibrate.fit([calibrate.vector(names, r) for r in rows], [r["y"] for r in rows], [r["w"] for r in rows],
                         cfg["ridge"])
    version = f"{family.lower()}-lr-{timeutil.stamp(now)}"
    keys = ("n", "n_windows", "n_pos", "brier", "bss", "ece", "auc", "logloss")
    summary = {"oos": {k: m_new[k] for k in keys}, "champion_on_oos": {k: m_old[k] for k in keys},
               "diff_mean": mean, "diff_ci": [ci_lo, ci_hi], "buckets_ok": buckets_ok,
               "bss": m_new["bss"], "ece": m_new["ece"], "champion": champ["model_version"], "aux": aux_summary}
    registry.retire_challengers(conn, family, now)
    registry.register(conn, version, family, "logistic", {"names": names, "beta": beta, "anchor": version}, now,
                      status="challenger", metrics=summary, parent=champ["model_version"],
                      train={"from": min(r["ref_ts"] for r in rows), "to": max(r["ref_ts"] for r in rows),
                             "n": n_win, "pos": n_pos})
    if promote:
        registry.promote(conn, family, version, now)
        notes.append(f"{FAM_ZH.get(family, family)}：新模型 {version} 上線")
    else:
        notes.append(f"{FAM_ZH.get(family, family)}：挑戰者 {version} 未達上線條件，繼續觀察")
    conn.commit()
    return version if promote else None


def background_variant(rows: list[dict], names: list[str], oos: dict, cfg: dict) -> tuple[list[str], dict, dict]:
    """Try the same model plus the CWA background features; keep them only if they clearly help out of sample.

    Both variants are scored on the same rolling-origin test windows. The background version is chosen only when
    the 95% bootstrap interval of the Brier difference lies below zero, over at least `aux.min_windows` windows
    that actually had background data."""
    acfg = cfg.get("aux") or {}
    summary: dict = {"enabled": bool(acfg.get("enabled", True)), "chosen": False}
    if not summary["enabled"]:
        return names, oos, summary
    covered = {r["window_id"] for r in rows if not (r["aux"].get("cwa_missing", 1.0) and r["aux"].get("obs_missing", 1.0))}
    summary["windows_with_data"] = len(covered)
    if len(covered) < int(acfg.get("min_windows", 100)):
        summary["reason"] = f"{len(covered)} windows with background data; need {int(acfg.get('min_windows', 100))}"
        return names, oos, summary
    names_aux = names + list(calibrate.AUX_NAMES)
    oos_aux = calibrate.rolling_oos(rows, names_aux, cfg["ridge"])
    common = [r for r in rows if (r["issue_time"], r["window_id"]) in oos and (r["issue_time"], r["window_id"]) in oos_aux]
    diffs: dict[str, float] = {}
    for r, w in zip(common, window_weights(common)):
        k = (r["issue_time"], r["window_id"])
        diffs[r["window_id"]] = diffs.get(r["window_id"], 0.0) + w * ((oos_aux[k] - r["y"]) ** 2 - (oos[k] - r["y"]) ** 2)
    vals = list(diffs.values())
    mean, lo, hi = metrics.bootstrap_mean_ci(vals, [1.0] * len(vals), n=int(cfg["bootstrap"])) if vals else (None, None, None)
    summary.update(n_windows=len(vals), diff_mean=mean, diff_ci=[lo, hi])
    if vals and hi is not None and hi < 0:
        summary["chosen"] = True
        return names_aux, oos_aux, summary
    summary["reason"] = "background features did not lower out-of-sample Brier score with 95% confidence"
    return names, oos, summary


def check_rollback(conn, settings, family: str, now: int, notes: list[str]) -> bool:
    cfg = settings.scoring["calibration"]
    cal = Calibrator(registry.champion(conn, family))
    if not cal.calibrated:
        return False
    anchor = registry.get(conn, cal.anchor)
    if anchor is None or not anchor["parent"] or not anchor["promoted_at"]:
        return False
    if now - anchor["promoted_at"] > cfg["rollback_days"] * 86400:
        return False
    prev = registry.get(conn, anchor["parent"])
    if prev is None:
        return False
    versions = {r["model_version"] for r in conn.execute("SELECT model_version, params FROM model_registry WHERE family=?", (family,))
                if (db.loads(r["params"]) or {}).get("anchor") == cal.anchor}
    allowed = calibration_sources(conn, cfg, family)
    rows = [r for r in dataset(conn, cfg["families"][family], allowed)
            if r["issue_time"] >= anchor["promoted_at"] and r["calib_version"] in versions and r["p"] is not None]
    if len({r["window_id"] for r in rows}) < cfg["rollback_min_windows"]:
        return False
    y = [r["y"] for r in rows]
    w = window_weights(rows)
    live = metrics.brier([r["p"] for r in rows], y, w)
    base = metrics.brier([Calibrator(prev).eval_prob(r) for r in rows], y, w)
    if live is None or base is None or live <= base + cfg["rollback_margin"]:
        return False
    registry.promote(conn, family, prev["model_version"], now)
    conn.commit()
    notes.append(f"{FAM_ZH.get(family, family)}：退回 {prev['model_version']}（上線後 Brier {live:.3f}，舊版 {base:.3f}）")
    return True


def online_update(conn, settings, now: int, notes: list[str]) -> int:
    cfg = settings.scoring["calibration"]
    last = int(db.get_meta(conn, "online_label_ts", "0") or 0)
    new = conn.execute("SELECT window_id, created_at FROM label WHERE created_at>? AND positive_only=0", (last,)).fetchall()
    if not new:
        return 0
    wids = {r["window_id"] for r in new}
    n = 0
    for fam, phens in cfg["families"].items():
        champ = registry.champion(conn, fam)
        cal = Calibrator(champ)
        if not cal.calibrated:
            continue
        allowed = calibration_sources(conn, cfg, fam)
        rows = [r for r in dataset(conn, phens, allowed, min_lead=cfg["min_lead_hours"]) if r["window_id"] in wids]
        if not rows:
            continue
        beta = calibrate.sgd(cal.beta, [calibrate.vector(cal.names, r) for r in rows], [r["y"] for r in rows],
                             [r["w_window"] for r in rows], float(cfg["online_lr"]))
        version = f"{cal.anchor}+o{timeutil.stamp(now)}"
        registry.register(conn, version, fam, "logistic", {"names": cal.names, "beta": beta, "anchor": cal.anchor},
                          now, status="champion", metrics=db.loads(champ["metrics"]), parent=champ["model_version"])
        registry.promote(conn, fam, version, now)
        notes.append(f"{FAM_ZH.get(fam, fam)}：用 {len({r['window_id'] for r in rows})} 個事件窗線上更新，版本 {version}")
        n += 1
    db.set_meta(conn, "online_label_ts", max(r["created_at"] for r in new))
    conn.commit()
    return n


def drift(conn, settings, now: int) -> dict:
    thr = float(settings.scoring["learning"]["psi_threshold"])
    out = {}
    for ph in PHENOMENA:
        cur = [r[0] for r in conn.execute(
            "SELECT score FROM prediction WHERE phenomenon=? AND origin='live' AND issue_time>=?",
            (ph, now - 7 * 86400))]
        ref = [r[0] for r in conn.execute(
            "SELECT score FROM prediction WHERE phenomenon=? AND origin='live' AND issue_time>=? AND issue_time<?",
            (ph, now - 37 * 86400, now - 7 * 86400))]
        v = metrics.psi(ref, cur)
        out[ph] = {"psi": v, "n_ref": len(ref), "n_cur": len(cur), "alert": v is not None and v > thr}
    db.set_meta(conn, "drift", db.dumps(out))
    conn.commit()
    return out


def review_queue(conn, settings, now: int) -> list[dict]:
    size = int(settings.scoring["learning"]["review_size"])
    delay = int(settings.scoring["labels"]["delay_min"] * 60)
    wins = conn.execute(
        """SELECT w.*, s.name FROM event_window w JOIN site s ON s.site_id=w.site_id
        WHERE w.end_ts BETWEEN ? AND ?""", (now - 7 * 86400, now - delay)).fetchall()
    items = []
    for w in wins:
        labs = {r["source"]: r for r in conn.execute("SELECT * FROM label WHERE window_id=?", (w["window_id"],))}
        if "report" in labs:
            continue
        pred = conn.execute("SELECT * FROM prediction WHERE window_id=? AND issue_time<=? ORDER BY issue_time DESC LIMIT 1",
                            (w["window_id"], w["start_ts"])).fetchone()
        if pred is None:
            continue
        p = pred["p"] if pred["p"] is not None else pred["p_index"]
        if "webcam" in labs:
            gap = abs(p - labs["webcam"]["occurred"])
            prio = 1.0 + gap if gap > 0.6 else gap
            reason = "影像判讀與預測差距大" if gap > 0.6 else "請確認影像判讀"
        else:
            prio = 1.0 - abs(p - 0.5) * 2.0
            reason = "預測最不確定" if pred["p"] is not None else "指數落在中段，最拿不準"
        items.append({"window_id": w["window_id"], "site_id": w["site_id"], "site": w["name"],
                      "phenomenon": w["phenomenon"], "target_key": w["target_key"],
                      "start": timeutil.iso_local(w["start_ts"]), "p": round(p, 3),
                      "webcam_grade": labs["webcam"]["grade"] if "webcam" in labs else None,
                      "reason": reason, "priority": round(prio, 3)})
    items.sort(key=lambda d: -d["priority"])
    items = items[:size]
    (settings.home / "review_queue.json").write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    db.set_meta(conn, "review_queue", db.dumps(items))
    conn.commit()
    return items


def health(conn, now: int) -> dict:
    first = conn.execute("SELECT MIN(started_at) FROM run_log WHERE kind='hourly'").fetchone()[0]
    if first is None:
        return {"hourly_success_7d": None, "ok_hours_7d": 0, "expected_hours_7d": 0}
    rows = conn.execute("SELECT started_at, status FROM run_log WHERE kind='hourly' AND started_at>=?",
                        (now - 7 * 86400,)).fetchall()
    ok = {timeutil.floor_hour(r["started_at"]) for r in rows if r["status"] in ("ok", "partial", "running")}
    expected = max(1, min(168, int((now - max(first, now - 7 * 86400)) // 3600) + 1))
    return {"hourly_success_7d": min(1.0, len(ok) / expected), "ok_hours_7d": len(ok), "expected_hours_7d": expected}


def _latest_rows(rows: list[dict]) -> list[dict]:
    """One row per window: the last prediction issued before it started."""
    best: dict[str, dict] = {}
    for r in rows:
        cur = best.get(r["window_id"])
        if cur is None or r["issue_time"] > cur["issue_time"]:
            best[r["window_id"]] = r
    return list(best.values())


BINS = ((0, 30), (30, 60), (60, 101))


def wilson(k: int, n: int, z: float = 1.96) -> list[float] | None:
    """95% interval of a rate k/n (Wilson); honest for the small counts these tables start with."""
    if n <= 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0.0, c - h), 3), round(min(1.0, c + h), 3)]


def auc_interval(scores: list[float], y: list[int], n: int = 1000, seed: int = 11) -> list[float] | None:
    """Bootstrap 95% interval of the AUC (resampling windows)."""
    if len(set(y)) < 2:
        return None
    rng = random.Random(seed)
    idx = list(range(len(y)))
    vals = []
    for _ in range(n):
        pick = [rng.choice(idx) for _ in idx]
        yy = [y[i] for i in pick]
        if len(set(yy)) < 2:
            continue
        a = metrics.auc([scores[i] for i in pick], yy, [1.0] * len(pick))
        if a is not None:
            vals.append(a)
    if len(vals) < n // 2:
        return None
    vals.sort()
    return [round(vals[int(0.025 * len(vals))], 3), round(vals[int(0.975 * len(vals)) - 1], 3)]


def condition_bins(conn, settings, now: int, days: int = 90) -> dict:
    """How often the observations confirmed each band of the index: the plainest test of whether a higher index
    means better odds. One row per window (its last forecast before it started), per family and label source."""
    cfg = settings.scoring["calibration"]
    allowed, _ = allowed_sources(conn, cfg)
    out: dict = {"days": days, "bins": [list(b) for b in BINS], "families": {}}
    for fam, phens in cfg["families"].items():
        rows = [r for r in _latest_rows(dataset(conn, phens, allowed, since=now - days * 86400))
                if r["score"] is not None]
        if not rows:
            continue
        fam_out: dict = {}
        for src in sorted({r["label_source"] for r in rows}):
            sel = [r for r in rows if r["label_source"] == src]
            bins = []
            for lo, hi in BINS:
                b = [r for r in sel if lo <= r["score"] < hi]
                k = sum(r["y"] for r in b)
                bins.append({"n": len(b), "occurred": k, "rate": round(k / len(b), 3) if b else None,
                             "ci": wilson(k, len(b))})
            y = [r["y"] for r in sel]
            sc = [r["score"] / 100.0 for r in sel]
            a = metrics.auc(sc, y, [1.0] * len(sel))
            fam_out[src] = {"n": len(sel), "occurred": sum(y), "bins": bins,
                            "rate": round(sum(y) / len(sel), 3), "auc": round(a, 3) if a is not None else None,
                            "auc_ci": auc_interval(sc, y),
                            "sites": {sid: {"n": sum(1 for r in sel if r["site_id"] == sid),
                                            "occurred": sum(r["y"] for r in sel if r["site_id"] == sid)}
                                      for sid in sorted({r["site_id"] for r in sel})},
                            "first": timeutil.iso_local(min(r["ref_ts"] for r in sel)),
                            "last": timeutil.iso_local(max(r["ref_ts"] for r in sel)),
                            "origins": {o: sum(1 for r in sel if r["origin"] == o) for o in sorted({r["origin"] for r in sel})}}
        out["families"][fam] = fam_out
    db.set_meta(conn, "condition_bins", db.dumps(out))
    conn.commit()
    return out


def aux_summary(conn, settings, now: int, days: int = 90) -> dict:
    """Background features against the labels, before any model uses them: for each feature, how often conditions
    occurred when it was in its upper half versus its lower half (windows that had the feature)."""
    from ..features import background as aux

    cfg = settings.scoring["calibration"]
    allowed, _ = allowed_sources(conn, cfg)
    out: dict = {}
    for fam, phens in cfg["families"].items():
        rows = _latest_rows(dataset(conn, phens, allowed, since=now - days * 86400))
        feats = {}
        for name in aux.NAMES:
            if name.endswith("_missing"):
                continue
            pairs = [(r["aux"].get(name), r["y"]) for r in rows
                     if r["aux"].get(name) is not None and not r["aux"].get("cwa_missing" if name.startswith("cwa") else "obs_missing", 1.0)]
            if not pairs:
                feats[name] = {"n": 0}
                continue
            vals = sorted(v for v, _ in pairs)
            mid = vals[len(vals) // 2]
            hi = [y for v, y in pairs if v >= mid]
            lo = [y for v, y in pairs if v < mid]
            feats[name] = {"n": len(pairs), "split": round(mid, 3),
                           "rate_high": round(sum(hi) / len(hi), 3) if hi else None, "n_high": len(hi),
                           "rate_low": round(sum(lo) / len(lo), 3) if lo else None, "n_low": len(lo)}
        out[fam] = {"windows": len(rows), "features": feats}
    db.set_meta(conn, "aux_eval", db.dumps(out))
    conn.commit()
    return out


def calibration_progress(conn, settings) -> dict:
    """How far each family's probability fit is from starting: labelled windows usable for fitting, by outcome and
    source, against the thresholds in `calibration` (the same selection `consider_challenger` uses)."""
    cfg = settings.scoring["calibration"]
    out = {}
    for fam, phens in cfg["families"].items():
        allowed = calibration_sources(conn, cfg, fam)
        rows = dataset(conn, phens, allowed, min_lead=cfg["min_lead_hours"])
        wins: dict[str, tuple[int, str]] = {r["window_id"]: (r["y"], r["label_source"]) for r in rows}
        pos = sum(y for y, _ in wins.values())
        by_src: dict[str, int] = {}
        for _, src in wins.values():
            by_src[src] = by_src.get(src, 0) + 1
        out[fam] = {"windows": len(wins), "occurred": pos, "not_occurred": len(wins) - pos,
                    "need_windows": int(cfg["min_windows"]), "need_each": int(cfg["min_positives"]),
                    "sources": by_src, "excluded": sorted(set((cfg.get("calibration_exclude") or {}).get(fam) or []))}
    return out

