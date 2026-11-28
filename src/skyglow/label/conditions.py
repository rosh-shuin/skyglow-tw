"""Observation labels: did the conditions a forecast is about actually occur? Real observations only.

Two sources, each answering a narrower question than "did people see it":

- Sunrise and sunset (FIRE_SR, FIRE_SS): the METAR of a nearby airport closest to the sun event (within
  `max_offset_min`). Conditions occurred when cloud high enough to stay lit (see `metar.features`) covers at least SCT
  and at most BKN, cloud at the observer's level covers at most SCT, and there is no rain (nor fog, for sites near sea
  level). That is the cloud setting the fire index scores; whether the horizon toward the sun was open and how strong
  the colour was, an airport report cannot tell.
- Cloud sea and glaze (SEA, GLAZE): a pair of CWA stations, one at about the site's height or above ('up') and one
  well below it ('down'). Conditions occurred when the lower station is in cloud or fog (relative humidity at or
  above `down_rh_min`, or visibility under `down_vis_km`, or fog reported) while the upper one is clear (humidity at
  or below `up_rh_max`, no fog, rain or precipitation): the cloud top lies between the two. Two pairs are tried in
  turn: the automatic-station pair picked every hour (observations kept from each run) and a pair of staffed
  stations whose hourly history for the last 30 days CWA publishes (C-B0024-001).

Labels are stored with sources `obs_metar` and `obs_station` and quality `quality` (human reports are 1.0).
"""
from __future__ import annotations

from .. import db, redact, timeutil
from ..ingest import airports
from ..ingest import metar as metar_mod

SOURCE_METAR = "obs_metar"
SOURCE_STATION = "obs_station"
PAIRS = (("up", "down"), ("up_m", "down_m"))


def _cfg(settings) -> dict:
    return settings.scoring.get("observations") or {}


def fire_condition(f: dict, cfg: dict) -> tuple[int, int]:
    """(occurred, grade 0-3) from METAR features."""
    lo_c, hi_c = float(cfg.get("midhigh_min", 0.4)), float(cfg.get("midhigh_max", 0.8))
    ok = (lo_c <= f["midhigh"] <= hi_c and f["low"] <= float(cfg.get("low_max", 0.5))
          and not f["precip"] and not f["fog"])
    if not ok:
        return 0, 0
    if f["midhigh"] >= 0.7 and f["low"] <= 0.2:
        return 1, 3
    return 1, 2 if f["midhigh"] >= 0.7 or f["low"] <= 0.2 else 1


def station_condition(down: dict, up: dict, cfg: dict) -> tuple[int, int]:
    def has(d, word):
        return word in str(d.get("weather") or "")

    vis = down.get("vis_km")
    down_in_cloud = ((down.get("rh") is not None and down["rh"] >= float(cfg.get("down_rh_min", 96)))
                     or (vis is not None and vis < float(cfg.get("down_vis_km", 2.0))) or has(down, "霧"))
    up_clear = (up.get("rh") is not None and up["rh"] <= float(cfg.get("up_rh_max", 85))
                and not has(up, "霧") and not has(up, "雨") and not (up.get("precip") or 0) > 0
                and (up.get("vis_km") is None or up["vis_km"] >= 5))
    if down_in_cloud and up_clear:
        return 1, 2 if up["rh"] <= 70 else 1
    return 0, 0


def _insert(conn, w, source: str, occurred: int, grade: int, quality: float, annotator: str, note: str, now: int):
    conn.execute(
        """INSERT OR REPLACE INTO label(window_id, source, site_id, phenomenon, target_key, occurred, grade, peak_ts,
        quality, positive_only, annotator, note, created_at) VALUES (?,?,?,?,?,?,?,NULL,?,0,?,?,?)""",
        (w["window_id"], source, w["site_id"], w["phenomenon"], w["target_key"], occurred, grade, quality, annotator,
         note[:500], now))


