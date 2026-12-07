from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

from . import __version__, cameras as cammod, crypto, db, preflight, redact, settings as settings_mod, timeutil
from .ingest import airports, meteoblue
from .mathutil import weighted_mean
from .models import physics, registry
from .verify import backtest

LABELS = {"FIRE_SR": "日出火燒雲", "FIRE_SS": "日落火燒雲", "SEA": "日出雲海", "GLAZE": "琉璃光"}
ORDER = ("canvas", "path", "overhead", "clarity", "geom", "layer", "top", "flat", "view", "sea", "light", "thickness",
         "dark")
ROLLUP_KEYS = ("n", "n_windows", "n_pos", "brier", "brier_clim", "bss", "logloss", "auc", "pr_auc", "ece",
               "peak_err_med_min", "hit_precision", "hit_recall")
FIRE = ("FIRE_SS", "FIRE_SR")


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


def site_links(site, streams: dict | None = None) -> list[dict]:
    """Reference pages for the same spot (links only; nothing fetched from them): forecasts elsewhere, and the
    official live streams of config/cameras.yaml (capture: none; YouTube may not be captured, only linked)."""
    return [{"label": "meteoblue 7 日", "url": meteoblue.page_url(site, "week")},
            {"label": "meteoblue 多模式", "url": meteoblue.page_url(site, "forecast/multimodel")},
            {"label": "Meteograms", "url": "https://meteograms.com/"},
            *[{"label": f"即時影像：{c.get('facing') or c['id']}", "url": c["stream"]} for c in (streams or {}).get(site.id, [])]]


def site_history(conn, settings, now: int, days: int = 14) -> dict:
    """The last `days` days per site and phenomenon: each window's last forecast before it started and what the best
    available label (report, checked camera judge, observed conditions) says happened. Real records only."""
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
        per = out.setdefault(w["site_id"], {}).setdefault(w["phenomenon"], {})
        obs = None if lab is None else {"occurred": int(lab["occurred"]), "grade": lab["grade"], "source": lab["source"]}
        if w["phenomenon"] in FIRE:
            note = conn.execute("SELECT note FROM label WHERE window_id=? AND source=?",
                                (w["window_id"], lab["source"])).fetchone() if lab else None
            if obs is not None and note is not None:
                obs["note"] = note[0]
            per[w["target_key"]] = {"date": w["target_key"], "score": _r(p["score"], 1) if p else None,
                                    "origin": p["origin"] if p else None, "obs": obs}
        else:
            day = timeutil.iso_local(w["ref_ts"])[:10]
            d = per.setdefault(day, {"date": day, "max": None, "best_hour": None, "hours": 0, "labeled": 0,
                                     "occurred": 0, "origin": None})
            if p is not None and p["score"] is not None:
                d["hours"] += 1
                if d["max"] is None or p["score"] > d["max"]:
                    d["max"], d["best_hour"], d["origin"] = _r(p["score"], 1), w["target_key"][11:13], p["origin"]
            if obs is not None:
                d["labeled"] += 1
                d["occurred"] += obs["occurred"]
    return {sid: {ph: [v[k] for k in sorted(v)] for ph, v in per.items()} for sid, per in out.items()}


def accuracy_summary(conn) -> dict:
    """Index bands against observed conditions (computed each run by backtest.condition_bins)."""
    return db.loads(db.get_meta(conn, "condition_bins")) or {}


