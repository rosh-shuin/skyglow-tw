"""Observation labels (METAR, CWA station pairs), the 30-day history parser, and the summaries built on them.

Every METAR in these tests is a real report from the Iowa Environmental Mesonet archive, saved on 2026-11-28 in
tests/data/ (see tests/data/README.md for the exact queries). The station observations come from the real CWA
O-A0003-001 / O-A0001-001 answers stored in the project's backup of 2026-11-28. Only two things are written by hand,
and they are labelled where they are used: the nesting of the CWA 30-day history file (whose field names CWA
documents but whose answer needs the key) and the threshold checks of the cloud-sea rule."""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import pytest

from skyglow import db, publish, timeutil
from skyglow.ingest import cwa, metar
from skyglow.label import conditions
from skyglow.verify import backtest

DATA = Path(__file__).parent / "data"
MONTH = DATA / "iem_metar_2026-10-28_2026-11-28.csv"      # RCTP, RCSS, RCFN around sunset / sunrise
SPECIAL = DATA / "iem_metar_special_cases_2026.csv"         # CAVOK, fog, VV, TS/CB, BR, showers
AWC = DATA / "awc_metar_RCTP_2026-11-28.json"
# station position and elevation as IEM gives them (latlon=yes, elev=yes), from the special-case file
IEM_META = {r["station"]: (r["lon"], r["lat"], r["elevation"])
            for r in csv.DictReader(SPECIAL.open(encoding="utf-8"))}


def _ts(s: str) -> int:
    return timeutil.parse_iso(s)


def _real(prefix: str, path: Path = MONTH) -> dict:
    """The archived report whose text starts with `prefix` (e.g. 'RCTP 260830Z')."""
    for r in csv.DictReader(path.open(encoding="utf-8")):
        if r["metar"].startswith(prefix):
            ts = int(timeutil.parse_iso(r["valid"].replace(" ", "T") + "+00:00"))
            return metar.parse(r["metar"], ts=ts)
    raise AssertionError(f"{prefix} is not in {path.name}")


# ---------------------------------------------------------------- parsing (real reports)

def test_parser_reads_layers_visibility_and_stops_at_the_trend():
    m = _real("RCTP 131704Z", SPECIAL)  # 0800 FG BKN001 BKN002 OVC004 ... TEMPO 0600 FG
    assert m["station"] == "RCTP" and m["vis_m"] == 800
    assert [(round(c, 2), b) for c, b, _ in m["layers"]] == [(0.75, 100), (0.75, 200), (1.0, 400)]
    assert m["wx"] == ["FG"]  # the TEMPO group is a forecast, not the observation
    f = metar.features(m, airport_elev_m=33)
    assert f["fog"] and f["low"] == 1.0 and f["midhigh"] == 0.0
    vv = _real("RCTP 151330Z", SPECIAL)  # 0200 FG VV000
    assert vv["layers"] == [(1.0, 0, None)] and vv["vis_m"] == 200


def test_parser_weather_groups_from_real_reports():
    ts_cb = metar.features(_real("RCTP 312130Z", SPECIAL))  # VCTS -SHRA ... FEW014CB
    assert ts_cb["precip"] and ts_cb["cb"]
    assert metar.features(_real("RCSS 022102Z", SPECIAL))["precip"]  # TSRA
    assert metar.features(_real("RCTP 220603Z", SPECIAL))["precip"]  # -RA BR
    mist = metar.features(_real("RCSS 261339Z", SPECIAL))            # BR, 5000 m
    assert not mist["precip"] and not mist["fog"]
    vc = metar.features(_real("RCFN 292200Z"))                       # VCSH: showers in the vicinity only
    assert not vc["precip"]
    fog = _real("RCTP 151330Z", SPECIAL)
    assert metar.features(fog)["fog"] and not metar.features(fog, site_elev_m=1092)["fog"]
    for clear in ("RCTP 040030Z", "RCSS 142100Z", "RCFN 202200Z"):  # CAVOK
        m = _real(clear, SPECIAL)
        assert m["clear"] and m["vis_m"] == 10000 and metar.features(m)["midhigh"] == 0.0


def test_cloud_below_a_mountain_site_does_not_block_it():
    m = _real("RCTP 260830Z")  # FEW008 BKN012 BKN080 at Taoyuan, 2026-11-26 16:30
    sea_level = metar.features(m, site_elev_m=0, airport_elev_m=33)
    assert sea_level["low"] == 0.75 and conditions.fire_condition(sea_level, {})[0] == 0
    summit = metar.features(m, site_elev_m=1092, airport_elev_m=33)  # the BKN012 deck tops out below 1092 m
    assert summit["below"] == 0.75 and summit["low"] == 0.0 and summit["midhigh"] == 0.75
    assert conditions.fire_condition(summit, {}) == (1, 3)


