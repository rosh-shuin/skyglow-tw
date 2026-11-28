from __future__ import annotations

from ..mathutil import ramp, sigmoid
from . import sea

COMPONENTS = ("sea", "light", "thickness", "dark")


def compute(site, series, levels: list[int], sea_cfg: dict, cfg: dict, t: float, sun_alt: float,
            moon: tuple[float, float]) -> dict | None:
    if site.light_index is None:  # no city-light data for this site: not scored rather than guessed
        return None
    s = sea.compute(site, series, levels, sea_cfg, t)
    if s is None:
        return None
    f = s["features"]
    base, top = f["cloud_base_m"], f["cloud_top_m"]
    if base is None or top is None:
        thick = None
        f_thick = 0.0
    else:
        thick = top - base
        lo, lo_s = cfg["thick_low"]
        hi, hi_s = cfg["thick_high"]
        f_thick = sigmoid((thick - lo) / lo_s) * sigmoid((hi - thick) / hi_s)
    a0, a1, dmin = cfg["dark"]
    f_dark = ramp(sun_alt, a0, a1, dmin, 1.0)
    light = site.light_index
    comps = {"sea": s["score"] / 100.0, "light": light, "thickness": f_thick, "dark": f_dark}
    score = 100.0
    for k in COMPONENTS:
        score *= comps[k]
    features = {**f, **{f"sea_{k}": v for k, v in s["components"].items()}, "cloud_thickness_m": thick,
                "sun_alt_deg": sun_alt, "moon_alt_deg": moon[0], "moon_illum": moon[1]}
    return {"score": score, "components": comps, "features": features}
