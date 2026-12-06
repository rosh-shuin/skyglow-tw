from __future__ import annotations

import time
from dataclasses import dataclass, field

from . import cameras as cammod
from . import db, preflight, publish, redact, terrain, timeutil, windows as winmod
from .features import background as aux
from .geo import lightpath
from .ingest import frames
from .ingest import meteoblue as mb
from .ingest import openmeteo as om
from .label import judges, reports
from .models import physics, registry
from .models.calibrate import Calibrator
from .mathutil import snap
from .settings import Settings
from .verify import backtest


@dataclass
class Context:
    settings: Settings
    conn: object
    now: int
    transport: object
    notes: list[str] = field(default_factory=list)
    steps: dict = field(default_factory=dict)
    background: dict = field(default_factory=dict)  # seconds and outcome per background source; never fails a run
    new_labels: int = 0
    fetch_errors: dict = field(default_factory=dict)
    facts: dict = field(default_factory=dict)        # counts for the run report (skyglow.runreport)

    def note(self, msg: str) -> None:
        self.notes.append(redact.text(msg))


class Step:
    def __init__(self, ctx: Context, name: str, fatal: bool = True):
        self.ctx = ctx
        self.name = name
        self.fatal = fatal

    def __enter__(self):
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, et, ev, tb):
        took = round(time.perf_counter() - self.t0, 3)
        if et is None:
            self.ctx.steps[self.name] = {"ok": True, "s": took}
            return False
        self.ctx.steps[self.name] = {"ok": False, "s": took, "error": redact.text(f"{et.__name__}: {ev}")}
        self.ctx.conn.rollback()
        if not self.fatal:
            self.ctx.note(f"步驟 {self.name} 失敗：{et.__name__}: {ev}")
        return not self.fatal


def cells(settings: Settings) -> dict[tuple[float, float], dict]:
    """Fetch points. Spots are snapped to a `site_snap_deg` grid (finer than any model's grid), so nearby spots share
    one request point. A cell needs the full vertical profile when one of its spots forecasts 雲海 or 琉璃光 or stands
    at least `elevated_min_m` high (low cloud may then lie below it); otherwise surface fields and upper humidity do."""
    step = float(settings.models.get("site_snap_deg", 0.05))
    elevated = float(settings.scoring["fire"]["elevated_min_m"])
    out: dict = {}
    for site in settings.active_sites:
        k = (snap(site.lat, step), snap(site.lon, step))
        c = out.setdefault(k, {"sites": [], "profile": False})
        c["sites"].append(site)
        if {"SEA", "GLAZE"} & set(site.phenomena) or (site.elev_m or 0.0) >= elevated:
            c["profile"] = True
    for c in out.values():
        c["elev"] = round(sum(x.elev_m for x in c["sites"]) / len(c["sites"]), 1)
    return out


def cell_key(settings: Settings, site) -> tuple[float, float]:
    step = float(settings.models.get("site_snap_deg", 0.05))
    return (snap(site.lat, step), snap(site.lon, step))


def site_variables(settings: Settings, model: str | None = None, profile: bool = True) -> list[str]:
    """Variables of one request. Pressure levels a model does not provide are left out (they only add weight):
    `missing_levels` in models.yaml."""
    m = settings.models
    skip = set((m.get("missing_levels") or {}).get(model or "", []))
    out = list(m["site_hourly"])
    if profile:
        for p in m["lower_levels"]:
            if p not in skip:
                out += [f"{name}_{p}hPa" for name in m["lower_vars"]]
    for p in m["upper_levels"]:
        if p not in skip:
            out += [f"{name}_{p}hPa" for name in m["upper_vars"]]
    return out


def lightpaths(settings: Settings, wins) -> dict[str, list[dict]]:
    m = settings.models
    snaps = (float(m["lightpath_snap_deg"]), float(m.get("lightpath_far_snap_deg", m["lightpath_snap_deg"])),
             float(m.get("lightpath_near_km", 1e9)))
    step = float(m.get("lightpath_az_step_deg", 0) or 0)

    def az(w):
        return round(w.sun_az / step) * step if step else w.sun_az
    return {w.window_id: lightpath.points(w.site.lat, w.site.lon, az(w), m["lightpath_km"], *snaps)
            for w in wins if w.is_fire}


def save_lightpaths(conn, lp: dict[str, list[dict]]) -> None:
    for wid, pts in lp.items():
        for p in pts:
            conn.execute(
                "INSERT OR REPLACE INTO lightpath_point(window_id, dist_km, lat, lon, grid_lat, grid_lon) VALUES (?,?,?,?,?,?)",
                (wid, p["dist_km"], p["lat"], p["lon"], p["grid_lat"], p["grid_lon"]))


