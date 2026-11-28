from __future__ import annotations

import os
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

TPE = ZoneInfo("Asia/Taipei")
UTC = timezone.utc
WEEKDAYS = "一二三四五六日"


def parse_iso(text: str) -> int:
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TPE)
    return int(dt.timestamp())


def now_ts() -> int:
    override = os.environ.get("SKYGLOW_NOW")
    if override:
        return parse_iso(override)
    return int(datetime.now(UTC).timestamp())


def to_utc(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, UTC)


def to_local(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, TPE)


def local_date(ts: float) -> date:
    return to_local(ts).date()


def date_key(ts: float) -> str:
    return to_local(ts).strftime("%Y-%m-%d")


def hour_key(ts: float) -> str:
    return to_local(ts).strftime("%Y-%m-%dT%H")


def iso_local(ts: float | None) -> str | None:
    if ts is None:
        return None
    return to_local(ts).isoformat(timespec="minutes")


def stamp(ts: float) -> str:
    return to_local(ts).strftime("%Y%m%dT%H%M")


def floor_hour(ts: float) -> int:
    return int(ts // 3600 * 3600)


def local_midnight(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=TPE).timestamp())


def local_datetime_ts(day: str, hhmm: str) -> int:
    return parse_iso(f"{day}T{hhmm}")


def day_of_year(ts: float) -> int:
    return to_local(ts).timetuple().tm_yday


def month(ts: float) -> int:
    return to_local(ts).month
