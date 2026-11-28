from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

from . import __version__, cameras as cammod, crypto, db, preflight, redact, settings as settings_mod, timeutil
from .ingest import references
from .mathutil import weighted_mean
from .models import physics, registry
from .verify import backtest

LABELS = {"FIRE_SS": "日落火燒雲", "FIRE_SR": "朝燒", "SEA": "雲海", "GLAZE": "琉璃光"}
ORDER = ("canvas", "path", "overhead", "clarity", "geom", "layer", "top", "flat", "view", "sea", "light", "thickness",
         "dark")
ROLLUP_KEYS = ("n", "n_windows", "n_pos", "brier", "brier_clim", "bss", "logloss", "auc", "pr_auc", "ece",
               "peak_err_med_min", "hit_precision", "hit_recall")


def _r(x, nd: int = 2):
    return None if x is None else round(float(x), nd)


def stages(conn) -> dict[str, str]:
    out = {}
    for fam in registry.FAMILIES:
        row = registry.champion(conn, fam)
        out[fam] = "calibrated" if row is not None and row["kind"] == "logistic" else "index"
    return out


def best_period(items: list[dict], ratio: float = 0.8, floor: float = 1.0) -> dict | None:
    if not items:
        return None
    i = max(range(len(items)), key=lambda k: items[k]["score"])
    top = items[i]["score"]
    if top < floor:
        return None
    lo = hi = i
    while lo > 0 and items[lo - 1]["score"] >= ratio * top and items[lo - 1]["ts"] == items[lo]["ts"] - 3600:
        lo -= 1
    while hi < len(items) - 1 and items[hi + 1]["score"] >= ratio * top and items[hi + 1]["ts"] == items[hi]["ts"] + 3600:
        hi += 1
    return {"start": timeutil.iso_local(items[lo]["ts"]), "end": timeutil.iso_local(items[hi]["ts"] + 3600),
            "peak_hour": items[i]["hour"], "score": top, "p": items[i]["p"]}


def site_references(settings, site, refs: dict | None) -> dict:
    cfg = settings.models.get("references") or {}
    images = (refs or {}).get(site.id)
    if images is None:
        folder = settings.home / "export" / "refs"
        images = []
        for provider in ("meteoblue", "meteograms"):
            found = references.existing(folder, f"{site.id}_{provider}") if folder.exists() else None
            if found is not None:
                images.append({"provider": provider, "src": f"refs/{found.name}",
                               "link": references.links(site)[0]["url"] if provider == "meteoblue" else "https://meteograms.com/"})
    return {"links": references.links(site) if cfg.get("meteoblue_pages", True) else [], "images": images}


def site_history(conn, settings, now: int, days: int = 30) -> dict:
    """The last `days` days per site: each window's last forecast before it started and what the best available label
    (report, checked camera judge, observed conditions) says happened. Real records only; gaps stay gaps."""
    allowed, _ = backtest.allowed_sources(conn, settings.scoring["calibration"])
    labels = backtest.best_labels(conn, allowed)
    since = now - days * 86400
    preds = {r["window_id"]: r for r in conn.execute(
        """SELECT p.window_id, p.score, p.origin, p.lead_h FROM prediction p JOIN event_window w ON w.window_id=p.window_id
        WHERE w.ref_ts>=? AND w.ref_ts<=? AND p.issue_time=(SELECT MAX(p2.issue_time) FROM prediction p2
        WHERE p2.window_id=p.window_id AND p2.issue_time<=w.start_ts)""", (since, now))}
    out: dict = {}
    for w in conn.execute("""SELECT window_id, site_id, phenomenon, target_key, ref_ts FROM event_window
            WHERE ref_ts>=? AND ref_ts<=? ORDER BY ref_ts""", (since, now)):
        p, lab = preds.get(w["window_id"]), labels.get(w["window_id"])
        if p is None and lab is None:
            continue
        site = out.setdefault(w["site_id"], {"fire": [], "SEA": {}, "GLAZE": {}})
        obs = None if lab is None else {"occurred": int(lab["occurred"]), "grade": lab["grade"], "source": lab["source"]}
        if w["phenomenon"] in ("FIRE_SS", "FIRE_SR"):
            note = conn.execute("SELECT note FROM label WHERE window_id=? AND source=?",
                                (w["window_id"], lab["source"])).fetchone() if lab else None
            if obs is not None and note is not None:
                obs["note"] = note[0]
            site["fire"].append({"date": w["target_key"], "ph": w["phenomenon"],
                                 "score": _r(p["score"], 1) if p else None, "origin": p["origin"] if p else None,
                                 "lead_h": _r(p["lead_h"], 1) if p else None, "obs": obs})
        else:
            day = w["target_key"][:10]
            d = site[w["phenomenon"]].setdefault(day, {"date": day, "max": None, "best_hour": None, "hours": 0,
                                                       "labeled": 0, "occurred": 0, "origin": None})
            if p is not None and p["score"] is not None:
                d["hours"] += 1
                if d["max"] is None or p["score"] > d["max"]:
                    d["max"], d["best_hour"], d["origin"] = _r(p["score"], 1), w["target_key"][11:13], p["origin"]
            if obs is not None:
                d["labeled"] += 1
                d["occurred"] += obs["occurred"]
    for site in out.values():
        for ph in ("SEA", "GLAZE"):
            site[ph] = [site[ph][k] for k in sorted(site[ph])]
    return out