def path_points(lp: dict[str, list[dict]]) -> list[om.Point]:
    seen: dict[tuple, om.Point] = {}
    for pts in lp.values():
        for p in pts:
            seen[(p["grid_lat"], p["grid_lon"])] = om.Point(p["grid_lat"], p["grid_lon"])
    return sorted(seen.values(), key=lambda p: p.key)


def latest_ok(conn, kind: str, home=None, points_hash: str | None = None):
    """Newest successful fetch whose payload file is still on disk (a fresh runner may lack old files)."""
    q = "SELECT * FROM nwp_run WHERE kind=? AND status='ok' AND path IS NOT NULL"
    args: list = [kind]
    if points_hash is not None:
        q += " AND points_hash=?"
        args.append(points_hash)
    for row in conn.execute(q + " ORDER BY fetched_at DESC, fetch_id DESC LIMIT 5", args).fetchall():
        if home is None or om.payload_path(row["path"], home).exists():
            return row
    return None


def ensure_kind(ctx: Context, budget: om.Budget, kind: str, url: str, points: list[om.Point], variables: list[str],
                models: list[str], refresh_h: float, extra: dict | None = None, force: bool = False,
                init_time: int | None = None, date_range: tuple[str, str] | None = None):
    m = ctx.settings.models
    days = int(m["forecast_days"])
    last = latest_ok(ctx.conn, kind, ctx.settings.home)
    if not points:
        return last
    phash = om.points_hash(points, variables, models)
    age_s = None if last is None else ctx.now - last["fetched_at"]
    newer_run = init_time is not None and last is not None and (last["init_time"] or 0) < init_time
    limit_h = refresh_h if init_time is None else float(m.get("max_data_age_hours", 12))
    due = (force or last is None or last["points_hash"] != phash or newer_run or age_s >= limit_h * 3600 - 600)
    if not due:
        return last
    try:
        payloads, weight = om.fetch(ctx.transport, budget, url, points, variables, models, days,
                                    int(m["locations_per_request"]), extra, date_range)
    except om.BudgetExceeded as exc:
        ctx.fetch_errors[kind] = redact.text(str(exc))
        ctx.note(f"{kind}：{exc}；改用上一輪存下的資料")
        return last
    except om.FetchError as exc:
        ctx.fetch_errors[kind] = redact.text(str(exc))
        om.record(ctx.conn, ctx.settings.home, kind, url, models, variables, days, points, None, ctx.now, exc.weight,
                  "error", phash, init_time, str(exc)[:500])
        budget.commit(exc.weight)
        ctx.note(f"{kind}：下載失敗（{exc}），改用上一輪存下的資料")
        return last
    try:
        om.parse(payloads, points, variables, models)
    except (ValueError, KeyError, TypeError) as exc:
        ctx.fetch_errors[kind] = redact.text(f"parse: {exc}")
        om.record(ctx.conn, ctx.settings.home, kind, url, models, variables, days, points, None, ctx.now, weight,
                  "error", phash, init_time, f"parse: {exc}"[:500])
        budget.commit(weight)
        ctx.note(f"{kind}：回應格式不符（{exc}），改用上一輪存下的資料")
        return last
    fetch_id = om.record(ctx.conn, ctx.settings.home, kind, url, models, variables, days, points, payloads, ctx.now,
                         weight, "ok", phash, init_time)
    budget.commit(weight)
    ctx.fetch_errors.pop(kind, None)
    return ctx.conn.execute("SELECT * FROM nwp_run WHERE fetch_id=?", (fetch_id,)).fetchone()


def ensure_preflight(ctx: Context, force: bool = False) -> dict | None:
    if force or preflight.is_stale(ctx.conn, ctx.settings, ctx.now):
        rep = preflight.run(ctx.settings, ctx.conn, ctx.transport, ctx.now, with_meteoblue=False,
                            with_single_runs=False)
        bad = [m for m, v in rep["forecast"].items() if not v.get("usable")]
        if bad:
            ctx.note(f"事前檢查：這些模式目前不能用 {bad}")
        return rep
    return preflight.latest(ctx.conn)


