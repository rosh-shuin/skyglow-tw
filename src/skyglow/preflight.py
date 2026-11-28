from __future__ import annotations

import json
import sys
from datetime import timedelta

from . import db, settings as settings_mod, timeutil
from .ingest import meteoblue as mb
from .ingest import openmeteo as om
from .ingest import transport as net


def coverage(series, var: str) -> float:
    arr = series.data.get(var) or []
    return round(sum(1 for v in arr if v is not None) / len(arr), 3) if arr else 0.0


def gaps(series, var: str) -> tuple[float, float | None]:
    stamps = [t for t, v in zip(series.times, series.data.get(var) or []) if v is not None]
    if len(stamps) < 2:
        return 0.0, None
    return (stamps[-1] - stamps[0]) / 3600.0, max(b - a for a, b in zip(stamps, stamps[1:])) / 3600.0


def available(series, var: str, min_span_h: float, max_gap_h: float) -> bool:
    span, gap = gaps(series, var)
    return gap is not None and span >= min_span_h and gap <= max_gap_h


def probe_variables(settings) -> list[str]:
    m = settings.models
    out = ["cloud_cover_low", "cloud_cover_mid", "cloud_cover_high", "relative_humidity_2m", "precipitation"]
    out += [f"relative_humidity_{p}hPa" for p in m["lower_levels"] + m["upper_levels"]]
    out += [f"geopotential_height_{p}hPa" for p in m["lower_levels"]]
    return out


def _request(transport, url: str, pt: om.Point, variables: list[str], models: list[str]):
    params = om.forecast_params([pt], variables, models, 2)
    params["wind_speed_unit"] = "ms"
    return om.parse([transport.get_json(url, params)], [pt], variables, models)[pt.key]


def check_forecast(settings, transport, site, models: list[str]) -> tuple[dict, float]:
    m = settings.models
    span_h = float(m.get("preflight_min_span_hours", 24))
    gap_h = float(m.get("preflight_max_gap_hours", 3))
    variables = probe_variables(settings)
    pt = om.Point(site.lat, site.lon, site.elev_m)
    url = m["forecast_api"]
    rejected: dict[str, str] = {}
    weight = om.request_weight(1, len(variables), len(models), 2)
    try:
        parsed = _request(transport, url, pt, variables, models)
    except Exception:
        parsed = {}
        for model in models:
            weight += 1.0
            try:
                _request(transport, url, pt, ["cloud_cover_low"], [model])
            except Exception as exc:
                rejected[model] = str(exc)[:200]
        good = [x for x in models if x not in rejected]
        if good:
            weight += om.request_weight(1, len(variables), len(good), 2)
            parsed = _request(transport, url, pt, variables, good)
    report = {}
    for model in models:
        if model in rejected:
            report[model] = {"usable": False, "error": rejected[model]}
            continue
        series = parsed.get(model)
        if series is None:
            report[model] = {"usable": False, "error": "no data returned"}
            continue
        ok = {v: available(series, v, span_h, gap_h) for v in variables}
        clouds = ("cloud_cover_low", "cloud_cover_mid", "cloud_cover_high")
        levels = [p for p in m["lower_levels"]
                  if ok.get(f"relative_humidity_{p}hPa") and ok.get(f"geopotential_height_{p}hPa")]
        report[model] = {"usable": all(ok[v] for v in clouds),
                         "cloud_coverage": min(coverage(series, v) for v in clouds),
                         "cloud_max_gap_h": max((gaps(series, v)[1] or 99.0) for v in clouds),
                         "profile_levels": levels, "missing": [v for v, good in ok.items() if not good]}
    return report, weight


def check_air_quality(settings, transport, site) -> dict:
    m = settings.models
    pt = om.Point(site.lat, site.lon)
    variables = list(m["air_quality_hourly"])
    try:
        params = om.forecast_params([pt], variables, [], 2)
        params["cell_selection"] = "nearest"
        payload = transport.get_json(m["air_quality_api"], params)
        series = om.parse([payload], [pt], variables, [])[pt.key]["default"]
        return {"ok": True, "coverage": {v: coverage(series, v) for v in variables}}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


