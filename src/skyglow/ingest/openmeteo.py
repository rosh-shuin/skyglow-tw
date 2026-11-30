from __future__ import annotations

import gzip
import hashlib
import json
import time
from dataclasses import dataclass
from pathlib import Path

from .. import redact, timeutil
from ..mathutil import interp_at


# Kinds of nwp_run rows: the live forecasts' fetches and the history replay's.
LIVE_KINDS = ("site_p:", "site_f:", "path", "aq")
REPLAY_KINDS = ("hc_",)
# Open-Meteo free API (non-commercial): 600 calls a minute, 5,000 an hour, 10,000 a day (open-meteo.com terms)
FREE_TIER = {"per_minute": 600, "per_hour": 5000, "per_day": 10000}


def replay_reserve(limits: dict, live_24h: float) -> float:
    """What the replay leaves the live forecasts in a day: 1.2 x their last 24 hours, at least backfill_reserve_day."""
    return max(float(limits.get("backfill_reserve_day", 3500)), 1.2 * float(live_24h))


class BudgetExceeded(RuntimeError):
    pass


class FetchError(RuntimeError):
    def __init__(self, weight: float, cause: Exception):
        super().__init__(str(cause))
        self.weight = weight
        self.cause = cause


@dataclass(frozen=True)
class Point:
    lat: float
    lon: float
    elev: float | None = None

    @property
    def key(self) -> tuple[float, float]:
        return (round(self.lat, 4), round(self.lon, 4))


@dataclass
class Series:
    times: list[int]
    data: dict[str, list]

    def at(self, var: str, t: float) -> float | None:
        arr = self.data.get(var)
        if arr is None:
            return None
        return interp_at(self.times, arr, t)


def request_weight(n_points: int, n_vars: int, n_models: int, days: int) -> float:
    return n_points * max(1.0, n_vars * max(1, n_models) / 10.0) * max(1.0, days / 14.0)


def points_hash(points: list[Point], variables: list[str], models: list[str]) -> str:
    h = hashlib.sha1()
    for p in sorted(points, key=lambda p: p.key):
        h.update(f"{p.key[0]:.4f},{p.key[1]:.4f},{p.elev};".encode())
    h.update(("|".join(variables) + "#" + "|".join(models)).encode())
    return h.hexdigest()[:16]


def forecast_params(points: list[Point], variables: list[str], models: list[str], days: int,
                    date_range: tuple[str, str] | None = None) -> dict:
    params = {
        "latitude": ",".join(f"{p.lat:.4f}" for p in points),
        "longitude": ",".join(f"{p.lon:.4f}" for p in points),
        "hourly": ",".join(variables),
        "timeformat": "unixtime",
        "timezone": "GMT",
    }
    if date_range:
        params["start_date"], params["end_date"] = date_range
    elif days:
        params["forecast_days"] = str(days)
    if models:
        params["models"] = ",".join(models)
    if any(p.elev is not None for p in points):
        params["elevation"] = ",".join("nan" if p.elev is None else f"{p.elev:.0f}" for p in points)
    return params


def resolve(hourly: dict, var: str, model: str, models: list[str]):
    if len(models) > 1:
        return hourly.get(f"{var}_{model}")
    if var in hourly:
        return hourly[var]
    if models:
        return hourly.get(f"{var}_{models[0]}")
    return None


def parse(payloads: list, points: list[Point], variables: list[str], models: list[str]) -> dict:
    items: list = []
    for p in payloads:
        if isinstance(p, list):
            items.extend(p)
        else:
            items.append(p)
    if len(items) != len(points):
        raise ValueError(f"expected {len(points)} locations, got {len(items)}")
    names = models or ["default"]
    out: dict = {}
    for pt, item in zip(points, items):
        if not isinstance(item, dict) or item.get("error"):
            raise ValueError(f"bad response for {pt.key}: {str(item)[:200]}")
        hourly = item.get("hourly") or {}
        times = [int(t) for t in hourly.get("time", [])]
        per = {}
        for m in names:
            data = {}
            for v in variables:
                arr = resolve(hourly, v, m, models)
                data[v] = arr if arr is not None and len(arr) == len(times) else [None] * len(times)
            per[m] = Series(times, data)
        out[pt.key] = per
    return out