def fetch_open_meteo(ctx: Context, budget: om.Budget, lp: dict, models: list[str], inits: dict,
                     force: bool = False) -> dict:
    """Each model on its own, and only when Open-Meteo reports a newer run of it (or the copy is older than
    max_data_age_hours): fetching every model whenever any one updates would spend about three times the calls."""
    s = ctx.settings
    m = s.models
    cs = cells(s)
    prof = [om.Point(k[0], k[1], c["elev"]) for k, c in sorted(cs.items()) if c["profile"]]
    lite = [om.Point(k[0], k[1], c["elev"]) for k, c in sorted(cs.items()) if not c["profile"]]
    ppts = path_points(lp)
    rows: dict = {"site_p": {}, "site_f": {}}
    for model in models:
        init = inits.get(model)
        jobs = (("site_p", prof, site_variables(s, model, True)), ("site_f", lite, site_variables(s, model, False)))
        for kind, pts, variables in jobs:
            rows[kind][model] = ensure_kind(ctx, budget, f"{kind}:{model}", m["forecast_api"], pts, variables, [model],
                                            m["nwp_refresh_hours"], extra={"wind_speed_unit": "ms"}, force=force,
                                            init_time=init)
    # light paths have few variables, so all models in one request cost 1.2 calls a point against 3 for three requests
    rows["path"] = ensure_kind(ctx, budget, "path", m["forecast_api"], ppts, list(m["path_hourly"]), list(models),
                               float(m.get("path_refresh_hours", 6)), force=force,
                               extra={"cell_selection": "nearest", "wind_speed_unit": "ms"})
    rows["aq"] = ensure_kind(ctx, budget, "aq", m["air_quality_api"], [om.Point(k[0], k[1]) for k in sorted(cs)],
                             list(m["air_quality_hourly"]), [], m["aq_refresh_hours"],
                             extra={"cell_selection": "nearest"})
    return rows


def ingest(ctx: Context, lp: dict[str, list[dict]]) -> tuple[dict, dict]:
    s = ctx.settings
    m = s.models
    budget = om.Budget(ctx.conn, m.get("budget") or {})
    models = preflight.models_in_use(ctx.conn, s)
    meta = om.model_metadata(ctx.transport, m.get("meta_url_template"), m.get("meta_ids") or {})
    inits = {k: v["init"] for k, v in meta.items()}
    lags = {k: round((v["available"] - v["init"]) / 3600.0, 2) for k, v in meta.items() if v.get("available")}
    if lags:
        db.set_meta(ctx.conn, "model_lags", db.dumps({"at": ctx.now, "lag_h": lags}))
    rows = fetch_open_meteo(ctx, budget, lp, models, inits)
    if any("HTTP 400" in v for k, v in ctx.fetch_errors.items() if k.startswith(("site", "path"))):
        ensure_preflight(ctx, force=True)
        retry = preflight.models_in_use(ctx.conn, s)
        if retry != models:
            ctx.note(f"改用這些模式重試 {retry}")
            models = retry
            rows = fetch_open_meteo(ctx, budget, lp, models, inits, force=True)
    cell_data: dict = {}
    data: dict = {"models": [], "site": {}, "path": {}, "aq": {}}
    ages: dict = {}
    site_ages = []
    for kind in ("site_p", "site_f"):
        for model, row in rows[kind].items():
            if row is None:
                continue
            parsed, _ = om.load(row["path"], s.home)
            for pk, per in parsed.items():
                if model in per:
                    cell_data.setdefault(pk, {})[model] = per[model]
            site_ages.append(round((ctx.now - row["fetched_at"]) / 3600.0, 2))
            if model not in data["models"]:
                data["models"].append(model)
    if site_ages:
        ages["site"] = max(site_ages)
    if rows.get("path") is not None:
        parsed, _ = om.load(rows["path"]["path"], s.home)
        data["path"] = {pk: dict(per) for pk, per in parsed.items()}
        ages["path"] = round((ctx.now - rows["path"]["fetched_at"]) / 3600.0, 2)
    aq_cells: dict = {}
    if rows.get("aq") is not None:
        aq_cells, _ = om.load(rows["aq"]["path"], s.home)
        ages["aq"] = round((ctx.now - rows["aq"]["fetched_at"]) / 3600.0, 2)
    for site in s.active_sites:
        k = cell_key(s, site)
        if k in cell_data:
            data["site"][site.key] = cell_data[k]
        if k in aq_cells:
            data["aq"][site.key] = aq_cells[k]
    if not data["site"]:
        data.pop("site")
    for model in missing_models(data.get("site") or {}, data["models"]):
        ctx.note(f"地點資料：模式 {model} 沒有回傳 cloud_cover_low，請檢查回應欄位名稱")
    t0 = time.perf_counter()
    data["meteoblue"], data["meteoblue_age"] = ingest_meteoblue(ctx)
    ctx.background["meteoblue"] = {"ok": True, "s": round(time.perf_counter() - t0, 3)}
    t0 = time.perf_counter()
    try:
        wrf = ensure_wrf(ctx, lp)
        ctx.background["cwa_wrf"] = {"ok": True, "s": round(time.perf_counter() - t0, 3)}
    except Exception as exc:  # background data must never stop the forecast
        wrf = None
        ctx.background["cwa_wrf"] = {"ok": False, "s": round(time.perf_counter() - t0, 3),
                                "error": redact.text(f"{type(exc).__name__}: {exc}")[:200]}
        ctx.note(f"氣象署 WRF：{type(exc).__name__}: {str(exc)[:200]}")
    if wrf:
        model_id, (wsites, wpaths), age = wrf
        for key, series in wsites.items():
            data.setdefault("site", {}).setdefault(key, {})[model_id] = series
        for key, series in wpaths.items():
            data.setdefault("path", {}).setdefault(key, {})[model_id] = series
        data["models"] = list(data["models"]) + [model_id]
        ages[model_id] = age
    t0 = time.perf_counter()
    try:
        data["cwa"] = ensure_cwa(ctx)
        ctx.background["cwa_api"] = {"ok": True, "s": round(time.perf_counter() - t0, 3)}
    except Exception as exc:
        data["cwa"] = {}
        ctx.background["cwa_api"] = {"ok": False, "s": round(time.perf_counter() - t0, 3),
                                "error": redact.text(f"{type(exc).__name__}: {exc}")[:200]}
        ctx.note(f"氣象署 API：{type(exc).__name__}: {str(exc)[:200]}")
    ctx.conn.commit()
    return data, ages