def _latest_items(conn, settings, latest: int) -> tuple[dict, dict]:
    """{window_id: published item} for the newest live issue, plus the members kept in the background."""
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
    feats = {}
    for r in conn.execute("""SELECT window_id, features FROM feature_snapshot WHERE issue_time=? AND model IN
            (SELECT model FROM feature_snapshot WHERE issue_time=? LIMIT 1)""", (latest, latest)):
        f = db.loads(r["features"]) or {}
        feats[r["window_id"]] = {k: f.get(k) for k in ("horizon_deg_at_sun", "sun_az_deg") if f.get(k) is not None}
    rank = {m: i for i, m in enumerate([*settings.model_ids, "meteoblue"])}
    items: dict = {}
    used: set = set()
    rows = conn.execute(
        """SELECT p.*, w.start_ts, w.end_ts, w.ref_ts, w.sun_az FROM prediction p JOIN event_window w
        ON w.window_id=p.window_id WHERE p.issue_time=? AND p.origin='live' ORDER BY w.start_ts""", (latest,)).fetchall()
    for p in rows:
        cl = comps.get(p["window_id"], [])
        used |= {m for m, _ in cl}
        keys = sorted(cl[0][1], key=lambda k: ORDER.index(k) if k in ORDER else len(ORDER)) if cl else []
        mean_c = {k: _r(weighted_mean([c.get(k) for _, c in cl], [weights.get(m, 1.0) for m, _ in cl]), 3) for k in keys}
        item = {"window_id": p["window_id"], "site_id": p["site_id"], "phenomenon": p["phenomenon"],
                "score": _r(p["score"], 1), "p": _r(p["p"], 3), "stage": p["p_source"], "confidence": p["confidence"],
                "spread": _r(p["spread"], 1), "n_models": p["n_models"], "lead_h": _r(p["lead_h"], 1),
                "members": sorted((m for m, _ in cl), key=lambda m: rank.get(m, len(rank))), "components": mean_c,
                "background": sorted(bg_of.get(p["window_id"], [])), "ts": p["start_ts"],
                "start": timeutil.iso_local(p["start_ts"]), "end": timeutil.iso_local(p["end_ts"]),
                **feats.get(p["window_id"], {})}
        if p["phenomenon"] in FIRE:
            item.update({"date": p["target_key"], "ref": timeutil.iso_local(p["ref_ts"]),
                         "peak": timeutil.iso_local(p["peak_ts"]), "peak_lo": timeutil.iso_local(p["peak_lo_ts"]),
                         "peak_hi": timeutil.iso_local(p["peak_hi_ts"]),
                         "light_edge": timeutil.iso_local(p["light_edge_ts"]), "sun_az": _r(p["sun_az"], 1)})
        else:
            item["hour"] = p["target_key"]
        items[p["window_id"]] = item
    models = sorted(used, key=lambda m: rank.get(m, len(rank)))
    return items, {"models": [m for m in models if m != "meteoblue"], "meteoblue": "meteoblue" in used,
                   "background": sorted({m for lst in bg_of.values() for m in lst})}


def nowcast_items(conn) -> tuple[dict, dict]:
    """Short-range cloud-sea probabilities of the newest issue ({site_id: [hour items with the model's and
    climatology's probability]}) and what the pages say about the model: when it was trained, on what, and per page
    and lead whether the model or climatology is shown and how both did on days the model had not seen
    (skyglow.nowcast). `meta["pages"][page]` holds each page's per-lead checks."""
    model = db.loads(db.get_meta(conn, "nowcast_model")) or {}
    status = db.loads(db.get_meta(conn, "nowcast_status")) or {}
    meta: dict = {"available": bool(model.get("leads"))}
    if model:
        def bins_of(m):
            out = []
            for b in (m or {}).get("bins") or []:
                k = b.get("k")
                if k is None and b.get("obs") is not None:          # models trained before 'k' was kept
                    k = round(b["obs"] * b.get("n", 0))
                out.append({"lo": b.get("lo"), "hi": b.get("hi"), "n": b.get("n"), "k": k})
            return out

        def lead_view(v):
            use = v.get("use", "model")
            m = v.get("model") or v.get("all") or {}
            c = v.get("climatology") or {}
            shown = m if use == "model" else (c or m)
            return {"use": use, "why": v.get("why"), "n": m.get("n"), "pos": m.get("pos"), "base": m.get("base"),
                    "days": v.get("days"), "bss": m.get("bss"), "bss_range": v.get("bss_range"), "auc": m.get("auc"),
                    "auc_clim": m.get("auc_clim"), "said": m.get("said"), "hit": m.get("hit"),
                    "caught": m.get("caught"), "bins": bins_of(shown)}

        leads, checked, pages = {}, {}, {}
        for h, v in sorted((model.get("leads") or {}).items(), key=lambda kv: int(kv[0])):
            if "coef" not in v:
                continue
            leads[h] = lead_view(v)
            for name, pv in (v.get("pages") or {}).items():
                pages.setdefault(name, {})[h] = lead_view(pv)
            ch = v.get("checked") or {}
            if ch.get("n"):
                checked[h] = {k: ch.get(k) for k in ("n", "pos", "bss", "auc")}
        period = model.get("period") or [None, None]
        meta.update(version=model.get("version"), trained_at=_iso(model.get("trained_at")), days=model.get("days"),
                    period=[_iso(period[0]), _iso(period[1])], runs=model.get("runs"), truth=model.get("truth"),
                    pairs=model.get("pairs"), thresholds=model.get("thresholds"), folds=model.get("folds"),
                    gate_q=model.get("gate_q"), gate_min=model.get("gate_min"), gate_min_pos=model.get("gate_min_pos"),
                    boot=model.get("boot"), sea_span_h=model.get("sea_span_h"), leads=leads, pages=pages,
                    checked=checked, nwp_model=model.get("nwp_model"))
    pred = (status.get("predict") or {})
    meta["satellite_hour"] = pred.get("satellite_hour")
    latest = conn.execute("SELECT MAX(issue_time) FROM nowcast_pred").fetchone()[0]
    items: dict = {}
    if latest is None:
        return items, meta
    meta["issue"] = _iso(latest)
    for r in conn.execute("""SELECT site_id, target_ts, lead_h, p, p_clim, basis FROM nowcast_pred WHERE issue_time=?
            ORDER BY target_ts""", (latest,)):
        items.setdefault(r["site_id"], []).append({"ts": r["target_ts"], "start": _iso(r["target_ts"]), "lead": r["lead_h"],
                                                   "p": float(r["p"]), "p_clim": None if r["p_clim"] is None else float(r["p_clim"]),
                                                   "basis": r["basis"]})
    return items, meta