def accuracy_summary(conn) -> dict:
    """Index bands against observed conditions (computed each run by backtest.condition_bins)."""
    return db.loads(db.get_meta(conn, "condition_bins")) or {}


def build_forecast(conn, settings, now: int, notes: list[str] | None, refs: dict | None = None) -> dict:
    latest = conn.execute("SELECT MAX(issue_time) FROM prediction WHERE origin='live'").fetchone()[0]
    phys = registry.champion(conn, registry.PHYSICS)
    out = {"generated_at": timeutil.iso_local(now), "issue_time": timeutil.iso_local(latest), "version": __version__,
           "stages": stages(conn), "physics_version": phys["model_version"] if phys else None,
           "notes": list(notes or []), "sources": {"models": [], "meteoblue": False}, "sites": [],
           "site_list": [{"site_id": x.id, "name": x.name, "elev_m": x.elev_m, "phenomena": list(x.phenomena)}
                         for x in settings.active_sites],
           "history": site_history(conn, settings, now), "accuracy": accuracy_summary(conn),
           "history_notes": {sid: {"fire": why} for sid, why in
                             ((settings.scoring.get("observations") or {}).get("no_metar_reason") or {}).items()},
           "last_run": _last_run(conn)}
    if latest is None:
        return out
    params = registry.physics_params(conn)
    weights = physics.model_weights(settings, params)
    # background members are scored and kept, but stay out of the published score until backtests let them in
    active_bg = {m for m, v in (params.get("shadow") or {}).items() if (v or {}).get("active")}
    background = physics.shadow_members(settings) - active_bg
    comps: dict[str, list] = {}
    bg_of: dict[str, list] = {}
    for r in conn.execute("SELECT window_id, model, components FROM feature_snapshot WHERE issue_time=?", (latest,)):
        if r["model"] in background:
            bg_of.setdefault(r["window_id"], []).append(r["model"])
            continue
        comps.setdefault(r["window_id"], []).append((r["model"], db.loads(r["components"])))
    rank = {m: i for i, m in enumerate([*settings.model_ids, "meteoblue"])}
    used = sorted({m for lst in comps.values() for m, _ in lst}, key=lambda m: rank.get(m, len(rank)))
    bg_used = sorted({m for lst in bg_of.values() for m in lst})
    out["sources"] = {"models": [m for m in used if m != "meteoblue"], "meteoblue": "meteoblue" in used,
                      "background": bg_used}
    by_site: dict[str, dict] = {}
    rows = conn.execute(
        """SELECT p.*, w.start_ts, w.end_ts, w.ref_ts, w.sun_az FROM prediction p JOIN event_window w
        ON w.window_id=p.window_id WHERE p.issue_time=? AND p.origin='live' ORDER BY w.start_ts""", (latest,)).fetchall()
    for p in rows:
        cl = comps.get(p["window_id"], [])
        keys = sorted(cl[0][1], key=lambda k: ORDER.index(k) if k in ORDER else len(ORDER)) if cl else []
        mean_c = {k: _r(weighted_mean([c.get(k) for _, c in cl], [weights.get(m, 1.0) for m, _ in cl]), 3) for k in keys}
        item = {"window_id": p["window_id"], "phenomenon": p["phenomenon"], "label": LABELS[p["phenomenon"]],
                "score": _r(p["score"], 1), "p": _r(p["p"], 3), "stage": p["p_source"], "confidence": p["confidence"],
                "spread": _r(p["spread"], 1), "n_models": p["n_models"], "lead_h": _r(p["lead_h"], 1),
                "members": sorted((m for m, _ in cl), key=lambda m: rank.get(m, len(rank))), "components": mean_c,
                "background": sorted(bg_of.get(p["window_id"], [])),
                "ask_report": p["p"] is not None and 0.35 <= p["p"] <= 0.65}
        bucket = by_site.setdefault(p["site_id"], {"fire": [], "SEA": [], "GLAZE": []})
        if p["phenomenon"] in ("FIRE_SS", "FIRE_SR"):
            item.update({"date": p["target_key"], "start": timeutil.iso_local(p["start_ts"]),
                         "end": timeutil.iso_local(p["end_ts"]), "ref": timeutil.iso_local(p["ref_ts"]),
                         "peak": timeutil.iso_local(p["peak_ts"]), "peak_lo": timeutil.iso_local(p["peak_lo_ts"]),
                         "peak_hi": timeutil.iso_local(p["peak_hi_ts"]),
                         "light_edge": timeutil.iso_local(p["light_edge_ts"]),
                         "light_edge_kind": "last" if p["phenomenon"] == "FIRE_SS" else "first",
                         "sun_az": _r(p["sun_az"], 1)})
            bucket["fire"].append(item)
        else:
            item.update({"hour": p["target_key"], "start": timeutil.iso_local(p["start_ts"]), "ts": p["start_ts"]})
            bucket[p["phenomenon"]].append(item)
    for site in settings.active_sites:
        d = by_site.get(site.id)
        if d is None:
            continue
        out["sites"].append({"site_id": site.id, "name": site.name, "lat": site.lat, "lon": site.lon,
                             "elev_m": site.elev_m, "type": site.type, "phenomena": list(site.phenomena),
                             "fire": d["fire"], "sea": d["SEA"], "glaze": d["GLAZE"],
                             "sea_best": best_period(d["SEA"]), "glaze_best": best_period(d["GLAZE"]),
                             "references": site_references(settings, site, refs)})
    return out


