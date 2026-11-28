"""Airport weather reports (METAR) near the sites: what the sky actually looked like at sunrise and sunset.

Sources, both public and keyless:
- Iowa Environmental Mesonet (IEM) keeps a global METAR archive; /cgi-bin/request/asos.py returns raw reports for a
  station list and time range (data=metar). Used for history and, by default, for the last hours too.
- NOAA Aviation Weather Center data API (aviationweather.gov/api/data/metar) as the fallback for recent reports.

Both give the raw report text, so one parser reads either. Only the body before trend/remark groups is read (NOSIG,
BECMG, TEMPO and RMK describe forecasts or extras, not the observation).
"""
from __future__ import annotations

import csv
import io
import re
import time
from datetime import datetime, timezone

from .. import timeutil

IEM_URL = "https://mesonet.agron.iastate.edu/cgi-bin/request/asos.py"
AWC_URL = "https://aviationweather.gov/api/data/metar"

COVER = {"FEW": 1.5 / 8, "SCT": 3.5 / 8, "BKN": 6.0 / 8, "OVC": 1.0, "VV": 1.0}
_CLOUD = re.compile(r"^(FEW|SCT|BKN|OVC|VV)(\d{3}|///)(CB|TCU|///)?$")
_TIME = re.compile(r"^(\d{2})(\d{2})(\d{2})Z$")
_WX = re.compile(r"^(\+|-|VC)?(MI|PR|BC|DR|BL|SH|TS|FZ)?((DZ|RA|SN|SG|IC|PL|GR|GS|UP|BR|FG|FU|VA|DU|SA|HZ|PO|SQ|FC|SS|DS)+)$")
_WX_BARE = re.compile(r"^(\+|-|VC)?(TS|SH)$")  # thunderstorm or showers with no precipitation group
_STOP = {"RMK", "NOSIG", "BECMG", "TEMPO", "TREND"}
PRECIP = ("DZ", "RA", "SN", "SG", "IC", "PL", "GR", "GS", "UP")


def obs_time(day: int, hour: int, minute: int, ref_ts: int) -> int:
    """A report gives day-of-month and time only: take the latest such moment not after ref (plus a little slack)."""
    ref = timeutil.to_utc(ref_ts + 3600)
    year, month = ref.year, ref.month
    for _ in range(3):
        try:
            t = datetime(year, month, day, hour, minute, tzinfo=timezone.utc)
            if t <= ref:
                return int(t.timestamp())
        except ValueError:
            pass
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    raise ValueError(f"no date fits day {day} before {ref.isoformat()}")


def parse(raw: str, ref_ts: int | None = None, ts: int | None = None) -> dict | None:
    """{"station", "ts", "layers": [(cover 0-1, base ft, "CB"|"TCU"|None)], "vis_m", "wx", "clear", "raw"}."""
    tokens = raw.replace("=", " ").split()
    if tokens and tokens[0] in ("METAR", "SPECI"):
        tokens = tokens[1:]
    if len(tokens) < 3:
        return None
    station = tokens[0]
    if not re.fullmatch(r"[A-Z][A-Z0-9]{3}", station):
        return None
    out = {"station": station, "ts": ts, "layers": [], "vis_m": None, "wx": [], "clear": False, "raw": raw.strip()}
    seen_wind = False
    for tok in tokens[1:]:
        if tok in _STOP:
            break
        m = _TIME.match(tok)
        if m and out["ts"] is None and ref_ts is not None:
            out["ts"] = obs_time(int(m.group(1)), int(m.group(2)), int(m.group(3)), ref_ts)
            continue
        if re.fullmatch(r"(\d{3}|VRB)\d{2,3}(G\d{2,3})?(KT|MPS)", tok):
            seen_wind = True
            continue
        if tok == "CAVOK":
            out.update(vis_m=10000, clear=True)
            continue
        if tok in ("NSC", "NCD", "SKC", "CLR"):
            out["clear"] = True
            continue
        m = _CLOUD.match(tok)
        if m:
            base = None if m.group(2) == "///" else int(m.group(2)) * 100
            if base is not None:
                out["layers"].append((COVER[m.group(1)], base, m.group(3) if m.group(3) in ("CB", "TCU") else None))
            continue
        if seen_wind and out["vis_m"] is None and re.fullmatch(r"\d{4}", tok):
            out["vis_m"] = int(tok)
            continue
        if seen_wind and out["vis_m"] is None and re.fullmatch(r"(P|M)?\d{1,2}SM", tok):
            out["vis_m"] = int(round(float(re.sub(r"\D", "", tok)) * 1609))
            continue
        if seen_wind and (_WX.match(tok) or _WX_BARE.match(tok)):
            out["wx"].append(tok)
    if out["layers"]:
        out["clear"] = False
    return out