def ensure_wrf(ctx: Context, lp: dict):
    """CWA WRF 3 km from the public S3 bucket: fetched once per model run, stored as point series."""
    s = ctx.settings
    cfg = (s.models.get("providers") or {}).get("cwa_wrf") or {}
    if not cfg.get("enabled"):
        return None
    import tempfile
    from pathlib import Path

    from .ingest import cwa

    model_id, base, dataset = cfg.get("model", "cwa_wrf3"), cfg["base_url"], cfg.get("dataset", "M-A0064")
    last = latest_ok(ctx.conn, "cwa_wrf", s.home)
    info = cwa.run_info(ctx.transport.get_json, base, dataset)
    if last is None or (last["init_time"] or 0) < info["init_ts"]:
        hours = cwa.hours_needed(info["init_ts"], ctx.now, float(s.models["horizon_hours"]),
                                 int(cfg.get("step_hours", 6)), int(cfg.get("max_lead_hours", 84)))
        if not hours:
            raise RuntimeError(f"run {timeutil.iso_local(info['init_ts'])} does not cover the next day")
        levels = set(s.models["lower_levels"]) | set(s.models["upper_levels"])
        failed = db.loads(db.get_meta(ctx.conn, "cwa_wrf_error", "") or "null") or {}
        if failed.get("init") == info["init_ts"] and ctx.now - int(failed.get("at") or 0) < 6 * 3600:
            raise RuntimeError(f"run {timeutil.iso_local(info['init_ts'])} already failed "
                               f"({str(failed.get('error', ''))[:120]}); not retried until the next run")
        t0 = time.monotonic()
        deadline = t0 + float(cfg.get("max_seconds", 900))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                files = [cwa.download(cwa.wrf_url(base, dataset, fh, "grb2"), Path(tmp) / f"{fh:03d}.grb2",
                                      timeout=float(cfg.get("timeout_s", 600)), deadline=deadline) for fh in hours]
                size = sum(f.stat().st_size for f in files)
                t1 = time.monotonic()
                body = cwa.extract(files, [x.key for x in s.active_sites], cfg["bbox"],
                                   float(cfg.get("grid_deg", 0.05)), levels)
                t2 = time.monotonic()
        except Exception as exc:
            db.set_meta(ctx.conn, "cwa_wrf_error", db.dumps({
                "at": ctx.now, "init": info["init_ts"], "seconds": round(time.monotonic() - t0, 1),
                "error": redact.text(f"{type(exc).__name__}: {exc}")[:300]}))
            raise
        body.update(init=info["init_ts"], dataset=dataset, hours=hours)
        timing = {"files": len(files), "bytes": size, "download_s": round(t1 - t0, 1), "extract_s": round(t2 - t1, 1),
                  **body.pop("stats", {})}
        om.record(ctx.conn, s.home, "cwa_wrf", cwa.wrf_url(base, dataset, 0, "grb2"), [model_id], [dataset], 4,
                  [om.Point(*x.key) for x in s.active_sites], [body], ctx.now, 0.0, "ok", dataset, info["init_ts"])
        db.set_meta(ctx.conn, "cwa_wrf_status", db.dumps({
            "init": info["init_ts"], "fetched_at": ctx.now, "hours": hours, "cloud_source": body["cloud_source"],
            "site_vars": sorted({v for d in body["sites"].values() for v in d}), "resolution": info.get("resolution"),
            **timing}))
        last = latest_ok(ctx.conn, "cwa_wrf", s.home)
    if last is None:
        return None
    body = om.load_body(last["path"], s.home)
    keys = sorted({(p["grid_lat"], p["grid_lon"]) for pts in lp.values() for p in pts})
    series = cwa.load_wrf(body, [x.key for x in s.active_sites], keys, float(cfg.get("step_hours", 6)))
    return model_id, series, round((ctx.now - last["fetched_at"]) / 3600.0, 2)