def _last_run(conn) -> dict | None:
    r = conn.execute("SELECT run_id, kind, status, started_at, steps FROM run_log WHERE kind='hourly' "
                     "AND status!='running' ORDER BY started_at DESC LIMIT 1").fetchone()
    if r is None:
        return None
    steps = db.loads(r["steps"]) or {}
    failed = {k: v.get("error") for k, v in steps.items() if isinstance(v, dict) and v.get("ok") is False}
    return {"status": r["status"], "started_at": timeutil.iso_local(r["started_at"]), "failed": failed}


def observations_status(conn, settings, now: int) -> dict:
    """What the observation labels did, where the airport reports and station history came from, and the summaries
    computed from them. Times are local; positions and elevations are as the archive reported them."""
    from .mathutil import haversine_km

    st = db.loads(db.get_meta(conn, "obs_label_status")) or {}
    if st.get("at"):
        st["at_local"] = timeutil.iso_local(st["at"])
    for k in ("metar", "station"):
        if (st.get(k) or {}).get("last_ok"):
            st[k]["last_ok_local"] = timeutil.iso_local(st[k]["last_ok"])
    hist = db.loads(db.get_meta(conn, "cwa_hist_status")) or {}
    for k in ("tried_at", "fetched_at", "first", "last"):
        if hist.get(k):
            hist[f"{k}_local"] = timeutil.iso_local(hist[k])
    ocfg = settings.scoring.get("observations") or {}
    meta = db.loads(db.get_meta(conn, "metar_stations")) or {}
    sites = {x.id: x for x in settings.sites}
    metar = {}
    for site_id, icaos in (ocfg.get("metar_stations") or {}).items():
        site = sites.get(site_id)
        rows = []
        for icao in icaos or []:
            m = meta.get(icao) or {}
            dist = (round(haversine_km(site.lat, site.lon, m["lat"], m["lon"]), 1)
                    if site is not None and m.get("lat") is not None and m.get("lon") is not None else None)
            elev = m.get("elev_m")
            rows.append({"icao": icao, "distance_km": dist,
                         "elev_m": elev if elev is not None else (ocfg.get("airport_elev_m") or {}).get(icao),
                         "elev_from": "iem" if elev is not None else "config"})
        metar[site_id] = rows
    # sites with sunrise/sunset windows but no airport configured, and why (shown with their history)
    no_metar = {s.id: (ocfg.get("no_metar_reason") or {}).get(s.id) for s in settings.active_sites
                if any(p.startswith("FIRE") for p in s.phenomena) and s.id not in metar}
    first = {r["source"]: r["first"] for r in conn.execute(
        "SELECT 'aux' AS source, MIN(issue_time) AS first FROM aux_feature")}
    return {"status": st, "history": hist, "metar_stations": metar, "no_metar": no_metar,
            "aux_since": timeutil.iso_local(first["aux"]) if first.get("aux") else None,
            "condition_bins": db.loads(db.get_meta(conn, "condition_bins")) or {},
            "aux_eval": db.loads(db.get_meta(conn, "aux_eval")) or {},
            "calibration": backtest.calibration_progress(conn, settings)}


