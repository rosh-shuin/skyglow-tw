"""Which airports' METAR can label a sunrise/sunset spot, chosen from IEM's station table instead of by hand.

IEM publishes every station of its Taiwan ASOS network with position, elevation and the end of its archive
(https://mesonet.agron.iastate.edu/geojson/network/TW__ASOS.geojson; checked 2026-11-28: 8 stations, RCKU's archive
ends 2014-03-10). A spot uses the active airports within `max_km`, nearest first, whose elevation differs from the
spot's by at most `max_dz_m`. The table is refreshed once a day and kept in the database.
"""
from __future__ import annotations

from .. import db
from ..mathutil import haversine_km

NETWORK_URL = "https://mesonet.agron.iastate.edu/geojson/network/TW__ASOS.geojson"
META_KEY = "metar_network"


def parse_network(payload: dict) -> list[dict]:
    out = []
    for f in payload.get("features") or []:
        p = f.get("properties") or {}
        coords = (f.get("geometry") or {}).get("coordinates") or [None, None]
        sid = p.get("sid") or f.get("id")
        if not sid or coords[0] is None:
            continue
        out.append({"id": str(sid), "name": p.get("sname"), "lat": float(coords[1]), "lon": float(coords[0]),
                    "elev_m": None if p.get("elevation") is None else round(float(p["elevation"]), 1),
                    "archive_end": p.get("archive_end"), "active": p.get("archive_end") in (None, "")})
    return out


def network(conn, transport, now: int, max_age_h: float = 24.0) -> list[dict]:
    cached = db.loads(db.get_meta(conn, META_KEY, "") or "null") or {}
    if cached.get("stations") and now - int(cached.get("fetched_at") or 0) < max_age_h * 3600:
        return cached["stations"]
    try:
        stations = parse_network(transport.get_json(NETWORK_URL, {}))
    except Exception:
        return cached.get("stations") or []
    if stations:
        db.set_meta(conn, META_KEY, db.dumps({"fetched_at": now, "url": NETWORK_URL, "stations": stations}))
    return stations


def assign(sites, stations: list[dict], max_km: float, max_dz_m: float, per_site: int = 2) -> tuple[dict, dict]:
    """({site_id: [icao, ...]}, {site_id: reason}) for the sunrise/sunset sites."""
    use, why = {}, {}
    active = [s for s in stations if s.get("active")]
    for site in sites:
        if not {"FIRE_SS", "FIRE_SR"} & set(site.phenomena) or site.elev_m is None:
            continue
        near = sorted(((haversine_km(site.lat, site.lon, a["lat"], a["lon"]), a) for a in active), key=lambda x: x[0])
        ok = [(d, a) for d, a in near if d <= max_km and abs((a["elev_m"] or 0.0) - site.elev_m) <= max_dz_m]
        if ok:
            use[site.id] = [a["id"] for _, a in ok[:per_site]]
        elif near:
            d, a = near[0]
            dz = abs((a["elev_m"] or 0.0) - site.elev_m)
            why[site.id] = (f"最近的有報文機場 {a['id']} 在 {d:.0f} km 外" if d > max_km
                            else f"最近的有報文機場 {a['id']} 與觀測點高度差 {dz:.0f} m")
        else:
            why[site.id] = "沒有可用的機場報文"
    return use, why


def distances(site, stations: list[dict], ids: list[str]) -> list[dict]:
    by = {s["id"]: s for s in stations}
    out = []
    for i in ids:
        a = by.get(i)
        if a:
            out.append({"icao": i, "name": a.get("name"), "elev_m": a.get("elev_m"),
                        "distance_km": round(haversine_km(site.lat, site.lon, a["lat"], a["lon"]), 1)})
    return out