def test_time_from_day_and_hour_rolls_back_a_month():
    ref = _ts("2026-12-01T08:00+08:00")
    assert timeutil.iso_local(metar.obs_time(30, 22, 0, ref)) == "2026-12-01T06:00+08:00"
    assert timeutil.iso_local(metar.obs_time(31, 9, 0, ref))[:10] == "2026-10-31"


def test_iem_csv_and_awc_json_as_the_services_return_them():
    rows = metar.parse_iem_csv(SPECIAL.read_text(encoding="utf-8"))
    assert len(rows) == 13 and rows[0]["ts"] == _ts("2026-01-04T08:30+08:00")
    assert rows[0]["meta"] == {"lat": 25.0777, "lon": 121.2328, "elev_m": 33.0}
    assert {r["station"]: r["meta"]["elev_m"] for r in rows} == {"RCTP": 33.0, "RCSS": 6.0, "RCFN": 41.09}
    month = metar.parse_iem_csv(MONTH.read_text(encoding="utf-8"))
    assert len(month) == 362 and all("meta" not in r for r in month)  # this query had latlon=no
    got = metar.parse_awc_json(json.loads(AWC.read_text(encoding="utf-8")))  # rawOb starts with "METAR "
    assert [g["ts"] for g in got] == [1795851000, 1795849200] and got[0]["station"] == "RCTP"
    assert got[0]["meta"]["elev_m"] == 33 and [round(c, 2) for c, _, _ in got[0]["layers"]] == [0.19, 0.75]


# ---------------------------------------------------------------- CWA history and station pairs

def test_history_parser_reads_nested_and_flat_layouts():
    # Nesting written by hand after the field names on CWA's C-B0024-001 page (the answer itself needs the key);
    # the values are the real 淡水 (466900) observation of 2026-11-28 11:10 from the backup.
    nested = {"cwaopendata": {"resources": {"resource": {"data": {"surfaceObs": {"location": [
        {"station": {"StationID": "466900", "StationName": "淡水"},
         "stationObsTimes": {"stationObsTime": [
             {"DateTime": "2026-11-28T11:00:00+08:00", "weatherElements": {"RelativeHumidity": "51", "AirTemperature": "23.1", "Precipitation": "0.0"}},
             {"DateTime": "2026-11-28T12:00:00+08:00", "weatherElements": {"RelativeHumidity": "X", "AirTemperature": "23.4"}}]}}]}}}}}}
    rows = cwa.parse_obs_history(nested, {"466900"})
    assert len(rows) == 1  # 'X' (instrument fault) leaves no humidity
    assert rows[0]["ts"] == _ts("2026-11-28T11:00+08:00") and rows[0]["data"]["rh"] == 51 and rows[0]["data"]["t"] == 23.1
    flat = {"records": [{"StationID": "466900", "StationName": "淡水", "DateTime": "2026-11-28 11:00:00",
                         "RelativeHumidity": 51, "Precipitation": "-99"},
                        {"StationID": "467490", "DateTime": "2026-11-28 11:00:00", "RelativeHumidity": 60}]}
    rows = cwa.parse_obs_history(flat, {"466900"})
    assert len(rows) == 1 and rows[0]["ts"] == _ts("2026-11-28T11:00+08:00") and rows[0]["data"]["precip"] is None


def test_staffed_pair_brackets_the_site():
    class Site:  # 大屯山主峰 as in config/sites.yaml
        lat, lon, elev_m = 25.17611, 121.52139, 1092.0

    # CWA station list: 鞍部 466910 (837.6 m), 竹子湖 466930 (607.1 m), 大屯山 C0AC40 (1079 m, from the backup)
    sts = [{"station_id": "466910", "name": "鞍部", "lat": 25.1826, "lon": 121.5297, "elev_m": 837.6},
           {"station_id": "466930", "name": "竹子湖", "lat": 25.1621, "lon": 121.5445, "elev_m": 607.1},
           {"station_id": "C0AC40", "name": "大屯山", "lat": 25.1755, "lon": 121.5225, "elev_m": 1079.0}]
    pair = cwa.staffed_pair(sts, Site)
    assert pair["up_m"]["station_id"] == "466910" and pair["down_m"]["station_id"] == "466930"
    assert cwa.staffed_pair(sts[:1], Site) == {}