def camera_status(conn, settings, now: int) -> dict:
    """Aggregate camera and judge health. Frames themselves are never published."""
    since = now - 86400
    stats = {r["camera_id"]: dict(r) for r in conn.execute(
        """SELECT camera_id, SUM(ok) AS ok, SUM(1 - ok) AS errors, MAX(CASE WHEN ok=1 THEN ts END) AS last_ok
        FROM frame WHERE ts>=? GROUP BY camera_id""", (since,))}
    last_err = {r["camera_id"]: r["error"] for r in conn.execute(
        """SELECT f.camera_id, f.error FROM frame f JOIN (SELECT camera_id, MAX(ts) AS t FROM frame
        WHERE ok=0 AND ts>=? GROUP BY camera_id) m ON m.camera_id=f.camera_id AND m.t=f.ts WHERE f.ok=0""", (since,))}
    phen = {s.id: set(s.phenomena) for s in settings.sites}
    cams = []
    for c in cammod.load_all(settings):
        st = stats.get(c["id"], {})
        use = cammod.uses(c) & phen.get(c.get("site_id"), cammod.uses(c))
        cams.append({"id": c["id"], "site_id": c.get("site_id"), "capture": c.get("capture", "none"),
                     "active": cammod.active(c), "use": sorted(use), "source": c.get("source"),
                     "license": c.get("license"), "road": c.get("road"), "mile": c.get("mile"),
                     "ok_24h": int(st.get("ok") or 0), "errors_24h": int(st.get("errors") or 0),
                     "last_ok": timeutil.iso_local(st["last_ok"]) if st.get("last_ok") else None,
                     "last_error": (last_err.get(c["id"]) or None) and str(last_err[c["id"]])[:160]})
    auto = {r["source"]: {"n": r["n"], "learned": r["learned"] or 0} for r in conn.execute(
        """SELECT source, COUNT(*) AS n, SUM(CASE WHEN annotator LIKE 'learned:%' THEN 1 ELSE 0 END) AS learned
        FROM label WHERE source IN ('webcam','webcam_sea','webcam_glaze') AND created_at>=? GROUP BY source""",
        (now - 30 * 86400,))}
    return {"cameras": cams, "judges": db.loads(db.get_meta(conn, "judges_summary")) or {},
            "labels_30d": auto, "list_refresh": db.loads(db.get_meta(conn, "cameras_refresh")),
            "shortlist": camera_shortlist(settings)}


