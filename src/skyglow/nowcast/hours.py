"""Which clock hours each page cares about.

日出雲海 (SEA): the hours overlapping sunrise + sea.sunrise_window_h[0] .. sunrise + sea.sunrise_window_h[1] (the same
hours as the cloud-sea forecast's windows, skyglow.windows.sunrise_hours). 琉璃光 (GLAZE): the hours overlapping sunset
.. the next sunrise. The short-range model learns from the hours of either, and each page is checked and shown on its
own hours only. An hour is [t, t + 1 h); its answer is the state at t.
"""
from __future__ import annotations

from datetime import timedelta

import numpy as np

from ..geo import sun
from ..timeutil import local_date

PAGES = ("SEA", "GLAZE")


def sea_span(scoring: dict) -> tuple[float, float]:
    a, b = scoring["sea"]["sunrise_window_h"]
    return float(a), float(b)


def page_hours(site, t0: int, n: int, page: str, span: tuple[float, float]) -> np.ndarray:
    """For the clock hours t0, t0 + 1 h, ... (n of them): whether `page` cares about each one at `site`."""
    t = t0 + np.arange(n, dtype=np.int64) * 3600
    first = local_date(int(t0)) - timedelta(days=1)
    days = int(n // 24) + 3
    rises = [sun.sun_event(site.lat, site.lon, site.elev_m, first + timedelta(days=k), "sunrise") for k in range(days)]
    out = np.zeros(n, dtype=bool)
    if page == "SEA":
        for r in rises:
            if r is not None:
                out |= (t + 3600 > r + int(span[0] * 3600)) & (t < r + int(span[1] * 3600))
        return out
    sets = [sun.sun_event(site.lat, site.lon, site.elev_m, first + timedelta(days=k), "sunset") for k in range(days)]
    for k in range(days - 1):
        if sets[k] is not None and rises[k + 1] is not None:
            out |= (t + 3600 > sets[k]) & (t < rises[k + 1])
    return out


def masks(sites: list, site_ids: list[str], t0: int, n: int, span) -> tuple[np.ndarray, dict]:
    """(hours to learn from: either page's hours at every spot, {page: that page's hours at its own spots})."""
    by_id = {s.id: s for s in sites}
    learn = np.zeros((len(site_ids), n), dtype=bool)
    pages = {p: np.zeros((len(site_ids), n), dtype=bool) for p in PAGES}
    for i, sid in enumerate(site_ids):
        s = by_id[sid]
        for p in PAGES:
            m = page_hours(s, t0, n, p, span)
            learn[i] |= m
            if p in s.phenomena:
                pages[p][i] = m
    return learn, pages
