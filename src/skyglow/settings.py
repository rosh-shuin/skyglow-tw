from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
PHENOMENA = ("FIRE_SS", "FIRE_SR", "SEA", "GLAZE")


@dataclass(frozen=True)
class Site:
    id: str
    name: str
    lat: float | None
    lon: float | None
    elev_m: float
    type: str
    phenomena: tuple[str, ...]
    view_az: tuple[float, float]
    horizon_deg: float
    light_index: float | None
    enabled: bool
    source: str
    notes: str

    @property
    def active(self) -> bool:
        return self.enabled and self.lat is not None and self.lon is not None

    @property
    def key(self) -> tuple[float, float]:
        return (round(float(self.lat), 4), round(float(self.lon), 4))


@dataclass
class Settings:
    root: Path
    home: Path
    sites: list[Site]
    models: dict
    scoring: dict
    cameras: list[dict]
    camera_cfg: dict = field(default_factory=dict)

    @property
    def active_sites(self) -> list[Site]:
        return [s for s in self.sites if s.active]

    @property
    def model_ids(self) -> list[str]:
        return [m["id"] for m in self.models["models"]]

    @property
    def db_path(self) -> Path:
        return self.home / "skyglow.sqlite"

    def site(self, site_id: str) -> Site:
        for s in self.sites:
            if s.id == site_id:
                return s
        raise KeyError(site_id)

    def dir(self, *parts: str) -> Path:
        p = self.home.joinpath(*parts)
        p.mkdir(parents=True, exist_ok=True)
        return p


def _yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def _site(d: dict) -> Site:
    phen = tuple(d.get("phenomena") or ())
    bad = [p for p in phen if p not in PHENOMENA]
    if bad:
        raise ValueError(f"site {d.get('id')}: unknown phenomena {bad}")
    view = d.get("view_az") or [0, 360]
    if len(view) != 2:
        raise ValueError(f"site {d.get('id')}: view_az needs two numbers")
    return Site(
        id=str(d["id"]),
        name=str(d.get("name", d["id"])),
        lat=None if d.get("lat") is None else float(d["lat"]),
        lon=None if d.get("lon") is None else float(d["lon"]),
        elev_m=float(d.get("elev_m") or 0.0),
        type=str(d.get("type", "unknown")),
        phenomena=phen,
        view_az=(float(view[0]), float(view[1])),
        horizon_deg=float(d.get("horizon_deg") or 0.0),
        light_index=None if d.get("light_index") is None else float(d["light_index"]),
        enabled=bool(d.get("enabled", True)),
        source=str(d.get("source", "")),
        notes=str(d.get("notes", "")),
    )


def load(root: Path | str | None = None, home: Path | str | None = None) -> Settings:
    root = Path(root or os.environ.get("SKYGLOW_ROOT") or ROOT)
    home = Path(home or os.environ.get("SKYGLOW_HOME") or root / "var")
    home.mkdir(parents=True, exist_ok=True)
    cfg = root / "config"
    sites = [_site(d) for d in _yaml(cfg / "sites.yaml").get("sites", [])]
    ids = [s.id for s in sites]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate site ids in sites.yaml")
    cams = _yaml(cfg / "cameras.yaml")
    return Settings(
        root=root,
        home=home,
        sites=sites,
        models=_yaml(cfg / "models.yaml"),
        scoring=_yaml(cfg / "scoring.yaml"),
        cameras=cams.get("cameras", []) or [],
        camera_cfg={k: v for k, v in cams.items() if k != "cameras"},
    )