def camera_shortlist(settings) -> dict:
    """The hand-checked camera list (config/camera_shortlist.yaml): what each view showed when it was opened."""
    import yaml

    path = settings.root / "config" / "camera_shortlist.yaml"
    if not path.exists():
        return {}
    try:
        d = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception as exc:  # a broken edit must not stop the export
        return {"error": f"{type(exc).__name__}: {exc}"[:200]}
    approved = {c.get("cctv_id") or c.get("id") for c in cammod.load_all(settings) if cammod.active(c)}
    snaps: dict = {}
    cache = settings.home / cammod.LIST_CACHE
    if cache.exists():  # the list the hourly run keeps; never downloaded here
        try:
            from .ingest import cctv

            snaps = {r["id"]: r.get("snapshot_url") for r in cctv.parse_list(cache.read_bytes())}
        except Exception:
            snaps = {}
    cams = []
    for c in d.get("cameras") or []:
        item = {k: c.get(k) for k in ("site_id", "kind", "id", "name", "distance_km", "bearing_deg", "sky", "facing",
                                     "view", "verdict", "url")}
        item["use"] = list(c.get("use") or [])
        item["approved"] = c.get("id") in approved
        if c.get("kind") == "thb":
            item["snapshot_url"] = snaps.get(c.get("id"))
            item["in_list"] = (c.get("id") in snaps) if snaps else None
        cams.append(item)
    return {"checked_at": d.get("checked_at"), "cameras": cams}


def repo_info() -> dict:
    repo = os.environ.get("GITHUB_REPOSITORY")
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    return {"repo": repo, "url": f"{server}/{repo}" if repo else None}


def web_review(conn, settings, now: int, out_dir: Path | None = None) -> dict:
    """Spot-check queue for the web page: windows the camera judges are least sure about, with the judges' answers
    and, if a viewing key is set, the names of encrypted thumbnails (decrypted only in the viewer's browser)."""
    from .label import review_sheet

    names = {s.id: s.name for s in settings.sites}
    items = []
    for c in review_sheet.candidates(conn, settings, now):
        w, res = c["window"], c["judge"]
        thumbs = []
        for r in conn.execute("SELECT camera_id, slot, ts, data FROM thumb WHERE window_id=? ORDER BY camera_id, ts",
                              (w["window_id"],)):
            name = hashlib.sha1(f"{w['window_id']}|{r['camera_id']}|{r['slot']}".encode()).hexdigest()[:20] + ".bin"
            if out_dir is not None:
                (out_dir / name).write_bytes(r["data"])
            thumbs.append({"camera_id": r["camera_id"], "slot": r["slot"], "time": timeutil.to_local(r["ts"]).strftime("%H:%M"),
                           "file": f"thumbs/{name}"})
        key = w["target_key"]
        fire = w["phenomenon"] in ("FIRE_SS", "FIRE_SR")
        items.append({"window_id": w["window_id"], "site_id": w["site_id"], "site": names.get(w["site_id"], w["site_id"]),
                      "phenomenon": w["phenomenon"], "date": key if fire else key.split("T")[0],
                      "hour": "" if fire else int(key.split("T")[1]),
                      "start": timeutil.iso_local(w["start_ts"]), "end": timeutil.iso_local(w["end_ts"]),
                      "hint_time": timeutil.to_local(w["ref_ts"] if fire else w["start_ts"] + 1800).strftime("%H:%M"),
                      "judge_p": _r(res["p"], 3), "judge": res["annotator"], "judge_occurred": res["occurred"],
                      "uncertainty": c["uncertainty"], "thumbs": thumbs})
    return {"items": items, "thumbs_enabled": crypto.view_key() is not None}