def label_fire(conn, settings, transport, now: int, lookback_days: float | None = None) -> dict:
    """METAR labels for past sunrise/sunset windows that have none yet; fetches only the reports it needs."""
    cfg = _cfg(settings)
    network = airports.network(conn, transport, now)
    stations, _ = airports.assign(settings.active_sites, network, float(cfg.get("airport_max_km", 60)),
                                  float(cfg.get("airport_max_dz_m", 1500)))
    if not stations:
        return {"windows": 0, "labeled": 0, "airports": len(network)}
    lookback = float(lookback_days or cfg.get("lookback_days", 60))
    delay = int(float(cfg.get("delay_min", 45)) * 60)
    offset = int(float(cfg.get("max_offset_min", 45)) * 60)
    elev_air = {a["id"]: float(a["elev_m"]) for a in network if a.get("elev_m") is not None}
    tried = db.loads(db.get_meta(conn, "metar_tried", "") or "null") or {}
    marks = ",".join("?" * len(stations))
    rows = [dict(r) for r in conn.execute(
        f"""SELECT w.*, s.elev_m FROM event_window w JOIN site s ON s.site_id=w.site_id
        WHERE w.phenomenon IN ('FIRE_SS','FIRE_SR') AND w.site_id IN ({marks})
        AND w.ref_ts<=? AND w.ref_ts>=? AND NOT EXISTS (SELECT 1 FROM label l WHERE l.window_id=w.window_id
        AND l.source=?)""", (*stations, now - delay, now - int(lookback * 86400), SOURCE_METAR))]

    def due(w) -> bool:
        last = int(tried.get(w["window_id"], 0))
        # retry every 3 h; stop once a try came 36 h after the event (the archive is complete by then)
        return now - last >= 3 * 3600 and not (last and last - w["ref_ts"] > 36 * 3600)

    rows = [w for w in rows if due(w)]
    out = {"windows": len(rows), "labeled": 0, "reports": 0, "source": None}
    if not rows:
        return out
    need = sorted({icao for w in rows for icao in stations[w["site_id"]]})
    start = min(w["ref_ts"] for w in rows) - offset - 3600
    end = min(max(w["ref_ts"] for w in rows) + offset + 600, now)
    reports, src = metar_mod.fetch(transport, need, start, end, now)
    out.update(reports=len(reports), source=src)
    by_station: dict[str, list[dict]] = {}
    for m in reports:
        by_station.setdefault(m["station"], []).append(m)
        conn.execute("INSERT OR REPLACE INTO obs(station_id, ts, source, data) VALUES (?,?,?,?)",
                     (m["station"], m["ts"], "metar", db.dumps({"layers": m["layers"], "vis_m": m["vis_m"],
                                                                "wx": m["wx"], "clear": m["clear"], "raw": m["raw"]})))
    quality = float(cfg.get("quality", 0.5))
    split_ft = int(cfg.get("split_ft", 6500))
    meta = db.loads(db.get_meta(conn, "metar_stations", "") or "null") or {}
    for m in reports:  # station position and elevation as the archive gives them
        if m.get("meta") and m["meta"].get("elev_m") is not None:
            meta[m["station"]] = m["meta"]
    for st, info in meta.items():
        if info.get("elev_m") is not None:
            elev_air[st] = float(info["elev_m"])
    db.set_meta(conn, "metar_stations", db.dumps(meta))
    for w in rows:
        tried[w["window_id"]] = now
        best = None
        for icao in stations[w["site_id"]]:
            near = [m for m in by_station.get(icao, []) if abs(m["ts"] - w["ref_ts"]) <= offset]
            if near:
                best = min(near, key=lambda m: abs(m["ts"] - w["ref_ts"]))
                break
        if best is None:
            continue
        f = metar_mod.features(best, split_ft, float(w["elev_m"] or 0.0), elev_air.get(best["station"], 0.0))
        occurred, grade = fire_condition(f, cfg)
        note = (f"{best['station']} {timeutil.iso_local(best['ts'])[11:16]}：高雲 {f['midhigh']:.2f}、"
                f"中低雲 {f['low']:.2f}"
                + (f"、腳下雲層 {f['below']:.2f}" if f["below"] else "")
                + ("、降水" if f["precip"] else "") + ("、霧" if f["fog"] else ""))
        _insert(conn, w, SOURCE_METAR, occurred, grade, quality, f"metar:{best['station']}", note, now)
        out["labeled"] += 1
    keep = now - int(lookback * 86400)
    db.set_meta(conn, "metar_tried", db.dumps({k: v for k, v in tried.items() if v >= keep}))
    conn.commit()
    return out