def test_cloud_sea_rule_thresholds():
    # A check of the configured thresholds, not observations: down at down_rh_min, up at up_rh_max.
    cfg = {"down_rh_min": 96, "up_rh_max": 85}
    assert conditions.station_condition({"rh": 96}, {"rh": 85}, cfg) == (1, 1)
    assert conditions.station_condition({"rh": 95}, {"rh": 60}, cfg) == (0, 0)
    assert conditions.station_condition({"rh": 99}, {"rh": 86}, cfg) == (0, 0)
    assert conditions.station_condition({"rh": 99}, {"rh": 60, "precip": 0.5}, cfg) == (0, 0)
    assert conditions.station_condition({"rh": 80, "weather": "霧"}, {"rh": 60}, cfg) == (1, 2)


# ---------------------------------------------------------------- labelling (real archive replayed)

class ArchiveTransport:
    """Serves the saved IEM answers for the station and time range asked for, as IEM would (latlon=yes, elev=yes:
    the station's real position and elevation from the special-case query are added to each row)."""

    def __init__(self, path: Path | None = MONTH):
        self.rows = list(csv.DictReader(path.open(encoding="utf-8"))) if path else []
        self.calls: list[dict] = []

    def sleep(self, _s):
        return None

    def get_bytes(self, url, params=None):
        assert url == metar.IEM_URL
        self.calls.append(dict(params or {}))
        lo = _ts(params["sts"].replace("Z", "+00:00"))
        hi = _ts(params["ets"].replace("Z", "+00:00"))
        out = io.StringIO()
        w = csv.writer(out, lineterminator="\n")
        w.writerow(["station", "valid", "lon", "lat", "elevation", "metar"])
        for r in self.rows:
            t = _ts(r["valid"].replace(" ", "T") + "+00:00")
            if r["station"] == params["station"] and lo <= t <= hi:
                w.writerow([r["station"], r["valid"], *IEM_META[r["station"]], r["metar"]])
        return out.getvalue().encode(), "text/plain"

    def get_json(self, url, params):
        if url.endswith("TW__ASOS.geojson"):  # the airport table, recorded the same day (tests/data/recorded)
            return json.loads((DATA / "recorded" / "iem_TW__ASOS.geojson").read_text(encoding="utf-8"))
        raise AssertionError("AWC should not be needed when IEM answers")


def _fire_window(conn, site, key, ref):
    wid = f"{site}|FIRE_SS|{key}"
    conn.execute("""INSERT OR REPLACE INTO event_window(window_id, site_id, phenomenon, target_key, start_ts, end_ts, ref_ts,
        sun_az, created_at) VALUES (?,?,?,?,?,?,?,250,?)""", (wid, site, "FIRE_SS", key, ref - 1800, ref + 1800, ref, ref))
    return wid


def _prediction(conn, wid, site, ph, key, issue, score, origin="hindcast"):
    conn.execute("""INSERT OR REPLACE INTO prediction(issue_time, window_id, site_id, phenomenon, target_key, lead_h, score,
        spread, n_models, p_index, p, p_strong, p_source, peak_ts, peak_lo_ts, peak_hi_ts, light_edge_ts, confidence,
        data_age_h, physics_version, calib_version, origin) VALUES (?,?,?,?,?,8,?,5,3,?,NULL,NULL,'index',NULL,NULL,NULL,
        NULL,'medium',1,'physics-0','fire-index-0',?)""", (issue, wid, site, ph, key, score, score / 100.0, origin))


BALI, LAOMEI = "s25160_121433", "s25282_121539"   # 八里左岸 (3.8 m) and 老梅綠石槽 (66 m), sunset spots of the sheet


def _sunset(settings, sid: str, day: str) -> int:
    from datetime import date

    from skyglow.geo import sun

    site = settings.site(sid)
    return sun.sun_event(site.lat, site.lon, site.elev_m, date.fromisoformat(day), "sunset")