def ensure_cwa(ctx: Context) -> dict:
    """Station observations every run (CWA open data API, needs a key): stored so past cloud-sea and glaze hours can
    be labelled, and passed to the background features."""
    import os

    from .ingest import cwa

    s = ctx.settings
    cfg = (s.models.get("providers") or {}).get("cwa") or {}
    key = os.environ.get(cfg.get("api_key_env", "CWA_API_KEY"), "").strip()
    if not cfg or not key:
        return {}
    out: dict = {"obs": {}}
    stations: dict[str, dict] = {}
    for ds in cfg.get("obs_datasets") or []:
        try:
            for st in cwa.parse_stations(ctx.transport.get_json(cwa.api_url(ds), {"Authorization": key, "format": "JSON"}), ds):
                stations.setdefault(st["station_id"], st)
        except Exception as exc:
            ctx.note(f"氣象署 {ds}：{type(exc).__name__}: {str(exc)[:160]}")
    picked: dict = {}
    for site in s.active_sites:
        sel = cwa.nearby_stations(list(stations.values()), site, float(cfg.get("station_radius_km", 20)))
        out["obs"][site.id] = {role: {**st["data"], "ts": st["ts"], "station_id": st["station_id"]} for role, st in sel.items()}
        # a staffed pair too, for labelling past cloud-sea hours from CWA's 30-day hourly history (C-B0024-001)
        sel = {**sel, **cwa.staffed_pair(list(stations.values()), site, float(cfg.get("staffed_radius_km", 15)))}
        picked[site.id] = {role: {"id": st["station_id"], "name": st["name"], "elev_m": st["elev_m"],
                                  "distance_km": st["distance_km"], "ts": st["ts"], **st["data"]} for role, st in sel.items()}
        for st in sel.values():
            ctx.conn.execute("""INSERT OR REPLACE INTO station(station_id, name, lat, lon, elev_m, county, town, source,
                updated_at) VALUES (?,?,?,?,?,?,?,?,?)""", (st["station_id"], st["name"], st["lat"], st["lon"], st["elev_m"],
                                                            st["county"], st["town"], st["source"], ctx.now))
            if st["ts"]:
                ctx.conn.execute("INSERT OR REPLACE INTO obs(station_id, ts, source, data) VALUES (?,?,?,?)",
                                 (st["station_id"], st["ts"], st["source"], db.dumps(st["data"])))
    if stations:
        db.set_meta(ctx.conn, "cwa_obs_status", db.dumps({"fetched_at": ctx.now, "stations": len(stations), "sites": picked}))
    return out


def _last_meteoblue(conn, site_id: str, home=None):
    return latest_ok(conn, "meteoblue", home, site_id)


def ingest_meteoblue(ctx: Context) -> tuple[dict, dict]:
    s = ctx.settings
    cfg = (s.models.get("providers") or {}).get("meteoblue") or {}
    key = mb.api_key(cfg) if cfg else None
    if not key:
        return {}, {}
    wanted = set(cfg.get("phenomena") or [])
    only = set(cfg.get("sites") or [])
    targets = [x for x in s.active_sites if wanted & set(x.phenomena) and (not only or x.id in only)]
    lasts = {x.id: _last_meteoblue(ctx.conn, x.id, s.home) for x in targets}
    targets.sort(key=lambda x: lasts[x.id]["fetched_at"] if lasts[x.id] is not None else 0)
    used = ctx.conn.execute("SELECT COUNT(*) FROM nwp_run WHERE kind='meteoblue' AND fetched_at>=?",
                            (ctx.now - 86400,)).fetchone()[0]
    out, ages = {}, {}
    for site in targets:
        last = lasts[site.id]
        due = last is None or ctx.now - last["fetched_at"] >= float(cfg.get("refresh_hours", 24)) * 3600 - 600
        if due and used < int(cfg.get("max_calls_per_day", 5)):
            used += 1
            try:
                payload = ctx.transport.get_json(mb.url(cfg), mb.params(site, key))
                mb.parse(payload)
                fid = om.record(ctx.conn, s.home, "meteoblue", mb.url(cfg), ["meteoblue"], list(cfg["packages"]), 7,
                                [mb.point(site)], [payload], ctx.now, 0.0, "ok", site.id)
                last = ctx.conn.execute("SELECT * FROM nwp_run WHERE fetch_id=?", (fid,)).fetchone()
            except Exception as exc:
                om.record(ctx.conn, s.home, "meteoblue", mb.url(cfg), ["meteoblue"], list(cfg["packages"]), 7,
                          [mb.point(site)], None, ctx.now, 0.0, "error", site.id, None, str(exc)[:300])
                ctx.note(f"meteoblue {site.id}：{exc}")
        if last is not None:
            try:
                out[site.key], _ = mb.parse(om.load_body(last["path"], s.home)["payloads"][0])
                ages[site.key] = round((ctx.now - last["fetched_at"]) / 3600.0, 2)
            except Exception as exc:
                ctx.note(f"meteoblue {site.id}：存下的回應無法讀取（{exc}）")
    return out, ages


