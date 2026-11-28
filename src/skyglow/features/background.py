"""Background features from CWA data, used only by a calibration challenger until backtests show they help.

Seven numbers per forecast: the township forecast's 3-hour rain chance, a cloudiness index from its weather text and a
rain flag; humidity at a station about the site's height ('up') and well below it ('down') when the event is within
`obs_max_lead_h` hours; and two indicators telling the model when either group is missing.
"""
from __future__ import annotations

NAMES = ("cwa_pop", "cwa_cloud", "cwa_rain", "cwa_missing", "obs_rh_up", "obs_rh_down", "obs_missing")
DEFAULTS = {"cwa_missing": 1.0, "obs_missing": 1.0}

# Order matters: the longest phrase first.
CLOUD_TEXT = (("陰時多雲", 0.85), ("多雲時陰", 0.75), ("多雲時晴", 0.35), ("晴時多雲", 0.25), ("陰", 1.0), ("多雲", 0.5),
              ("晴", 0.0))


def cloudiness(text: str | None) -> tuple[float | None, int]:
    """(0 clear .. 1 overcast, rain flag) from CWA weather text such as '多雲時陰短暫雨'."""
    if not text:
        return None, 0
    rain = int(any(w in text for w in ("雨", "雷", "雪")))
    for word, v in CLOUD_TEXT:
        if word in text:
            return v, rain
    return (1.0 if rain else None), rain


def event_time(win) -> int:
    return int(win.ref_ts if win.is_fire else win.start_ts + 1800)


def _period(rows: list, t: int):
    for s, e, v in rows or []:
        if s <= t < e:
            return v
    return None


def compute(win, now: int, town: dict | None, obs: dict | None, obs_max_lead_h: float = 3.0) -> dict:
    out = {k: DEFAULTS.get(k, 0.0) for k in NAMES}
    t = event_time(win)
    if town:
        series = town.get("series") or {}
        pop = _period(series.get("pop"), t)
        wx = _period(series.get("wx"), t)
        cloud, rain = cloudiness(wx)
        if pop is not None or cloud is not None:
            out.update(cwa_pop=round((pop or 0.0) / 100.0, 3), cwa_cloud=cloud if cloud is not None else 0.5,
                       cwa_rain=float(rain), cwa_missing=0.0)
    lead_h = (t - now) / 3600.0
    if obs and lead_h <= obs_max_lead_h:
        up = (obs.get("up") or {}).get("rh")
        down = (obs.get("down") or {}).get("rh")
        if up is not None or down is not None:
            out.update(obs_rh_up=round((up if up is not None else 0.0) / 100.0, 3),
                       obs_rh_down=round((down if down is not None else 0.0) / 100.0, 3), obs_missing=0.0)
    return out