def test_metar_labels_for_past_sunsets(settings, conn):
    """八里左岸 and 老梅綠石槽 on 2026-11-12, from the real reports in the IEM archive. Both spots get Songshan (RCSS) first
    and Taoyuan (RCTP) second from the IEM airport table (distance and height difference). The two index values are
    test inputs placed in the lowest band, not forecasts."""
    now = _ts("2026-11-13T09:17+08:00")
    db.sync_sites(conn, settings.sites, now)
    bali = _fire_window(conn, BALI, "2026-11-12", _sunset(settings, BALI, "2026-11-12"))
    laomei = _fire_window(conn, LAOMEI, "2026-11-12", _sunset(settings, LAOMEI, "2026-11-12"))
    _prediction(conn, bali, BALI, "FIRE_SS", "2026-11-12", _ts("2026-11-12T09:17+08:00"), 12.8)
    _prediction(conn, laomei, LAOMEI, "FIRE_SS", "2026-11-12", _ts("2026-11-12T09:17+08:00"), 13.6)
    conn.commit()
    tr = ArchiveTransport()
    st = conditions.update(conn, settings, tr, now)
    assert st["metar"]["labeled"] == 2 and st["metar"]["source"] == "iem"
    assert sorted(c["station"] for c in tr.calls) == ["RCSS", "RCTP"]
    lab = {r["window_id"]: r for r in conn.execute("SELECT * FROM label WHERE source='obs_metar'")}
    # RCSS 0900Z: FEW020 BKN065. At these low spots the FEW020 deck counts as low cloud over the spot.
    for wid in (bali, laomei):
        assert lab[wid]["note"].startswith("RCSS 17:00：高雲 0.75、中低雲 0.19"), lab[wid]["note"]
        assert lab[wid]["occurred"] == 1 and lab[wid]["quality"] == pytest.approx(0.5)
    assert db.loads(db.get_meta(conn, "metar_stations"))["RCSS"]["elev_m"] == 6.0
    calls = len(tr.calls)
    conditions.update(conn, settings, tr, now + 600)  # labelled: nothing to fetch
    assert len(tr.calls) == calls
    # the labels feed the comparison of index bands, the calibration progress and the published history
    bins = backtest.condition_bins(conn, settings, now)
    fire = bins["families"]["FIRE"]["obs_metar"]
    assert fire["n"] == 2 and fire["occurred"] == 2
    assert fire["bins"][0]["n"] == 2 and fire["bins"][0]["occurred"] == 2 and fire["bins"][0]["ci"][1] == 1.0
    prog = backtest.calibration_progress(conn, settings)
    assert prog["FIRE"]["windows"] == 0 and prog["FIRE"]["excluded"] == ["obs_metar"]
    hist = publish.site_history(conn, settings, now)
    row = [x for x in hist[LAOMEI]["FIRE_SS"] if x["date"] == "2026-11-12"][0]
    assert round(row["score"], 1) == 13.6 and row["obs"]["occurred"] == 1 and row["obs"]["source"] == "obs_metar"


def test_airports_come_from_the_iem_table():
    """The recorded IEM table of 2026-11-28: eight stations; Chiayi (RCKU) stopped reporting in 2014 and is left out.
    A spot gets the active airports within 60 km whose height differs by at most 1,500 m."""
    from types import SimpleNamespace

    from skyglow.ingest import airports

    table = airports.parse_network(json.loads((DATA / "recorded" / "iem_TW__ASOS.geojson").read_text(encoding="utf-8")))
    ids = {a["id"] for a in table}
    assert "RCSS" in ids and "RCTP" in ids
    rcku = [a for a in table if a["id"] == "RCKU"]
    assert not rcku or rcku[0].get("active") is False
    # positions from config/spots.csv, elevations from the terrain tiles (tests/data/recorded/site_attrs_*.json)
    bali = SimpleNamespace(id=BALI, lat=25.16, lon=121.433, elev_m=3.8, phenomena=("FIRE_SS",))
    zhushan = SimpleNamespace(id="s23510_120803", lat=23.51, lon=120.803, elev_m=2199.7, phenomena=("FIRE_SR", "SEA"))
    use, why = airports.assign([bali, zhushan], table, 60, 1500)
    assert use[BALI] == ["RCSS", "RCTP"]
    assert "s23510_120803" not in use and why["s23510_120803"]


def test_unanswered_windows_are_not_fetched_every_hour(settings, conn):
    db.sync_sites(conn, settings.sites, _ts("2026-11-18T09:17+08:00"))
    _fire_window(conn, BALI, "2026-11-17", _ts("2026-11-17T17:05+08:00"))
    conn.commit()
    tr = ArchiveTransport(None)  # the archive answers, but with no reports
    now = _ts("2026-11-18T09:17+08:00")
    conditions.update(conn, settings, tr, now)
    first = len(tr.calls)
    assert first == 2  # RCSS and RCTP, one request each
    conditions.update(conn, settings, tr, now + 3600)
    assert len(tr.calls) == first
    conditions.update(conn, settings, tr, now + 4 * 3600)  # tried again after 3 h (16 h after the event)
    later = len(tr.calls)
    assert later > first
    conditions.update(conn, settings, tr, now + 30 * 3600)  # one more, past 36 h after the event
    conditions.update(conn, settings, tr, now + 40 * 3600)
    assert len(tr.calls) == later + 2