def check_single_runs(settings, transport, site, models: list[str], now: int) -> dict:
    m = settings.models
    hc = m.get("hindcast") or {}
    url = m.get("single_runs_api")
    if not url or not models:
        return {"checked": False}
    init = om.archived_run(now - 86400, float(hc.get("availability_lag_hours", 8)), hc.get("run_hours", [0, 6, 12, 18]))
    day = timeutil.to_utc(init).date()
    pt = om.Point(site.lat, site.lon, site.elev_m)
    out = {"checked": True, "run": om.run_param(init)}
    for rng in ((day.isoformat(), (day + timedelta(days=1)).isoformat()), None):
        params = om.forecast_params([pt], ["cloud_cover_low"], models, 0 if rng is None else 1, rng)
        params.update({"run": om.run_param(init), "wind_speed_unit": "ms"})
        try:
            parsed = om.parse([transport.get_json(url, params)], [pt], ["cloud_cover_low"], models)[pt.key]
        except Exception as exc:
            out["error" if rng is None else "date_range_error"] = str(exc)[:200]
            continue
        out.update({"ok": True, "date_range": rng is not None,
                    "coverage": {k: coverage(v, "cloud_cover_low") for k, v in parsed.items()}})
        out.pop("error", None)
        return out
    out["ok"] = False
    return out


def check_meteoblue(settings, transport, site) -> dict:
    cfg = (settings.models.get("providers") or {}).get("meteoblue") or {}
    key = mb.api_key(cfg) if cfg else None
    if not key:
        return {"configured": False}
    try:
        series, meta = mb.parse(transport.get_json(mb.url(cfg), mb.params(site, key)))
        return {"configured": True, "ok": True, "hours": len(series.times),
                "coverage": {v: coverage(series, v) for v in mb.LAYERS}, "metadata": meta}
    except Exception as exc:
        return {"configured": True, "ok": False, "error": str(exc)[:300]}


def run(settings, conn, transport, now: int, with_meteoblue: bool = True, with_single_runs: bool = True) -> dict:
    sites = settings.active_sites
    if not sites:
        raise RuntimeError("no active sites with coordinates")
    site = sites[0]
    prev = latest(conn) or {}
    models = settings.model_ids
    forecast, weight = check_forecast(settings, transport, site, models)
    om.record(conn, settings.home, "preflight", settings.models["forecast_api"], models, [], 2,
              [om.Point(site.lat, site.lon, site.elev_m)], None, now, weight, "ok", None)
    meta = om.model_metadata(transport, settings.models.get("meta_url_template"), settings.models.get("meta_ids") or {})
    report = {
        "checked_at": timeutil.iso_local(now),
        "checked_ts": now,
        "site": site.id,
        "forecast": forecast,
        "usable_models": [m for m in models if forecast[m].get("usable")],
        "air_quality": check_air_quality(settings, transport, site),
        "metadata": {k: {"meta_id": v["meta_id"], "init": timeutil.iso_local(v["init"]),
                         "available": timeutil.iso_local(v["available"]) if v.get("available") else None}
                     for k, v in meta.items()},
        "meteoblue": (check_meteoblue(settings, transport, site) if with_meteoblue
                      else prev.get("meteoblue") or {"skipped": True}),
        "weight": round(weight, 2),
    }
    report["single_runs"] = (check_single_runs(settings, transport, site, report["usable_models"], now)
                             if with_single_runs else prev.get("single_runs") or {"checked": False})
    report["ok"] = bool(report["usable_models"])
    db.set_meta(conn, "preflight", db.dumps(report))
    conn.commit()
    (settings.home / "preflight.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    return report


def latest(conn) -> dict | None:
    return db.loads(db.get_meta(conn, "preflight"))


def models_in_use(conn, settings) -> list[str]:
    rep = latest(conn)
    usable = set(rep.get("usable_models") or []) if rep else set()
    chosen = [m for m in settings.model_ids if m in usable]
    return chosen or list(settings.model_ids)


def is_stale(conn, settings, now: int) -> bool:
    rep = latest(conn)
    max_age = float(settings.models.get("preflight_max_age_hours", 24)) * 3600
    return rep is None or now - int(rep.get("checked_ts", 0)) >= max_age


def main() -> int:
    s = settings_mod.load()
    conn = db.connect(s.db_path)
    try:
        rep = run(s, conn, net.make_transport(), timeutil.now_ts(), with_meteoblue="--no-meteoblue" not in sys.argv,
                  with_single_runs="--no-single-runs" not in sys.argv)
    finally:
        conn.close()
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    return 0 if rep["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