def missing_models(site_data: dict, models: list[str]) -> list[str]:
    out = []
    for model in models:
        series = [per.get(model) for per in site_data.values()]
        if not any(s is not None and any(v is not None for v in s.data.get("cloud_cover_low", [])) for s in series):
            out.append(model)
    return out if site_data else []


def score(ctx: Context, wins, lp: dict, data: dict, ages: dict, origin: str = "live",
          calibrated: bool = True) -> int:
    s = ctx.settings
    params = registry.physics_params(ctx.conn)
    phys_version = registry.champion(ctx.conn, registry.PHYSICS)["model_version"]
    fam_of = registry.family_of(s)
    cals = {f: Calibrator(registry.champion(ctx.conn, f)) for f in registry.FAMILIES}
    age = ages.get("site")
    stale = age is not None and age > float(s.models["max_data_age_hours"])
    if stale:
        ctx.note(f"地點資料是 {age:.1f} 小時前的")
    cwa_data = data.get("cwa") or {}
    obs_lead = float(((s.models.get("providers") or {}).get("cwa") or {}).get("obs_max_lead_hours", 3))
    n = 0
    for w in wins:
        r = physics.score_window(w, s, data, lp, params)
        if r is None:
            ctx.note(f"{w.window_id}：沒有可用的模式資料")
            continue
        aux_vals = None
        if cwa_data:
            aux_vals = aux.compute(w, ctx.now, None, (cwa_data.get("obs") or {}).get(w.site.id), obs_lead)
            ctx.conn.execute("INSERT OR REPLACE INTO aux_feature(issue_time, window_id, data) VALUES (?,?,?)",
                             (ctx.now, w.window_id, db.dumps(aux_vals)))
        for model, pm in r["per_model"].items():
            ctx.conn.execute(
                """INSERT OR REPLACE INTO feature_snapshot(issue_time, window_id, model, score, components, features, data_age_h)
                VALUES (?,?,?,?,?,?,?)""",
                (ctx.now, w.window_id, model, pm["score"], db.dumps(pm["components"]), db.dumps(pm["features"]), age))
        lead = max(0.0, ((w.ref_ts if w.is_fire else w.start_ts) - ctx.now) / 3600.0)
        row = {"score": r["score"], "lead_h": lead, "spread": r["spread"], "phenomenon": w.phenomenon,
               "ref_ts": w.ref_ts, "site_type": w.site.type, "aux": aux_vals or {}}
        cal = cals[fam_of[w.phenomenon]]
        p = cal.prob(row) if calibrated else None
        ctx.conn.execute(
            """INSERT OR REPLACE INTO prediction(issue_time, window_id, site_id, phenomenon, target_key, lead_h, score, spread,
            n_models, p_index, p, p_strong, p_source, peak_ts, peak_lo_ts, peak_hi_ts, light_edge_ts, confidence, data_age_h,
            physics_version, calib_version, origin) VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,?,?,?,?,?,?,?,?,?,?)""",
            (ctx.now, w.window_id, w.site.id, w.phenomenon, w.target_key, lead, r["score"], r["spread"], r["n_models"],
             r["score"] / 100.0, p, "calibrated" if p is not None else "index", r["peak_ts"], r["peak_lo_ts"],
             r["peak_hi_ts"], r["light_edge_ts"], "low" if stale else r["confidence"], age, phys_version, cal.version,
             origin))
        n += 1
    ctx.conn.commit()
    return n