def label_hourly(conn, settings, now: int, days: float = 3.0) -> dict:
    """Station labels for past cloud-sea and glaze windows, from stored observations of each site's station pairs."""
    cfg = _cfg(settings)
    status = db.loads(db.get_meta(conn, "cwa_obs_status", "") or "null") or {}
    picks = status.get("sites") or {}
    pairs = {site: [(roles[a], roles[b]) for a, b in PAIRS if roles.get(a) and roles.get(b)]
             for site, roles in picks.items()}
    pairs = {k: v for k, v in pairs.items() if v}
    tol = int(float(cfg.get("station_offset_min", 40)) * 60)
    out = {"windows": 0, "labeled": 0, "sites": sorted(pairs), "by_pair": {}}
    if not pairs:
        return out
    marks = ",".join("?" * len(pairs))
    rows = conn.execute(
        f"""SELECT * FROM event_window w WHERE w.phenomenon IN ('SEA','GLAZE') AND w.site_id IN ({marks})
        AND w.end_ts<=? AND w.end_ts>=? AND NOT EXISTS (SELECT 1 FROM label l WHERE l.window_id=w.window_id
        AND l.source=?)""", (*pairs, now, now - int(days * 86400), SOURCE_STATION)).fetchall()
    out["windows"] = len(rows)
    quality = float(cfg.get("quality", 0.5))

    def nearest(station_id: str, t: int) -> dict | None:
        r = conn.execute("""SELECT ts, data FROM obs WHERE station_id=? AND source!='metar' AND ts BETWEEN ? AND ?
            ORDER BY ABS(ts-?) LIMIT 1""", (station_id, t - tol, t + tol, t)).fetchone()
        return None if r is None else {**(db.loads(r["data"]) or {}), "ts": r["ts"]}

    def describe(st: dict, o: dict) -> str:
        name = st.get("name") or st["id"]
        bits = [f"{name} 濕度 {o['rh']:g}%" if o.get("rh") is not None else f"{name} 濕度缺"]
        if o.get("vis_km") is not None:
            bits.append(f"能見度 {o['vis_km']:g} km")
        if o.get("weather"):
            bits.append(str(o["weather"]))
        if o.get("precip"):
            bits.append(f"降水 {o['precip']:g} mm")
        return "、".join(bits)

    for w in rows:
        t = (w["start_ts"] + w["end_ts"]) // 2
        for up_st, down_st in pairs[w["site_id"]]:
            down, up = nearest(down_st["id"], t), nearest(up_st["id"], t)
            if down is None or up is None:
                continue
            occurred, grade = station_condition(down, up, cfg)
            note = f"下 {describe(down_st, down)}；上 {describe(up_st, up)}"
            _insert(conn, w, SOURCE_STATION, occurred, grade, quality, f"cwa:{down_st['id']}/{up_st['id']}", note, now)
            key = f"{down_st['id']}/{up_st['id']}"
            out["by_pair"][key] = out["by_pair"].get(key, 0) + 1
            out["labeled"] += 1
            break
    conn.commit()
    return out


def update(conn, settings, transport, now: int, lookback_days: float | None = None, station_days: float = 3.0) -> dict:
    """Both kinds; a failure of one never stops the other. The result is kept in meta `obs_label_status`."""
    previous = db.loads(db.get_meta(conn, "obs_label_status", "") or "null") or {}
    status: dict = {"at": now}
    try:
        status["metar"] = label_fire(conn, settings, transport, now, lookback_days)
    except Exception as exc:
        conn.rollback()
        status["metar"] = {"error": redact.text(f"{type(exc).__name__}: {exc}")[:300]}
    try:
        status["station"] = label_hourly(conn, settings, now, station_days)
    except Exception as exc:
        conn.rollback()
        status["station"] = {"error": redact.text(f"{type(exc).__name__}: {exc}")[:300]}
    for k in ("metar", "station"):  # keep the time of the last labelling visible next to a later error
        prev_ok = (previous.get(k) or {}).get("last_ok")
        status[k]["last_ok"] = now if status[k].get("labeled") else prev_ok
    counts: dict = {}
    for r in conn.execute("""SELECT source, phenomenon, COUNT(*) AS n, SUM(occurred) AS pos FROM label
            WHERE source IN (?,?) GROUP BY source, phenomenon""", (SOURCE_METAR, SOURCE_STATION)):
        counts.setdefault(r["source"], {})[r["phenomenon"]] = {"n": r["n"], "occurred": r["pos"] or 0}
    status["totals"] = counts
    db.set_meta(conn, "obs_label_status", db.dumps(status))
    conn.commit()
    return status
