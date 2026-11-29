"""Inputs that come from public data, checked on the real recordings of 2026-11-28 (tests/data/recorded): the spots
sheet, terrain tiles, the Black Marble image, CWA's 30-day history, plus the bookkeeping that keeps fetching cheap."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pytest

from recorded import REC, RecordedTransport, load
from skyglow import backfill, db, maintenance, settings as settings_mod, terrain, timeutil, windows as winmod
from skyglow.geo import sun
from skyglow.ingest import cwa

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------- the sheet

def test_spots_sheet_is_read_verbatim():
    rows = settings_mod.read_spots(ROOT / "config" / "spots.csv")
    assert len(rows) == 160
    count = {}
    for e, _, _ in rows:
        count[(e.phenomenon, e.region)] = count.get((e.phenomenon, e.region), 0) + 1
    assert {p for p, _ in count} == {"FIRE_SR", "FIRE_SS", "SEA", "GLAZE"}
    assert {r for _, r in count} == {"北部", "中部", "南部", "東部"}
    assert sum(count.values()) == 160
    sites = settings_mod.build_sites(rows, None)
    assert len(sites) == 96 and len({s.id for s in sites}) == 96
    # 頂石棹 and 阿里山石棹周邊 lie 40 m apart: one place, both rows kept
    ding = next(s for s in sites if s.id == "s23478_120701")
    assert (ding.name, ding.lat, ding.lon) == ("頂石棹", 23.47826, 120.70133)
    assert sorted((e.phenomenon, e.rank, e.name) for e in ding.entries if e.phenomenon == "GLAZE") == \
        [("GLAZE", 3, "頂石棹"), ("GLAZE", 8, "阿里山石棹周邊")]
    assert all(s.elev_m is None and not s.active for s in sites)   # nothing typed in: attributes come from data
    # ids are those the stored attributes and history use (金龍山 sits on a rounding edge: 120.90654)
    assert {s.id for s in sites} == set(load("site_attrs_2026-11-28.json")["sites"])
    assert "s23904_120906" in {s.id for s in sites}


def test_recorded_attributes_were_made_for_this_sheet():
    body = load("site_attrs_2026-11-28.json")
    assert body["spots_hash"] == settings_mod.file_hash(ROOT / "config" / "spots.csv")
    assert len(body["sites"]) == 96 and body["errors"] == {}
    assert body["sources"]["light"]["layer"] == "VIIRS_Black_Marble" and body["sources"]["tiles_fetched"] > 100
    a = body["sites"]
    assert a["s24137_121275"]["elev_m"] == 3258.0 and a["s24137_121275"]["type"] == "mountain"   # 合歡山武嶺
    assert a["s25183_121415"]["type"] == "coast" and a["s25183_121415"]["coast_km"] == 0.5        # 淡水漁人碼頭
    assert a["s25177_121521"]["light_index"] > a["s24137_121275"]["light_index"]                 # 大屯山 vs 武嶺
    assert all(len(x["horizon"]) == 72 for x in a.values())


# ---------------------------------------------------------------- terrain tiles

def _tiles(z=12):
    t = RecordedTransport()
    return terrain.Tiles(terrain.getter(t), z)


def test_terrarium_decoding_on_recorded_tiles():
    tiles = _tiles()
    datun = float(tiles.elev(np.array([25.1768]), np.array([121.5212]), bilinear=True)[0])
    assert datun == pytest.approx(1069.2, abs=0.05)              # what the runner computed for 大屯山
    tamsui = float(tiles.elev(np.array([25.183]), np.array([121.415]), bilinear=True)[0])
    assert tamsui == pytest.approx(3.6, abs=0.05)
    # open sea north of 淡水 is stored as 0 m in these zoom-12 tiles; only pixels next to the shore go below 0
    sea = float(tiles.elev(np.array([25.30]), np.array([121.40]))[0])
    assert sea == 0.0
    raw = terrain.decode_terrarium((REC / "terrarium_12_3430_1751.png").read_bytes())
    assert raw.shape == (256, 256) and raw.max() > 1000          # 大屯山 / 七星山 lie in this tile


def test_horizon_and_coast_on_recorded_tiles():
    tiles = _tiles()
    h = terrain.horizon_profile(tiles, 25.1768, 121.5212, 1069.2, 5.0, max_km=1.2)
    assert len(h) == 72 and max(h) < 5.0                        # near the summit: little above it within 1.2 km
    # 0.25 km on these zoom-12 tiles; the production run reads zoom 10 (coarser) and got 0.5 km
    assert terrain.coast_distance_km(tiles, 25.183, 121.415, max_km=1.5) == pytest.approx(0.25)
    with pytest.raises(RuntimeError, match="not recorded"):      # outside the recorded tiles: an error, not a guess
        tiles.elev(np.array([23.5]), np.array([120.8]))


def test_city_light_from_the_recorded_black_marble_image(monkeypatch):
    monkeypatch.setattr(terrain, "LIGHT_BBOX", (24.9, 121.3, 25.3, 121.7))    # the recorded 100 x 100 px request
    lum = terrain.light_image(terrain.getter(RecordedTransport()))
    assert lum.shape == (100, 100)
    row = lambda lat: int((25.3 - lat) / terrain.LIGHT_PX_DEG)                 # noqa: E731
    col = lambda lon: int((lon - 121.3) / terrain.LIGHT_PX_DEG)                # noqa: E731
    assert lum[row(25.047), col(121.517)] > 100                 # Taipei Main Station
    assert lum[row(25.29), col(121.32)] < 5                     # sea north-west of the coast
    ref = terrain.light_reference(lum)
    assert ref > 0
    idx = terrain.light_index(lum, _tiles(), 25.1768, 121.5212, 1069.2, ref, r_km=1.2)
    assert 0.0 <= idx <= 1.0


# ---------------------------------------------------------------- CWA 30-day history

def test_cwa_history_request_asks_for_thirty_days_and_parses_the_real_answer():
    t = RecordedTransport()
    now = timeutil.parse_iso("2026-11-28T12:00:00+08:00")
    payloads, url, errors = cwa.fetch_obs_history(t.get_json, "CWA-TEST", ["466910"], now)
    assert errors == [] and len(payloads) == 1 and "C-B0024-001" in url
    params = t.calls[-1][1]
    assert params["StationID"] == "466910" and params["timeFrom"].startswith("2026-10-29")
    rows = cwa.parse_obs_history(payloads[0], {"466910"})
    assert len(rows) == 699
    ts = sorted(r["ts"] for r in rows)
    assert timeutil.iso_local(ts[0]).startswith("2026-10-29T22:00") and timeutil.iso_local(ts[-1]).startswith("2026-11-28T00:00")
    assert all(r["station_id"] == "466910" for r in rows)
    assert sum(r["data"]["rh"] is not None for r in rows) > 650


# ---------------------------------------------------------------- windows and bookkeeping

def test_cloud_sea_windows_are_the_hours_around_sunrise(settings):
    site = settings.site("s25177_121521")                       # 大屯山, 1,069 m
    now = timeutil.parse_iso("2026-11-28T09:17:00+08:00")
    wins = [w for w in winmod.build([site], now, 48, settings.scoring) if w.phenomenon == "SEA"]
    rise = sun.sun_event(site.lat, site.lon, site.elev_m, date(2026, 11, 29), "sunrise")
    day = [w for w in wins if w.target_key.startswith("2026-11-29")]
    assert day and min(w.start_ts for w in day) <= rise - 3600 < min(w.start_ts for w in day) + 3600
    assert max(w.end_ts for w in day) >= rise + 2 * 3600 > max(w.start_ts for w in day)
    assert all(w.end_ts - w.start_ts == 3600 for w in wins)


def test_old_forecasts_are_thinned_to_what_verification_uses(settings, conn):
    start = timeutil.parse_iso("2026-11-20T17:00:00+08:00")
    conn.execute("""INSERT INTO event_window(window_id, site_id, phenomenon, target_key, start_ts, end_ts, ref_ts, sun_az,
        created_at) VALUES ('w','s25183_121415','FIRE_SS','2026-11-20',?,?,?,245,?)""", (start, start + 3600, start, start))
    for h in range(30, 0, -1):                                  # hourly forecasts from 30 h to 1 h ahead
        issue = start - h * 3600
        conn.execute("""INSERT INTO prediction(issue_time, window_id, site_id, phenomenon, target_key, lead_h, score,
            spread, n_models, p_index, p_source, confidence, physics_version, calib_version, origin)
            VALUES (?,?,?,?,?,?,50,5,3,0.5,'index','medium','physics-0','fire-index-0','live')""",
                     (issue, "w", "s25183_121415", "FIRE_SS", "2026-11-20", h))
        conn.execute("""INSERT INTO feature_snapshot(issue_time, window_id, model, score, components, features)
            VALUES (?,?,?,?,?,?)""", (issue, "w", "m", 50.0, "{}", "{}"))
    conn.commit()
    res = maintenance.thin_predictions(conn, start + 3 * 86400)
    kept = sorted(r[0] for r in conn.execute("SELECT lead_h FROM prediction WHERE window_id='w'"))
    assert kept == [1, 6, 12, 24] and res["predictions"] == 26
    assert [r[0] for r in conn.execute("SELECT issue_time FROM feature_snapshot")] == [start - 3600]


def test_replayed_days_are_not_fetched_again(settings, conn):
    now = timeutil.parse_iso("2026-11-28T09:17:00+08:00")
    todo = backfill.pending_days(conn, settings, now)
    assert len(todo) == 90 and todo[0] == date(2026, 11, 27)   # hindcast.default_days
    backfill.remember(conn, now, {"date": "2026-11-27", "predictions": 0}, 30)           # done, nothing to score
    backfill.remember(conn, now, {"date": "2026-11-26", "error": "HTTP 400"}, 30)        # failed
    conn.commit()
    left = backfill.pending_days(conn, settings, now + 3600)
    assert date(2026, 11, 27) not in left and date(2026, 11, 26) not in left
    assert date(2026, 11, 26) in backfill.pending_days(conn, settings, now + 7 * 3600)  # retried after 6 h
    for _ in range(2):
        backfill.remember(conn, now, {"date": "2026-11-26", "error": "HTTP 400"}, 30)
    assert date(2026, 11, 26) not in backfill.pending_days(conn, settings, now + 30 * 3600)  # at most three tries
    assert db.loads(db.get_meta(conn, "replay_tried"))["2026-11-26"]["tries"] == 3


def test_other_spots_forecasts_do_not_mark_a_day_replayed(settings, conn):
    """2026-11-29: the old five spots' replay (hindcasts of 10-29..11-19) made those days count as done for the new
    spots, so only 8 of 30 days were left to replay."""
    now = timeutil.parse_iso("2026-11-28T09:17:00+08:00")
    issue = timeutil.local_datetime_ts("2026-11-20", settings.models["hindcast"]["issue_local"])
    conn.execute("""INSERT INTO prediction(issue_time, window_id, site_id, phenomenon, target_key, lead_h, score, spread,
        n_models, p_index, p_source, confidence, physics_version, calib_version, origin)
        VALUES (?,'old|FIRE_SS|2026-11-20','bali_ferry','FIRE_SS','2026-11-20',8,40,5,3,0.4,'index','medium',
        'physics-0','fire-index-0','hindcast')""", (issue,))
    conn.commit()
    new = {"s25183_121415", "s25160_121433"}
    assert date(2026, 11, 20) in backfill.pending_days(conn, settings, now, new)
    assert date(2026, 11, 20) not in backfill.pending_days(conn, settings, now, {"bali_ferry"})