def cwa_history(ctx: Context) -> dict | None:
    """Once a day: CWA's 30-day hourly history of the staffed stations that bracket a site (C-B0024-001), stored as
    observations so past cloud-sea and glaze hours can be labelled. Needs the CWA key; failures only leave a note."""
    import os

    from .ingest import cwa

    s = ctx.settings
    cfg = (s.models.get("providers") or {}).get("cwa") or {}
    key = os.environ.get(cfg.get("api_key_env", "CWA_API_KEY"), "").strip()
    if not cfg or not key or not cfg.get("history_dataset", cwa.HISTORY_DATASET):
        return None
    last = db.loads(db.get_meta(ctx.conn, "cwa_hist_status", "") or "null") or {}
    if ctx.now - int(last.get("tried_at") or 0) < 20 * 3600:
        return None
    picks = (db.loads(db.get_meta(ctx.conn, "cwa_obs_status", "") or "null") or {}).get("sites") or {}
    want = {roles[r]["id"] for roles in picks.values() for r in ("up_m", "down_m") if roles.get(r)}
    status: dict = {"tried_at": ctx.now, "stations": sorted(want)}
    if not want:
        status["note"] = "no site has a staffed station pair"
        db.set_meta(ctx.conn, "cwa_hist_status", db.dumps({**last, **status}))
        return status
    try:
        payloads, url, errs = cwa.fetch_obs_history(ctx.transport.get_json, key, want, ctx.now,
                                                    dataset=cfg.get("history_dataset", cwa.HISTORY_DATASET))
        rows = cwa.parse_obs_history(payloads, want)
        if errs:
            status["station_errors"] = errs
        for r in rows:
            ctx.conn.execute("INSERT OR REPLACE INTO obs(station_id, ts, source, data) VALUES (?,?,?,?)",
                             (r["station_id"], r["ts"], cwa.HISTORY_DATASET, db.dumps(r["data"])))
        status.update(ok=True, url=url.split("?")[0], rows=len(rows), fetched_at=ctx.now,
                      first=min((r["ts"] for r in rows), default=None), last=max((r["ts"] for r in rows), default=None),
                      by_station={sid: sum(1 for r in rows if r["station_id"] == sid) for sid in sorted(want)})
        if not rows:
            status["note"] = "the file had no hourly rows for these stations"
    except Exception as exc:
        status.update(ok=False, error=redact.text(f"{type(exc).__name__}: {exc}")[:300])
        ctx.note(f"氣象署歷史資料：{status['error'][:160]}")
    keep = {k: last[k] for k in ("fetched_at", "rows", "first", "last") if k in last and not status.get("ok")}
    db.set_meta(ctx.conn, "cwa_hist_status", db.dumps({**keep, **status}))
    ctx.conn.commit()
    return status


def obs_labels(ctx: Context, lookback_days: float | None = None) -> dict:
    """Labels from real observations: METAR for sunrise/sunset windows (the last `lookback_days`, default
    observations.lookback_days), station pairs for cloud sea and glaze."""
    from .label import conditions

    hist = cwa_history(ctx)
    days = 31.0 if hist and hist.get("ok") else 3.0
    st = conditions.update(ctx.conn, ctx.settings, ctx.transport, ctx.now, lookback_days=lookback_days, station_days=days)
    for k in ("metar", "station"):
        if (st.get(k) or {}).get("error"):
            ctx.note(f"觀測標註（{k}）：{st[k]['error'][:160]}")
    ctx.new_labels += int((st.get("metar") or {}).get("labeled") or 0) + int((st.get("station") or {}).get("labeled") or 0)
    return st


def label(ctx: Context) -> int:
    s = ctx.settings
    n_rep, errors = reports.import_csv(ctx.conn, s.root / "labels" / "reports.csv", {x.id for x in s.sites}, ctx.now,
                                       float(s.scoring["labels"]["report_quality"]))
    for e in errors:
        ctx.note(e)
    n_cam = judges.label_windows(ctx.conn, s, ctx.now, days=3)
    ctx.conn.commit()
    ctx.new_labels += n_rep + n_cam
    return n_rep + n_cam


def ensure_terrain(ctx: Context) -> None:
    """Elevation, terrain horizon and city light of every spot, from public data (terrain.py); computed once per
    version of config/spots.csv and kept in the state."""
    with Step(ctx, "terrain", fatal=False):
        ctx.settings, st = terrain.ensure(ctx.settings, ctx.transport, log=ctx.note)
        db.set_meta(ctx.conn, "terrain_status", db.dumps({"at": ctx.now, **st}))
        ctx.conn.commit()