_PROCESS_RECENT: list[tuple[float, float]] = []   # requests of the last minute, shared by every Budget on the real clock


class Budget:
    """Weighted Open-Meteo calls over the last minute, hour and day. `reserve_hour`/`reserve_day` are held back for
    the live forecasts: the history replay uses them, so it can never spend what the next hourly run needs.

    `day_kinds` limits the daily count to fetches whose kind starts with one of these prefixes. The replay counts only
    its own fetches against `per_day - reserve_day`, with the reserve set to what the live forecasts need in a day:
    counting the live fetches of the past 24 hours as well would reserve them twice.

    The per-minute record is shared by all budgets of the process that use the real clock, so the replay, which starts
    seconds after the live fetches, cannot add a second minute's worth on top of them."""

    def __init__(self, conn, limits: dict, sleeper=time.sleep, clock=time.monotonic,
                 reserve_hour: float = 0.0, reserve_day: float = 0.0, day_kinds: tuple[str, ...] | None = None):
        self.conn = conn
        self.per_minute = float(limits.get("per_minute", 500))
        self.per_hour = float(limits.get("per_hour", 4000)) - float(reserve_hour)
        self.per_day = float(limits.get("per_day", 8000)) - float(reserve_day)
        self.reserved = (float(reserve_hour), float(reserve_day))
        self.day_kinds = tuple(day_kinds) if day_kinds else None
        self.sleep = sleeper
        self.clock = clock
        self.recent: list[tuple[float, float]] = _PROCESS_RECENT if clock is time.monotonic else []
        self.pending = 0.0

    def used_since(self, since: int, kinds: tuple[str, ...] | None = None) -> float:
        if not kinds:
            row = self.conn.execute("SELECT COALESCE(SUM(weight), 0) FROM nwp_run WHERE fetched_at >= ?",
                                    (since,)).fetchone()
            return float(row[0])
        return sum(float(r[1] or 0.0) for r in
                   self.conn.execute("SELECT kind, weight FROM nwp_run WHERE fetched_at >= ?", (since,))
                   if str(r[0]).startswith(kinds))

    def acquire(self, weight: float) -> None:
        if weight > self.per_minute:
            raise BudgetExceeded(f"single request weight {weight:.1f} exceeds per-minute limit")
        now = timeutil.now_ts()
        keep = " (the rest is kept for live forecasts)" if any(self.reserved) else ""
        if self.used_since(now - 86400, self.day_kinds) + self.pending + weight > self.per_day:
            raise BudgetExceeded("daily weighted-call budget reached" + keep)
        if self.used_since(now - 3600) + self.pending + weight > self.per_hour:
            raise BudgetExceeded("hourly weighted-call budget reached" + keep)
        while True:
            t = self.clock()
            self.recent[:] = [(ts, w) for ts, w in self.recent if t - ts < 60]
            if sum(w for _, w in self.recent) + weight <= self.per_minute:
                break
            self.sleep(max(1.0, 61 - (t - self.recent[0][0])))
        self.recent.append((self.clock(), weight))
        self.pending += weight

    def commit(self, weight: float) -> None:
        self.pending = max(0.0, self.pending - weight)

    def room(self) -> float:
        """What may still be spent now, by the daily and the hourly count."""
        now = timeutil.now_ts()
        day = self.per_day - self.used_since(now - 86400, self.day_kinds) - self.pending
        hour = self.per_hour - self.used_since(now - 3600) - self.pending
        return max(0.0, min(day, hour))