def test_station_pair_labels_from_real_observations(settings, conn):
    """The real 大屯山 / 文化大學 pair at 12:00 and 12:30 on 2026-11-28 (backup): 文化大學 54% under an overcast sky, so the lower
    station was not in cloud and the cloud-sea condition did not occur. The staffed pair is used when the automatic
    one has no observation."""
    now = _ts("2026-11-28T13:30+08:00")
    roles = {"up": {"id": "C0AC40", "name": "大屯山"}, "down": {"id": "A0A460", "name": "文化大學"},
             "up_m": {"id": "466910", "name": "鞍部"}, "down_m": {"id": "466930", "name": "竹子湖"}}
    db.set_meta(conn, "cwa_obs_status", db.dumps({"fetched_at": now, "sites": {"datun": roles}}))
    start = _ts("2026-11-28T12:00+08:00")
    assert (1795838400, 1795840200) == (start, start + 1800)  # the observation times in the backup
    conn.execute("""INSERT INTO event_window(window_id, site_id, phenomenon, target_key, start_ts, end_ts, ref_ts, sun_az,
        created_at) VALUES (?,?,?,?,?,?,?,NULL,?)""", ("datun|SEA|2026-11-28T12", "datun", "SEA", "2026-11-28T12",
                                                     start, start + 3600, start, start))
    for sid, ts, src, data in (("A0A460", 1795840200, "O-A0003-001", {"rh": 54.0, "t": 19.5, "weather": "陰"}),
                               ("C0AC40", 1795838400, "O-A0001-001", {"rh": 76.0, "t": 14.8, "weather": "多雲"})):
        conn.execute("INSERT INTO obs(station_id, ts, source, data) VALUES (?,?,?,?)", (sid, ts, src, json.dumps(data)))
    conn.commit()
    st = conditions.label_hourly(conn, settings, now, days=1)
    assert st["labeled"] == 1 and st["by_pair"] == {"A0A460/C0AC40": 1}
    lab = conn.execute("SELECT * FROM label WHERE source='obs_station'").fetchone()
    assert lab["occurred"] == 0 and lab["note"] == "下 文化大學 濕度 54%、陰；上 大屯山 濕度 76%、多雲"


def test_history_fetch_failure_is_reported_not_fatal(settings, conn, monkeypatch):
    from skyglow import pipeline

    monkeypatch.setenv("CWA_API_KEY", "CWA-TEST-KEY-0000")
    db.set_meta(conn, "cwa_obs_status", db.dumps({"sites": {"datun": {
        "up_m": {"id": "466910", "name": "鞍部"}, "down_m": {"id": "466930", "name": "竹子湖"}}}}))

    class Down:
        def get_json(self, url, params):
            raise RuntimeError(f"HTTP 404 for {url} with {params.get('Authorization')}")

    ctx = pipeline.Context(settings, conn, _ts("2026-11-28T12:00+08:00"), Down())
    st = pipeline.cwa_history(ctx)
    assert st["ok"] is False and "datastore" in st["error"] and "CWA-TEST-KEY-0000" not in st["error"]
    assert pipeline.cwa_history(ctx) is None  # tried today already

    class Up:  # the flat layout, with the station IDs asked for (structure check, see above)
        def get_json(self, url, params):
            return {"records": [{"StationID": "466910", "DateTime": "2026-11-28T11:00:00+08:00", "RelativeHumidity": "51"},
                                {"StationID": "466930", "DateTime": "2026-11-28T11:00:00+08:00", "RelativeHumidity": "54"}]}

    ctx = pipeline.Context(settings, conn, _ts("2026-11-29T12:30+08:00"), Up())
    st = pipeline.cwa_history(ctx)
    assert st["ok"] and st["rows"] == 2 and st["by_station"] == {"466910": 1, "466930": 1}
    assert conn.execute("SELECT COUNT(*) FROM obs WHERE source='C-B0024-001'").fetchone()[0] == 2


def test_hourly_run_with_airports_offline_still_publishes(settings):
    """Offline archives leave an error in the status and the pages; the forecast itself is unaffected."""
    from skyglow import pipeline, runner

    assert runner.run("hourly", pipeline.hourly) == 0
    m = json.loads((settings.dir("export") / "metrics.json").read_text(encoding="utf-8"))
    obs = m["observations"]
    assert set(obs) >= {"status", "history", "metar_stations", "condition_bins", "aux_eval", "calibration"}
    assert obs["calibration"]["FIRE"]["need_windows"] == settings.scoring["calibration"]["min_windows"]
    f = json.loads((settings.dir("export") / "FIRE_SS.json").read_text(encoding="utf-8"))
    assert {"regions", "accuracy", "last_run", "no_terrain"} <= set(f)
