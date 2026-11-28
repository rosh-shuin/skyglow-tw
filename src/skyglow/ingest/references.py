from __future__ import annotations

import os
import time
from pathlib import Path
from urllib.parse import quote

from . import meteoblue

EXT = {"image/png": ".png", "image/jpeg": ".jpg", "image/svg+xml": ".svg", "image/gif": ".gif", "image/webp": ".webp"}


def links(site) -> list[dict]:
    return [
        {"label": "meteoblue 7 日", "url": meteoblue.page_url(site, "week")},
        {"label": "meteoblue 多模式", "url": meteoblue.page_url(site, "forecast/multimodel")},
        {"label": "Meteograms", "url": "https://meteograms.com/"},
    ]


def fill(template: str, site, token: str) -> str:
    """Substitute {lat} {lon} {elev} {name} {token}; any other braces (e.g. JSON options) are left untouched."""
    values = {"lat": f"{site.lat:.4f}", "lon": f"{site.lon:.4f}", "elev": str(int(round(site.elev_m))),
              "name": quote(site.name), "token": token}
    for k, v in values.items():
        template = template.replace("{" + k + "}", v)
    return template


def _stale(path: Path, hours: float, now: float) -> bool:
    return not path.exists() or now - path.stat().st_mtime >= hours * 3600 - 600


def _save(folder: Path, stem: str, body: bytes, ctype: str) -> Path:
    ext = EXT.get(ctype.split(";")[0].strip().lower())
    if ext is None:
        raise ValueError(f"not an image: {ctype or 'no content type'}")
    for old in folder.glob(f"{stem}.*"):
        old.unlink(missing_ok=True)
    path = folder / f"{stem}{ext}"
    path.write_bytes(body)
    return path


def existing(folder: Path, stem: str) -> Path | None:
    found = sorted(folder.glob(f"{stem}.*"))
    return found[0] if found else None


def refresh(settings, transport, notes: list[str], now: float | None = None) -> dict[str, list[dict]]:
    now = time.time() if now is None else now
    cfg = settings.models.get("references") or {}
    folder = settings.dir("export", "refs")
    mb_cfg = cfg.get("meteoblue_images") or {}
    mb_key = os.environ.get(mb_cfg.get("api_key_env", "METEOBLUE_API_KEY")) if mb_cfg.get("enabled") else None
    mg_cfg = cfg.get("meteograms") or {}
    template = os.environ.get(mg_cfg.get("url_template_env", "METEOGRAMS_URL_TEMPLATE"))
    token = os.environ.get(mg_cfg.get("token_env", "METEOGRAMS_TOKEN"), "")
    out: dict[str, list[dict]] = {}
    for site in settings.active_sites:
        images = []
        if mb_key:
            stem = f"{site.id}_meteoblue"
            target = existing(folder, stem)
            if target is None or _stale(target, mb_cfg.get("refresh_hours", 24), now):
                try:
                    body, ctype = transport.get_bytes(mb_cfg["base_url"].rstrip("/") + "/" + mb_cfg["image"], {
                        "lat": f"{site.lat:.4f}", "lon": f"{site.lon:.4f}", "asl": str(int(round(site.elev_m))),
                        "apikey": mb_key})
                    target = _save(folder, stem, body, ctype)
                except Exception as exc:
                    notes.append(f"meteoblue image {site.id}: {exc}")
            if target is not None:
                images.append({"provider": "meteoblue", "src": f"refs/{target.name}",
                               "link": meteoblue.page_url(site, "week")})
        if template:
            stem = f"{site.id}_meteograms"
            target = existing(folder, stem)
            if target is None or _stale(target, mg_cfg.get("refresh_hours", 24), now):
                try:
                    src = fill(template, site, token)
                    body, ctype = transport.get_bytes(src, None)
                    target = _save(folder, stem, body, ctype)
                except Exception as exc:
                    notes.append(f"meteograms image {site.id}: {exc}")
            if target is not None:
                images.append({"provider": "meteograms", "src": f"refs/{target.name}", "link": "https://meteograms.com/"})
        out[site.id] = images
    return out