def recent_judgements(conn, settings, now: int, days: int = 7) -> list[dict]:
    names = {s.id: s.name for s in settings.sites}
    out = []
    for r in conn.execute(
            """SELECT l.*, w.start_ts, w.ref_ts FROM label l JOIN event_window w ON w.window_id=l.window_id
            WHERE l.source IN ('webcam','webcam_sea','webcam_glaze','report') AND w.end_ts>=?
            ORDER BY w.start_ts DESC LIMIT 60""", (now - days * 86400,)):
        out.append({"window_id": r["window_id"], "site": names.get(r["site_id"], r["site_id"]),
                    "phenomenon": r["phenomenon"], "target_key": r["target_key"], "source": r["source"],
                    "occurred": r["occurred"], "grade": r["grade"], "quality": _r(r["quality"], 2),
                    "annotator": r["annotator"]})
    return out


def background_status(conn, settings) -> dict:
    """What the CWA background inputs delivered, and whether backtests let them into the forecast yet."""
    phys = registry.champion(conn, registry.PHYSICS)
    params = db.loads(phys["params"]) if phys is not None else {}
    shadow_eval = db.loads(db.get_meta(conn, "shadow_eval")) or {}
    members = {}
    for m in sorted(physics.shadow_members(settings)):
        st = shadow_eval.get(m) or {}
        first = conn.execute("SELECT MIN(issue_time) FROM feature_snapshot WHERE model=?", (m,)).fetchone()[0]
        members[m] = {"active": bool(((params.get("shadow") or {}).get(m) or {}).get("active")), "n": st.get("n", 0),
                      "since": timeutil.iso_local(first) if first else None,
                      "diff_mean": _r(st.get("diff_mean"), 5), "diff_ci": [_r(x, 5) for x in st.get("diff_ci") or []],
                      "brier_with": _r(st.get("brier_with"), 4), "brier_without": _r(st.get("brier_without"), 4)}
    aux = {}
    for fam in registry.FAMILIES:
        chal = conn.execute("SELECT metrics FROM model_registry WHERE family=? ORDER BY created_at DESC LIMIT 1",
                            (fam,)).fetchone()
        aux[fam] = ((db.loads(chal["metrics"]) or {}).get("aux") if chal is not None else None)
    wrf = db.loads(db.get_meta(conn, "cwa_wrf_status")) or {}
    if wrf.get("init"):
        wrf["init_local"] = timeutil.iso_local(wrf["init"])
        wrf["fetched_local"] = timeutil.iso_local(wrf["fetched_at"])
    obs = db.loads(db.get_meta(conn, "cwa_obs_status")) or {}
    if obs.get("fetched_at"):
        obs["fetched_local"] = timeutil.iso_local(obs["fetched_at"])
        for roles in (obs.get("sites") or {}).values():
            for v in roles.values():
                v["time"] = timeutil.iso_local(v.pop("ts")) if v.get("ts") else None
    town = db.loads(db.get_meta(conn, "cwa_town_status")) or {}
    if town.get("fetched_at"):
        town["fetched_local"] = timeutil.iso_local(town["fetched_at"])
    return {"members": members, "aux": aux, "cwa_wrf": wrf, "cwa_wrf_error": db.loads(db.get_meta(conn, "cwa_wrf_error")),
            "cwa_obs": obs, "cwa_town": town,
            "cwa_key": bool(os.environ.get(((settings.models.get("providers") or {}).get("cwa") or {}).get("api_key_env", "CWA_API_KEY")))}


