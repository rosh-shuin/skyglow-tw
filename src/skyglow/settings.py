from __future__ import annotations

import csv
import hashlib
import json
import math
import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
PHENOMENA = ("FIRE_SS", "FIRE_SR", "SEA", "GLAZE")
# config/spots.csv is the user's own list (天氣景觀, 區域, 區域排名, 攝影地點, 緯度, 經度), kept verbatim
SHEET_PHENOMENA = {"日出火燒雲": "FIRE_SR", "日落火燒雲": "FIRE_SS", "日出雲海": "SEA", "琉璃光": "GLAZE"}
REGIONS = ("北部", "中部", "南部", "東部")
ATTRS_FILE = "site_attrs.json"
HORIZON_STEP_DEG = 5.0


@dataclass(frozen=True)
class Entry:
    """One row of config/spots.csv."""
    phenomenon: str
    region: str
    rank: int
    name: str


@dataclass(frozen=True)
class Site:
    """A forecast location: one coordinate of config/spots.csv. Everything except the coordinate and the user's names
    comes from data sources (see terrain.py); a site whose attributes are not computed yet is not forecast."""
    id: str
    name: str
    lat: float
    lon: float
    phenomena: tuple[str, ...]
    entries: tuple[Entry, ...] = ()
    elev_m: float | None = None              # DEM (AWS Terrain Tiles, terrarium)
    horizon: tuple[float, ...] | None = None  # terrain horizon angle in degrees, every 5° of azimuth from north
    light_index: float | None = None          # VIIRS Black Marble lights below the site, 0..1
    type: str = "unknown"                     # mountain / coast / inland, from the DEM
    coast_km: float | None = None             # distance to the nearest sea pixel within 5 km, else None
    light_ref: str = ""

    @property
    def active(self) -> bool:
        return self.elev_m is not None

    @property
    def key(self) -> tuple[float, float]:
        return (round(float(self.lat), 4), round(float(self.lon), 4))

    def horizon_at(self, az: float | None) -> float | None:
        if self.horizon is None or az is None or not self.horizon:
            return None
        n = len(self.horizon)
        x = (float(az) % 360.0) / (360.0 / n)
        i = int(math.floor(x)) % n
        f = x - math.floor(x)
        return self.horizon[i] * (1 - f) + self.horizon[(i + 1) % n] * f

    def regions(self, phenomenon: str | None = None) -> list[str]:
        return sorted({e.region for e in self.entries if phenomenon in (None, e.phenomenon)}, key=REGIONS.index)


@dataclass
class Settings:
    root: Path
    home: Path
    sites: list[Site]
    models: dict
    scoring: dict
    cameras: list[dict]
    camera_cfg: dict = field(default_factory=dict)
    spots_hash: str = ""
    attrs_meta: dict = field(default_factory=dict)

    @property
    def active_sites(self) -> list[Site]:
        return [s for s in self.sites if s.active]

    @property
    def model_ids(self) -> list[str]:
        return [m["id"] for m in self.models["models"]]

    @property
    def db_path(self) -> Path:
        return self.home / "skyglow.sqlite"

    @property
    def spots_path(self) -> Path:
        return self.root / "config" / "spots.csv"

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


def site_id(lat: float, lon: float) -> str:
    return f"s{round(lat * 1000):05d}_{round(lon * 1000):06d}"


def read_spots(path: Path) -> list[tuple[Entry, float, float]]:
    out = []
    with path.open(encoding="utf-8-sig", newline="") as f:
        for i, row in enumerate(csv.reader(f)):
            if i == 0 or not row or not row[0].strip():
                continue
            sheet, region, rank, name, lat, lon = (c.strip() for c in row[:6])
            ph = SHEET_PHENOMENA.get(sheet)
            if ph is None:
                raise ValueError(f"spots.csv line {i + 1}: unknown 天氣景觀 {sheet!r}")
            if region not in REGIONS:
                raise ValueError(f"spots.csv line {i + 1}: unknown 區域 {region!r}")
            la, lo = float(lat), float(lon)
            if not (21.0 <= la <= 26.5 and 119.0 <= lo <= 122.5):
                raise ValueError(f"spots.csv line {i + 1}: {name} ({la}, {lo}) is outside Taiwan")
            out.append((Entry(ph, region, int(rank), name), la, lo))
    return out


def file_hash(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()[:12]


def build_sites(spots: list[tuple[Entry, float, float]], attrs: dict | None) -> list[Site]:
    """One site per id: rows whose coordinates round to the same 0.001 deg (about 100 m) are one place. The sheet has
    one such pair, 頂石棹 (23.47826, 120.70133) and 阿里山石棹周邊 (23.478, 120.701), 40 m apart; the site takes the
    coordinate and name used by most rows and keeps every row as an entry."""
    groups: dict[str, list[tuple[Entry, float, float]]] = {}
    for e, la, lo in spots:
        # the id is taken from the coordinate rounded to 4 decimals, as it always was: rounding the raw value instead
        # moves some ids by one (金龍山 120.90654 -> 120907 instead of 120906) and cuts them off their history
        groups.setdefault(site_id(round(la, 4), round(lo, 4)), []).append((e, round(la, 5), round(lo, 5)))
    sites = []
    for sid, rows in groups.items():
        entries = [e for e, _, _ in rows]
        (la, lo), _ = Counter((a, b) for _, a, b in rows).most_common(1)[0]
        names = Counter(e.name for e in entries)
        top = max(names.values())
        name = max((n for n, c in names.items() if c == top), key=lambda n: (len(n), n))
        phen = tuple(p for p in PHENOMENA if any(e.phenomenon == p for e in entries))
        a = (attrs or {}).get(sid) or {}
        hz = a.get("horizon")
        sites.append(Site(
            id=sid, name=name, lat=la, lon=lo, phenomena=phen, entries=tuple(entries),
            elev_m=None if a.get("elev_m") is None else float(a["elev_m"]),
            horizon=None if not hz else tuple(float(x) for x in hz),
            light_index=None if a.get("light_index") is None else float(a["light_index"]),
            type=str(a.get("type") or "unknown"),
            coast_km=None if a.get("coast_km") is None else float(a["coast_km"]),
            light_ref=str(a.get("light_ref") or ""),
        ))
    return sorted(sites, key=lambda s: s.id)


def load_attrs(home: Path, spots_hash: str) -> tuple[dict, dict]:
    p = home / ATTRS_FILE
    if not p.exists():
        return {}, {}
    try:
        body = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return {}, {}
    meta = {k: v for k, v in body.items() if k != "sites"}
    if body.get("spots_hash") != spots_hash:
        return {}, {**meta, "stale": True}
    return body.get("sites") or {}, meta


def load(root: Path | str | None = None, home: Path | str | None = None) -> Settings:
    root = Path(root or os.environ.get("SKYGLOW_ROOT") or ROOT)
    home = Path(home or os.environ.get("SKYGLOW_HOME") or root / "var")
    home.mkdir(parents=True, exist_ok=True)
    cfg = root / "config"
    spots_path = cfg / "spots.csv"
    spots = read_spots(spots_path)
    h = file_hash(spots_path)
    attrs, meta = load_attrs(home, h)
    cams = _yaml(cfg / "cameras.yaml")
    return Settings(
        root=root,
        home=home,
        sites=build_sites(spots, attrs),
        models=_yaml(cfg / "models.yaml"),
        scoring=_yaml(cfg / "scoring.yaml"),
        cameras=cams.get("cameras", []) or [],
        camera_cfg={k: v for k, v in cams.items() if k != "cameras"},
        spots_hash=h,
        attrs_meta=meta,
    )