def fetch(transport, budget: Budget, url: str, points: list[Point], variables: list[str], models: list[str],
          days: int, max_points: int, extra: dict | None = None,
          date_range: tuple[str, str] | None = None) -> tuple[list, float]:
    w1 = request_weight(1, len(variables), len(models), days)
    per_chunk = max(1, min(max_points, int(budget.per_minute * 0.9 // w1)))
    payloads: list = []
    total = 0.0
    for i in range(0, len(points), per_chunk):
        chunk = points[i:i + per_chunk]
        w = request_weight(len(chunk), len(variables), len(models), days)
        budget.acquire(w)
        total += w
        params = forecast_params(chunk, variables, models, days, date_range)
        if extra:
            params.update(extra)
        try:
            payloads.append(transport.get_json(url, params))
        except Exception as exc:
            raise FetchError(total, exc) from exc
    return payloads, total


def archived_run(issue_ts: int, lag_hours: float, run_hours) -> int:
    """Latest model run that had been published by issue_ts (UTC run hours, fixed publication lag)."""
    t = issue_ts - int(lag_hours * 3600)
    day = t - t % 86400
    candidates = [day + h * 3600 for h in run_hours] + [day - 86400 + h * 3600 for h in run_hours]
    return max(c for c in candidates if c <= t)


def run_param(init_ts: int) -> str:
    return timeutil.to_utc(init_ts).strftime("%Y-%m-%dT%H:%M")


def model_metadata(transport, template: str | None, meta_ids: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not template:
        return out
    for model, ids in (meta_ids or {}).items():
        if not ids:
            continue
        for meta_id in [ids] if isinstance(ids, str) else ids:
            try:
                data = transport.get_json(template.format(model=meta_id), {})
                init = int(data["last_run_initialisation_time"])
            except Exception:
                continue
            best = out.get(model)
            if best is None or init > best["init"]:
                out[model] = {"meta_id": meta_id, "init": init,
                              "available": data.get("last_run_availability_time")}
    return out


def record(conn, home: Path, kind: str, url: str, models: list[str], variables: list[str], days: int,
           points: list[Point], payloads: list | None, fetched_at: int, weight: float, status: str,
           phash: str | None, init_time: int | None = None, error: str | None = None) -> int:
    error = redact.text(error)
    cur = conn.execute(
        """INSERT INTO nwp_run(kind, models, init_time, fetched_at, n_points, weight, status, points_hash, path, error)
        VALUES (?,?,?,?,?,?,?,?,NULL,?)""",
        (kind, ",".join(models), init_time, fetched_at, len(points), weight, status, phash, error),
    )
    fetch_id = int(cur.lastrowid)
    if payloads is not None:
        folder = home / "nwp" / timeutil.to_utc(fetched_at).strftime("%Y%m%d")
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{fetch_id:08d}_{kind}.json.gz"
        body = {"kind": kind, "url": url, "models": models, "variables": variables, "days": days,
                "fetched_at": fetched_at, "points": [[p.lat, p.lon, p.elev] for p in points], "payloads": payloads}
        with gzip.open(path, "wt", encoding="utf-8") as f:
            json.dump(body, f, separators=(",", ":"))
        conn.execute("UPDATE nwp_run SET path=? WHERE fetch_id=?", (path.relative_to(home).as_posix(), fetch_id))
    conn.commit()
    return fetch_id


def payload_path(path: str | Path, home: Path | None = None) -> Path:
    """Stored payload paths are relative to SKYGLOW_HOME, so the data folder can move between machines."""
    p = Path(path)
    return p if p.is_absolute() or home is None else Path(home) / p


def load_body(path: str | Path, home: Path | None = None) -> dict:
    with gzip.open(payload_path(path, home), "rt", encoding="utf-8") as f:
        return json.load(f)


def load(path: str | Path, home: Path | None = None) -> tuple[dict, dict]:
    body = load_body(path, home)
    points = [Point(a, b, c) for a, b, c in body["points"]]
    parsed = parse(body["payloads"], points, body["variables"], body["models"])
    return parsed, body
