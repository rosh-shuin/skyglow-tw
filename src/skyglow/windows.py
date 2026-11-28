from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from .geo import sun
from .settings import Site
from .timeutil import floor_hour, hour_key, local_date, to_local

FIRE = ("FIRE_SS", "FIRE_SR")


@dataclass(frozen=True)
class Window:
    window_id: str
    site: Site
    phenomenon: str
    target_key: str
    start_ts: int
    end_ts: int
    ref_ts: int
    sun_az: float | None

    @property
    def is_fire(self) -> bool:
        return self.phenomenon in FIRE

    @property
    def setting(self) -> bool:
        return self.phenomenon == "FIRE_SS"


def make_id(site_id: str, phenomenon: str, key: str) -> str:
    return f"{site_id}|{phenomenon}|{key}"


def fire_windows(site: Site, phenomenon: str, now: int, end_limit: int, cfg: dict) -> list[Window]:
    kind = "sunset" if phenomenon == "FIRE_SS" else "sunrise"
    before, after = cfg["window_sunset_min"] if kind == "sunset" else cfg["window_sunrise_min"]
    out = []
    first = local_date(now) - timedelta(days=1)
    for k in range(4):
        d = first + timedelta(days=k)
        ref = sun.sun_event(site.lat, site.lon, site.elev_m, d, kind)
        if ref is None:
            continue
        start, end = ref + int(before * 60), ref + int(after * 60)
        if end <= now or start >= end_limit:
            continue
        key = d.isoformat()
        out.append(Window(make_id(site.id, phenomenon, key), site, phenomenon, key, start, end, ref,
                          sun.sun_azimuth(site.lat, site.lon, ref)))
    return out


def hourly_windows(site: Site, phenomenon: str, now: int, end_limit: int, keep) -> list[Window]:
    out = []
    t = floor_hour(now)
    while t < end_limit:
        if keep(t):
            key = hour_key(t)
            out.append(Window(make_id(site.id, phenomenon, key), site, phenomenon, key, t, t + 3600, t, None))
        t += 3600
    return out


def build(sites: list[Site], now: int, horizon_h: float, scoring: dict) -> list[Window]:
    end_limit = now + int(horizon_h * 3600)
    slots = {int(h) for h in scoring["sea"]["slot_hours"]}
    alt_max = float(scoring["glaze"]["sun_alt_max"])
    out: list[Window] = []
    for site in sites:
        for ph in site.phenomena:
            if ph in FIRE:
                out.extend(fire_windows(site, ph, now, end_limit, scoring["fire"]))
            elif ph == "SEA":
                out.extend(hourly_windows(site, ph, now, end_limit, lambda t: to_local(t).hour in slots))
            elif ph == "GLAZE":
                out.extend(hourly_windows(
                    site, ph, now, end_limit,
                    lambda t, s=site: sun.geometric_elevation(s.lat, s.lon, t + 1800) <= alt_max))
    return out


def save(conn, windows: list[Window], now: int) -> None:
    for w in windows:
        conn.execute(
            """INSERT INTO event_window(window_id, site_id, phenomenon, target_key, start_ts, end_ts, ref_ts, sun_az, created_at)
            VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(window_id) DO UPDATE SET start_ts=excluded.start_ts,
            end_ts=excluded.end_ts, ref_ts=excluded.ref_ts, sun_az=excluded.sun_az""",
            (w.window_id, w.site.id, w.phenomenon, w.target_key, w.start_ts, w.end_ts, w.ref_ts, w.sun_az, now),
        )