def hourly(ctx: Context) -> Context:
    ensure_terrain(ctx)
    s, conn, now = ctx.settings, ctx.conn, ctx.now
    registry.ensure_defaults(conn, s, now)
    db.sync_sites(conn, s.sites, now)
    conn.commit()
    with Step(ctx, "preflight", fatal=False):
        ensure_preflight(ctx)
    with Step(ctx, "windows"):
        if not s.active_sites:
            raise RuntimeError("沒有任何地點有地形資料（terrain 步驟失敗，見系統訊息）")
        wins = winmod.build(s.active_sites, now, s.models["horizon_hours"], s.scoring)
        winmod.save(conn, wins, now)
        lp = lightpaths(s, wins)
        save_lightpaths(conn, lp)
        conn.commit()
        ctx.facts.update(spots=len(s.active_sites), windows=len(wins))
    with Step(ctx, "ingest"):
        data, ages = ingest(ctx, lp)
        if "site" not in data:
            raise RuntimeError("no site forecast data available")
    with Step(ctx, "score"):
        n = score(ctx, wins, lp, data, ages)
        ctx.facts["predictions"] = n
        if n == 0 and wins:
            raise RuntimeError("no predictions produced")
    with Step(ctx, "nowcast", fatal=False):   # short-range cloud-sea probabilities; never stops the forecast
        from .nowcast import run as nowcast

        ctx.facts["nowcast"] = nowcast.hourly(ctx, data)
    with Step(ctx, "capture_plan", fatal=False):
        entries = frames.plan_entries(wins, cammod.load_all(s), s.scoring["fire"], s)
        frames.write_plan(s.home, entries, now)
        ctx.facts["capture_entries"] = len(entries)
    with Step(ctx, "label", fatal=False):
        label(ctx)
    with Step(ctx, "obs_labels", fatal=False):
        obs_labels(ctx)
    from . import backfill

    if backfill.day_fits(ctx):   # the same replay as the nightly, a little at a time when a whole day fits
        with Step(ctx, "replay", fatal=False):
            ctx.facts["replay"] = backfill.run(ctx, max_days=2)
    with Step(ctx, "evaluate", fatal=False):
        if ctx.new_labels:
            backtest.online_update(conn, s, now, ctx.notes)
        backtest.rollup(conn, s, now)
        backtest.condition_bins(conn, s, now)
        backtest.aux_summary(conn, s, now)
        if ctx.new_labels or db.get_meta(conn, "baselines") is None:
            backtest.baselines(conn, s, now)
            physics.compare_shadows(conn, s, now)
    with Step(ctx, "export"):
        publish.export(conn, s, now, ctx.notes)
    return ctx


def nightly(ctx: Context, days_back: int | None = None, max_days: int = 0) -> Context:
    """Once a day (and on demand from the backfill workflow): replay the past days still missing (as many as the call
    budget allows), label them, learn, check, clean up."""
    from . import backfill, maintenance

    ensure_terrain(ctx)
    s, conn, now = ctx.settings, ctx.conn, ctx.now
    registry.ensure_defaults(conn, s, now)
    db.sync_sites(conn, s.sites, now)
    conn.commit()
    with Step(ctx, "cameras", fatal=False):
        if any(c.get("capture") == "thb" for c in cammod.load_all(s)):
            db.set_meta(conn, "cameras_refresh", db.dumps(cammod.refresh(s, cammod.transport_opener(ctx.transport))))
    with Step(ctx, "nowcast", fatal=False):   # before the replay: it takes at most nowcast.nwp_share of its budget
        from .nowcast import run as nowcast

        ctx.facts["nowcast"] = nowcast.nightly(ctx)
    with Step(ctx, "replay", fatal=False):
        ctx.facts["replay"] = rp = backfill.run(ctx, days_back, max_days)
    with Step(ctx, "label", fatal=False):
        label(ctx)  # import today's reports first, so the judges learn from them tonight
    with Step(ctx, "obs_labels", fatal=False):
        obs_labels(ctx, (rp.get("days_back") or 0) + 2 if rp.get("added") else None)   # reach the replayed days
    with Step(ctx, "judges", fatal=False):
        judges.fit_all(conn, s, now)
        ctx.new_labels += judges.label_windows(conn, s, now, days=float(s.scoring["labels"].get("relabel_days", 30)))
    for fam in registry.FAMILIES:
        with Step(ctx, f"rollback_{fam}", fatal=False):
            backtest.check_rollback(conn, s, fam, now, ctx.notes)
        with Step(ctx, f"retrain_{fam}", fatal=False):
            backtest.consider_challenger(conn, s, fam, now, ctx.notes)
    with Step(ctx, "physics", fatal=False):
        before = physics.model_weights(s, registry.physics_params(conn))
        physics.learn(conn, s, now, ctx.notes)
        after, shadow = physics.model_weights(s, registry.physics_params(conn)), physics.shadow_members(s)
        ctx.facts["weights"] = {m: [round(before.get(m, 1.0), 2), round(w, 2)] for m, w in sorted(after.items())
                                if m not in shadow}
    with Step(ctx, "metrics", fatal=False):
        backtest.rollup(conn, s, now)
        backtest.condition_bins(conn, s, now)
        backtest.aux_summary(conn, s, now)
    with Step(ctx, "baselines", fatal=False):
        backtest.baselines(conn, s, now)
    with Step(ctx, "positive_only", fatal=False):
        backtest.positive_only(conn, now)
    with Step(ctx, "drift", fatal=False):
        d = backtest.drift(conn, s, now)
        for ph, v in d.items():
            if v["alert"]:
                ctx.note(f"{ph}：分數分布偏移 PSI={v['psi']:.2f}")
    with Step(ctx, "prune", fatal=False):
        maintenance.prune(conn, s, now)
    with Step(ctx, "export"):
        publish.export(conn, s, now, ctx.notes)
    return ctx