FT = 0.3048


def features(m: dict, split_ft: int = 6500, site_elev_m: float = 0.0, airport_elev_m: float = 0.0) -> dict:
    """Cloud amounts as seen from the site, from one airport report.

    Layer bases are heights above the airport; they are turned into heights above sea level and compared with the
    site: layers more than 200 m below a mountain site are below the observer ('below') and block nothing; 'midhigh'
    is the largest amount of a layer at or above `split_ft` above the airport and at least 300 m above the site (high
    enough to stay lit after sunset); 'low' is the largest amount in between (at the observer's level, it can block the
    sun). METAR amounts follow the summation principle, so the largest amount at or above a height is the cover there.
    Airport fog only counts for sites near sea level; showers or rain in the vicinity (VC) do not count as rain."""
    below_m = site_elev_m - 200.0
    high_m = max(split_ft * FT + airport_elev_m, site_elev_m + 300.0)
    below = low = high = 0.0
    for cover, base_ft, _ in m["layers"]:
        base_m = base_ft * FT + airport_elev_m
        if base_m < below_m:
            below = max(below, cover)
        elif base_m < high_m:
            low = max(low, cover)
        else:
            high = max(high, cover)
    at_site = [t for t in m["wx"] if not t.startswith("VC")]
    wx = " ".join(at_site)
    precip = any(p in wx for p in PRECIP) or "TS" in wx
    fog = site_elev_m < 300 and ("FG" in wx or (m["vis_m"] is not None and m["vis_m"] < 1000))
    return {"low": round(low, 3), "midhigh": round(high, 3), "below": round(below, 3), "precip": precip, "fog": fog,
            "vis_m": m["vis_m"], "cb": any(kind == "CB" for _, _, kind in m["layers"])}