def build_metrics(conn, settings, now: int, notes: list[str] | None) -> dict:
    groups: dict = {}
    for r in conn.execute("SELECT * FROM metric_rollup WHERE date=(SELECT MAX(date) FROM metric_rollup)"):
        item = {k: (_r(r[k], 4) if isinstance(r[k], float) else r[k]) for k in ROLLUP_KEYS}
        item["reliability"] = db.loads(r["reliability"])
        if r["extra"]:
            item.update(db.loads(r["extra"]))
        groups.setdefault(r["phenomenon"], {}).setdefault(r["model_version"], {})[r["lead_bucket"]] = item
    models = {}
    for fam in (*registry.FAMILIES, registry.PHYSICS):
        champ = registry.champion(conn, fam)
        chal = conn.execute(
            "SELECT * FROM model_registry WHERE family=? AND status='challenger' ORDER BY created_at DESC LIMIT 1",
            (fam,)).fetchone()
        models[fam] = {
            "champion": None if champ is None else {"version": champ["model_version"], "kind": champ["kind"],
                                                    "promoted_at": timeutil.iso_local(champ["promoted_at"]),
                                                    "metrics": db.loads(champ["metrics"]),
                                                    "params": db.loads(champ["params"]) if fam == registry.PHYSICS else None},
            "challenger": None if chal is None else {"version": chal["model_version"],
                                                     "created_at": timeutil.iso_local(chal["created_at"]),
                                                     "metrics": db.loads(chal["metrics"])},
        }
    allowed, agreement = backtest.allowed_sources(conn, settings.scoring["calibration"])
    by_source: dict = {}
    for r in conn.execute("SELECT source, phenomenon, COUNT(*) AS n, SUM(occurred) AS pos FROM label GROUP BY source, phenomenon"):
        by_source.setdefault(r["source"], {})[r["phenomenon"]] = {"n": r["n"], "positive": r["pos"]}
    runs = [{"run_id": r["run_id"], "kind": r["kind"], "status": r["status"],
             "started_at": timeutil.iso_local(r["started_at"]), "steps": db.loads(r["steps"])}
            for r in conn.execute("SELECT * FROM run_log ORDER BY started_at DESC LIMIT 6")]
    used = conn.execute("SELECT COALESCE(SUM(weight),0) FROM nwp_run WHERE fetched_at>=?", (now - 86400,)).fetchone()[0]
    origins = {r["origin"]: {"n": r["n"], "issues": r["issues"], "first": timeutil.iso_local(r["lo"]),
                             "last": timeutil.iso_local(r["hi"])}
               for r in conn.execute("""SELECT origin, COUNT(*) AS n, COUNT(DISTINCT issue_time) AS issues,
                                     MIN(issue_time) AS lo, MAX(issue_time) AS hi FROM prediction GROUP BY origin""")}
    pf = preflight.latest(conn) or {}
    return {
        "generated_at": timeutil.iso_local(now),
        "stages": stages(conn),
        "rollup": groups,
        "models": models,
        "labels": {"by_source": by_source, "allowed_sources": allowed, "agreement": agreement},
        "health": {**backtest.health(conn, now), "recent_runs": runs},
        "budget": {"weighted_calls_24h": round(float(used), 1),
                   "limit_per_day": settings.models.get("budget", {}).get("per_day")},
        "drift": db.loads(db.get_meta(conn, "drift")),
        "baselines": db.loads(db.get_meta(conn, "baselines")),
        "positive_only": db.loads(db.get_meta(conn, "positive_only")),
        "predictions_by_origin": origins,
        "data_sources": {"checked_at": pf.get("checked_at"), "usable_models": pf.get("usable_models"),
                         "forecast": {k: (pf.get("forecast") or {})[k] for k in settings.model_ids
                                      if k in (pf.get("forecast") or {})},
                         "air_quality": pf.get("air_quality"), "metadata": pf.get("metadata"),
                         "meteoblue": pf.get("meteoblue"), "single_runs": pf.get("single_runs")},
        "review": db.loads(db.get_meta(conn, "review_queue")) or [],
        "imagery": {**camera_status(conn, settings, now), "recent": recent_judgements(conn, settings, now),
                    "thumbs_enabled": crypto.view_key() is not None,
                    "key_salt": crypto.salt_for().decode("utf-8"), "key_iterations": crypto.ITERATIONS,
                    "key_check": crypto.key_check(crypto.view_key()) if crypto.view_key() else None},
        "background": background_status(conn, settings),
        "observations": observations_status(conn, settings, now),
        "repo": repo_info(),
        "notes": list(notes or []),
    }


def build_sites(settings) -> list[dict]:
    return [{"site_id": s.id, "name": s.name, "lat": s.lat, "lon": s.lon, "elev_m": s.elev_m, "type": s.type,
             "phenomena": list(s.phenomena), "view_az": list(s.view_az), "enabled": s.active, "source": s.source,
             "notes": s.notes} for s in settings.sites]