def nowcast_for_page(site, items: list[dict], meta: dict, page: str, span) -> list[dict]:
    """The hours this page cares about at this spot (skyglow.nowcast.hours), each with the probability the page's own
    check picked: the model's, or climatology's ("clim")."""
    if not items:
        return []
    from .nowcast import hours as nc_hours

    t0 = min(x["ts"] for x in items)
    n = (max(x["ts"] for x in items) - t0) // 3600 + 1
    keep = nc_hours.page_hours(site, t0, int(n), page, span)
    leads = (meta.get("pages") or {}).get(page) or meta.get("leads") or {}
    out = []
    for x in items:
        if not keep[(x["ts"] - t0) // 3600]:
            continue
        use = (leads.get(str(x["lead"])) or {}).get("use", x.get("basis", "model"))
        p = x["p"] if use == "model" or x.get("p_clim") is None else x["p_clim"]
        out.append({"ts": x["ts"], "start": x["start"], "lead": x["lead"], "p": round(p, 3), "basis": use})
    return out


def nowcast_page_meta(meta: dict, page: str) -> dict:
    """The model block one page shows: its own per-lead checks and how many answers fall on its hours."""
    out = {k: v for k, v in meta.items() if k != "pages"}
    if meta.get("pages", {}).get(page):
        out["leads"] = meta["pages"][page]
    out["page"] = page
    out["page_truth"] = ((meta.get("truth") or {}).get("pages") or {}).get(page)
    return out


def _iso(ts) -> str | None:
    return timeutil.iso_local(ts) if ts else None


def spot_summary(ph: str, its: list[dict]) -> dict:
    """What a spot's row shows: fire windows as they are; sunrise/night hours with their best stretch."""
    if ph in FIRE:
        return {"windows": its, "best": max(its, key=lambda x: x["score"]) if its else None}
    by_day: dict = {}
    for x in its:  # 琉璃光 nights run past midnight: an hour before noon belongs to the previous evening
        key = timeutil.iso_local(x["ts"] - 12 * 3600)[:10] if ph == "GLAZE" else x["start"][:10]
        by_day.setdefault(key, []).append(x)
    days = []
    for day in sorted(by_day):
        lst = sorted(by_day[day], key=lambda x: x["ts"])
        days.append({"date": day, "hours": lst, "best": best_period(lst, floor=0.0)})
    best = max((x for x in its), key=lambda x: x["score"]) if its else None
    return {"days": days, "best": best}


def build_pages(conn, settings, now: int, notes: list[str] | None) -> dict[str, dict]:
    """data/overview.json and one file per phenomenon (data/FIRE_SR.json ...), grouped by the regions and ranks of
    config/spots.csv."""
    latest = conn.execute("SELECT MAX(issue_time) FROM prediction WHERE origin='live'").fetchone()[0]
    phys = registry.champion(conn, registry.PHYSICS)
    base = {"generated_at": timeutil.iso_local(now), "issue_time": timeutil.iso_local(latest), "version": __version__,
            "stages": stages(conn), "physics_version": phys["model_version"] if phys else None,
            "last_run": _last_run(conn), "pages": PAGES, "labels": LABELS}
    items, sources = _latest_items(conn, settings, latest) if latest is not None else ({}, {})
    by_site: dict = {}
    for it in items.values():
        by_site.setdefault((it["site_id"], it["phenomenon"]), []).append(it)
    history = site_history(conn, settings, now)
    accuracy = accuracy_summary(conn)
    terrain = db.loads(db.get_meta(conn, "terrain_status", "") or "null") or {}
    streams: dict = {}
    for c in cammod.load_all(settings):
        if not cammod.active(c) and c.get("stream"):
            streams.setdefault(c.get("site_id"), []).append(c)
    nc_items, nc_meta = nowcast_items(conn)
    nc_span = tuple(nc_meta.get("sea_span_h") or settings.scoring["sea"]["sunrise_window_h"])
    out: dict = {}
    overview = {**base, "notes": list(notes or []), "sources": sources, "phenomena": {}}
    for ph in ("FIRE_SR", "FIRE_SS", "SEA", "GLAZE"):
        regions = {r: [] for r in settings_mod.REGIONS}
        missing = []
        for site in settings.sites:
            for e in site.entries:
                if e.phenomenon != ph:
                    continue
                its = sorted(by_site.get((site.id, ph), []), key=lambda x: x["ts"])
                row = {"rank": e.rank, "name": e.name, "site_id": site.id, "lat": site.lat, "lon": site.lon,
                       "elev_m": site.elev_m, "type": site.type, "light_index": site.light_index,
                       "active": site.active, **spot_summary(ph, its),
                       "history": (history.get(site.id) or {}).get(ph, []), "links": site_links(site, streams)}
                if ph in FIRE and its:
                    row["horizon_deg_at_sun"] = its[0].get("horizon_deg_at_sun")
                if ph in ("SEA", "GLAZE"):   # 日出雲海: the hours around sunrise; 琉璃光: sunset to sunrise
                    row["nowcast"] = nowcast_for_page(site, nc_items.get(site.id, []), nc_meta, ph, nc_span)
                if not site.active:
                    missing.append(e.name)
                regions[e.region].append(row)
        for r in regions.values():
            r.sort(key=lambda x: x["rank"])
        fam = registry.family_of(settings).get(ph)
        out[ph] = {**base, "phenomenon": ph, "label": LABELS[ph], "sources": sources,
                   "regions": [{"region": r, "spots": regions[r]} for r in settings_mod.REGIONS],
                   "accuracy": accuracy, "accuracy_family": fam, "no_terrain": missing,
                   "terrain_computed": terrain.get("computed_at_local")}
        if ph in ("SEA", "GLAZE"):
            out[ph]["nowcast"] = nowcast_page_meta(nc_meta, ph)
        ranked = []
        seen = set()
        for r in out[ph]["regions"]:
            for sp in r["spots"]:
                b = sp.get("best")
                if b is None or sp["site_id"] in seen:
                    continue
                seen.add(sp["site_id"])
                ranked.append({"name": sp["name"], "region": r["region"], "site_id": sp["site_id"],
                               "score": b["score"], "p": b.get("p"), "start": b["start"],
                               "peak": b.get("peak"), "hour": b.get("hour")})
        ranked.sort(key=lambda x: -x["score"])
        overview["phenomena"][ph] = {"label": LABELS[ph], "page": PAGES[ph], "top": ranked[:8],
                                     "spots": sum(len(r["spots"]) for r in out[ph]["regions"]),
                                     "forecast": len(ranked)}
    out["overview"] = overview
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
    network = (db.loads(db.get_meta(conn, airports.META_KEY)) or {}).get("stations") or []
    use, why = airports.assign(settings.active_sites, network, float(ocfg.get("airport_max_km", 60)),
                               float(ocfg.get("airport_max_dz_m", 1500)))
    sites = {x.id: x for x in settings.sites}
    metar = {sid: airports.distances(sites[sid], network, ids) for sid, ids in use.items()}
    no_metar = why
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
            "labels_30d": auto, "list_refresh": db.loads(db.get_meta(conn, "cameras_refresh"))}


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
    return {"members": members, "aux": aux, "cwa_wrf": wrf, "cwa_wrf_error": db.loads(db.get_meta(conn, "cwa_wrf_error")),
            "cwa_obs": obs,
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
    runs = [{"kind": r["kind"], "status": r["status"],
             "started_at": timeutil.iso_local(r["started_at"]), "steps": db.loads(r["steps"])}
            for r in conn.execute("SELECT * FROM run_log ORDER BY started_at DESC LIMIT 6")]
    replay = db.loads(db.get_meta(conn, "replay_status")) or {}
    if replay.get("at"):
        replay["at_local"] = timeutil.iso_local(replay["at"])
    terrain = db.loads(db.get_meta(conn, "terrain_status")) or {}
    lags = db.loads(db.get_meta(conn, "model_lags")) or {}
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
        "replay": replay,
        "terrain": terrain,
        "model_lags": lags,
        "sites_total": len(settings.sites), "sites_active": len(settings.active_sites),
        "drift": db.loads(db.get_meta(conn, "drift")),
        "baselines": db.loads(db.get_meta(conn, "baselines")),
        "positive_only": db.loads(db.get_meta(conn, "positive_only")),
        "predictions_by_origin": origins,
        "data_sources": {"checked_at": pf.get("checked_at"),
                         "forecast": {k: (pf.get("forecast") or {})[k] for k in settings.model_ids
                                      if k in (pf.get("forecast") or {})},
                         "air_quality": pf.get("air_quality"),
                         "meteoblue": pf.get("meteoblue"), "single_runs": pf.get("single_runs")},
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
    """Every spot of config/spots.csv with the attributes computed from data (terrain.py)."""
    return [{"site_id": s.id, "name": s.name, "lat": s.lat, "lon": s.lon, "elev_m": s.elev_m, "type": s.type,
             "coast_km": s.coast_km, "light_index": s.light_index, "phenomena": list(s.phenomena),
             "horizon_max": None if not s.horizon else max(s.horizon), "horizon": list(s.horizon or []),
             "entries": [{"phenomenon": e.phenomenon, "region": e.region, "rank": e.rank, "name": e.name}
                         for e in s.entries], "enabled": s.active} for s in settings.sites]


def _write(path: Path, obj) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(redact.data(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")))
    os.replace(tmp, path)


DATA_FILES = ("overview.json", "FIRE_SR.json", "FIRE_SS.json", "SEA.json", "GLAZE.json", "metrics.json",
              "sites.json", "review.json", "candidates.json", "reports.json")


def export(conn, settings, now: int, notes: list[str] | None = None) -> Path:
    out = settings.dir("export")
    for name, body in build_pages(conn, settings, now, notes).items():
        _write(out / f"{name}.json", body)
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


# The four phenomenon pages are index.html with their own title, description, page key and subtitle.
SUBPAGES = {
    "fire-sunrise.html": ("FIRE_SR", "日出火燒雲｜天色預報", "北部、中部、南部、東部日出火燒雲攝影點的條件指數與最亮時刻。", "日出火燒雲　接下來 24 小時"),
    "fire-sunset.html": ("FIRE_SS", "日落火燒雲｜天色預報", "北部、中部、南部、東部日落火燒雲攝影點的條件指數與最亮時刻。", "日落火燒雲　接下來 24 小時"),
    "sea.html": ("SEA", "日出雲海｜天色預報", "北部、中部、南部、東部雲海攝影點日出前後的雲海條件指數。", "日出雲海　日出前後逐時"),
    "glaze.html": ("GLAZE", "琉璃光｜天色預報", "北部、中部、南部、東部琉璃光攝影點夜間的雲海與城市燈光條件指數。", "琉璃光　今晚逐時"),
}
PAGES = {v[0]: name for name, v in SUBPAGES.items()}   # phenomenon -> page file


def subpage(index_html: str, page: str, title: str, description: str, lede: str) -> str:
    out = re.sub(r"<title>.*?</title>", f"<title>{title}</title>", index_html, count=1)
    out = re.sub(r'<meta name="description" content=".*?">', f'<meta name="description" content="{description}">', out, count=1)
    out = out.replace('<body data-page="overview">', f'<body data-page="{page}">', 1)
    return re.sub(r'<p class="lede">.*?</p>', f'<p class="lede">{lede}</p>', out, count=1)


def build_site(settings) -> Path:
    out = settings.home / "site_build"
    _rmtree(out)
    shutil.copytree(settings.root / "site", out)
    index = (out / "index.html").read_text(encoding="utf-8")
    for name, args in SUBPAGES.items():
        (out / name).write_text(subpage(index, *args), encoding="utf-8")
    data = out / "data"
    data.mkdir(exist_ok=True)
    for name in DATA_FILES:
        src = settings.home / "export" / name
        if src.exists():
            shutil.copy2(src, data / name)
    if (settings.home / "export" / "thumbs").exists():
        shutil.copytree(settings.home / "export" / "thumbs", data / "thumbs", dirs_exist_ok=True)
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


def main() -> int:
    """Build the static site from the last export (python -m skyglow.publish)."""
    s = settings_mod.load()
    conn = db.connect(s.db_path)
    now = timeutil.now_ts()
    try:
        if not (s.home / "export" / "overview.json").exists():
            export(conn, s, now)
    finally:
        conn.close()
    print(f"site built at {build_site(s)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