def _float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_iem_csv(text: str) -> list[dict]:
    """IEM asos.py with data=metar, tz=Etc/UTC, format=onlycomma: station,valid[,lon,lat,elevation],metar.
    The station position and elevation, when IEM includes them, ride along in each report ("meta")."""
    out = []
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        raw, valid = (row.get("metar") or "").strip(), (row.get("valid") or "").strip()
        if not raw or raw == "M" or not valid:
            continue
        try:
            ts = int(datetime.strptime(valid[:16], "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc).timestamp())
        except ValueError:
            continue
        m = parse(raw, ts=ts)
        if m:
            m["station"] = row.get("station") or m["station"]
            meta = {"lat": _float(row.get("lat")), "lon": _float(row.get("lon")),
                    "elev_m": _float(row.get("elevation") or row.get("elev"))}
            if any(v is not None for v in meta.values()):
                m["meta"] = meta
            out.append(m)
    return out


def _awc_time(item: dict) -> int | None:
    t = item.get("obsTime")
    if isinstance(t, (int, float)):
        return int(t)
    for key in ("obsTime", "reportTime", "receiptTime"):
        v = item.get(key)
        if isinstance(v, str) and v:
            try:
                return timeutil.parse_iso(v.replace("Z", "+00:00").replace(" ", "T"))
            except ValueError:
                continue
    return None


def parse_awc_json(payload) -> list[dict]:
    """aviationweather.gov /api/data/metar?format=json: a list of decoded reports; only the raw text and the
    observation time are read ("rawOb" and "obsTime", epoch seconds or ISO time; "reportTime" as a fallback)."""
    out = []
    for item in payload or []:
        if not isinstance(item, dict):
            continue
        raw, t = item.get("rawOb") or item.get("rawText"), _awc_time(item)
        if not raw or t is None:
            continue
        m = parse(raw, ts=t)
        if m:
            meta = {"lat": _float(item.get("lat")), "lon": _float(item.get("lon")), "elev_m": _float(item.get("elev"))}
            if any(v is not None for v in meta.values()):
                m["meta"] = meta
            out.append(m)
    return out


PAUSE_S = 6.0


def _iem(transport, station: str, start_ts: int, end_ts: int, attempts: int = 2) -> list[dict]:
    params = {"station": station, "data": "metar", "tz": "Etc/UTC", "format": "onlycomma", "latlon": "yes",
              "elev": "yes", "missing": "M", "trace": "T", "direct": "no",
              "sts": timeutil.to_utc(start_ts).strftime("%Y-%m-%dT%H:%M:00Z"),
              "ets": timeutil.to_utc(end_ts).strftime("%Y-%m-%dT%H:%M:00Z")}
    last: Exception | None = None
    for i in range(attempts):
        try:
            body, _ = transport.get_bytes(IEM_URL, params)
            text = body.decode("utf-8", errors="replace")
            if not text.lstrip().lower().startswith("station"):
                raise ValueError(f"unexpected IEM answer: {text[:80]!r}")
            return parse_iem_csv(text)
        except Exception as exc:  # IEM answers 503 when busy; one more try after a pause, only for that
            last = exc
            busy = any(code in str(exc) for code in ("HTTP 503", "HTTP 502", "HTTP 429")) or "HTTP" not in str(exc)
            if i + 1 < attempts and busy and not isinstance(exc, ValueError):
                # IEM limits requests per address; on 2026-11-28 a third quick request got 429 "Too many requests"
                getattr(transport, "sleep", time.sleep)(20 if "429" in str(exc) else 5)
            else:
                break
    raise last  # type: ignore[misc]


def fetch(transport, stations: list[str], start_ts: int, end_ts: int, now: int | None = None) -> tuple[list[dict], str]:
    """Reports for `stations` between start and end: IEM first (one request per station), then the AWC API for the
    stations IEM did not answer (recent reports only, at most 15 days back). Returns (reports, sources used)."""
    if not stations:
        return [], "none"
    out, used, failed = [], set(), []
    errors: list[str] = []
    for k, st in enumerate(stations):
        if k:
            getattr(transport, "sleep", time.sleep)(PAUSE_S)  # one station at a time, politely
        try:
            out.extend(_iem(transport, st, start_ts, end_ts))
            used.add("iem")
        except Exception as exc:
            failed.append(st)
            errors.append(f"{st}: {type(exc).__name__}: {str(exc)[:80]}")
    if failed:
        hours = int(((now or timeutil.now_ts()) - start_ts) / 3600) + 1
        if hours <= 360:
            try:
                got = parse_awc_json(transport.get_json(AWC_URL, {"ids": ",".join(failed), "format": "json",
                                                                  "hours": max(1, hours)}))
                out.extend(m for m in got if m["ts"] is not None and start_ts <= m["ts"] <= end_ts)
                used.add("awc")
                failed = [st for st in failed if not any(m["station"] == st for m in got)]
            except Exception as exc:
                errors.append(f"awc: {type(exc).__name__}: {str(exc)[:80]}")
        if failed and not out:
            raise RuntimeError("; ".join(errors)[:300])
    return out, "+".join(sorted(used)) or "none"