def _write(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(redact.data(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
    os.replace(tmp, path)


def export(conn, settings, now: int, notes: list[str] | None = None, refs: dict | None = None) -> Path:
    out = settings.dir("export")
    _write(out / "forecast.json", build_forecast(conn, settings, now, notes, refs))
    _write(out / "metrics.json", build_metrics(conn, settings, now, notes))
    _write(out / "sites.json", build_sites(settings))
    thumbs = out / "thumbs"
    _rmtree(thumbs)
    thumbs.mkdir()
    _write(out / "review.json", web_review(conn, settings, now, thumbs))
    cand = settings.home / "camera_candidates.json"
    if cand.exists():
        shutil.copy2(cand, out / "candidates.json")
    return out


def _force_remove(func, path, _info):
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _rmtree(path: Path) -> None:
    if not path.exists():
        return
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_force_remove)
    else:
        shutil.rmtree(path, onerror=_force_remove)


def build_site(settings) -> Path:
    out = settings.home / "site_build"
    _rmtree(out)
    shutil.copytree(settings.root / "site", out)
    data = out / "data"
    data.mkdir(exist_ok=True)
    for name in ("forecast.json", "metrics.json", "sites.json", "review.json", "candidates.json"):
        src = settings.home / "export" / name
        if src.exists():
            shutil.copy2(src, data / name)
    if (settings.home / "export" / "thumbs").exists():
        shutil.copytree(settings.home / "export" / "thumbs", data / "thumbs", dirs_exist_ok=True)
    refs = settings.home / "export" / "refs"
    if refs.exists():
        shutil.copytree(refs, out / "refs", dirs_exist_ok=True)
    (out / ".nojekyll").write_text("", encoding="utf-8")
    scrub_tree(out)
    return out


TEXT_SUFFIXES = {".json", ".html", ".js", ".css", ".csv", ".txt", ".md", ".xml", ".svg"}


def scrub_tree(folder: Path) -> list[str]:
    """Last check before anything is published: no file may contain a secret value."""
    hits = []
    for p in sorted(folder.rglob("*")):
        if not p.is_file():
            continue
        raw = p.read_bytes()
        if not redact.found(raw):
            continue
        hits.append(p.relative_to(folder).as_posix())
        if p.suffix.lower() in TEXT_SUFFIXES:
            p.write_bytes(redact.data(raw))
        else:
            p.unlink()
    if hits:
        print(f"publish: masked secrets in {', '.join(hits)}", file=sys.stderr)
    return hits


def _git(args: list[str], cwd: Path, secret: str | None = None) -> None:
    res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if res.returncode != 0:
        msg = (res.stderr or res.stdout or "").strip()
        if secret:
            msg = msg.replace(secret, "***")
        raise RuntimeError(f"git {args[0]} failed: {msg[:500]}")


def push(out: Path, repo: str, token: str, settings, now: int) -> None:
    work = settings.home / "publish_git"
    _rmtree(work)
    shutil.copytree(out, work)
    _git(["init", "-q"], work)
    _git(["checkout", "-q", "-b", "main"], work)
    _git(["add", "-A"], work)
    _git(["-c", "user.name=skyglow-bot", "-c", "user.email=skyglow-bot@users.noreply.github.com", "commit", "-q",
          "-m", f"forecast {timeutil.iso_local(now)}"], work)
    _git(["push", "-q", "--force", f"https://x-access-token:{token}@github.com/{repo}.git", "main"], work, secret=token)


def main() -> int:
    s = settings_mod.load()
    conn = db.connect(s.db_path)
    now = timeutil.now_ts()
    try:
        if not (s.home / "export" / "forecast.json").exists():
            export(conn, s, now)
    finally:
        conn.close()
    out = build_site(s)
    repo, token = os.environ.get("SITE_REPO"), os.environ.get("PAGES_TOKEN")
    if not repo or not token:
        print(f"SITE_REPO or PAGES_TOKEN not set; site built at {out}")
        return 0
    push(out, repo, token, s, now)
    print(f"published to {repo}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
