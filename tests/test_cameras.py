from __future__ import annotations

import io
import json
import os
import random
import time

import pytest

from skyglow import cameras, db, maintenance, timeutil
from skyglow.ingest import cctv, frames
from skyglow.label import image_features, judges, review_sheet
from skyglow.verify import backtest

NS = "http://traffic.transportdata.tw/standard/traffic/schema/"
LIST_URL = "https://thbapp.thb.gov.tw/opendata/cctv/info/cctvs.xml"


def cctv_xml() -> bytes:
    def entry(cid, lat, lon, stream, snap_tag=None, snap=None, road="台14甲線", mile="31K+500"):
        snap_el = f"<{snap_tag}>{snap}</{snap_tag}>" if snap_tag else ""
        return (f"<CCTV><CCTVID>{cid}</CCTVID><SubAuthorityCode>THB-2R</SubAuthorityCode><LinkID>1</LinkID>"
                f"<VideoStreamURL>{stream}</VideoStreamURL>{snap_el}<LocationType>6</LocationType>"
                f"<PositionLon>{lon}</PositionLon><PositionLat>{lat}</PositionLat><RoadName>{road}</RoadName>"
                f"<RoadDirection>N</RoadDirection><LocationMile>{mile}</LocationMile></CCTV>")
    body = "".join([
        entry("CCTV-26-014A-031-001", 24.1372, 121.2766, "https://cctv-ss05.thb.gov.tw:443/T14A-31K+500",
              "VideoImageURL", "https://cctv-ss05.thb.gov.tw:443/T14A-31K+500/snapshot"),
        entry("CCTV-26-014A-032-001", 24.1400, 121.2790, "https://cctv-ss05.thb.gov.tw:443/T14A-32K+000",
              "SnapURL", "https://cctv-ss05.thb.gov.tw:443/T14A-32K+000/snapshot", mile="32K+000"),
        entry("CCTV-26-014A-041-001", 24.1800, 121.3200, "http://example.test/mjpeg?camera=7", mile="41K+600"),
        entry("CCTV-16-0150-012-001", 25.1600, 121.4300, "https://cctv-ss01.thb.gov.tw:443/T15-12K+200",
              "VideoImageURL", "https://cctv-ss01.thb.gov.tw:443/T15-12K+200/snapshot", road="台15線", mile="12K+200"),
    ])
    return (f'<?xml version="1.0" encoding="utf-8"?><CCTVList xmlns="{NS}"><UpdateTime>2026-11-19T08:00:00+08:00'
            f"</UpdateTime><CCTVs>{body}</CCTVs></CCTVList>").encode("utf-8")


def jpeg(kind: str, seed: int = 0, size=(320, 180)) -> bytes:
    from PIL import Image

    rnd = random.Random(seed)
    w, h = size
    im = Image.new("RGB", size)
    px = im.load()
    for y in range(h):
        for x in range(w):
            top = y < h * 0.5
            if kind == "clear":
                px[x, y] = (110, 160, 225) if top else tuple(min(255, max(0, c + rnd.randint(-60, 60))) for c in (70, 95, 60))
            elif kind == "sea":
                px[x, y] = (110, 160, 225) if top else tuple(min(255, max(0, c + rnd.randint(-4, 4))) for c in (240, 240, 242))
            elif kind == "fog":
                v = 200 + rnd.randint(-3, 3)
                px[x, y] = (v, v, v + 2)
            elif kind == "night":
                lit = (not top) and rnd.random() < 0.01
                px[x, y] = (250, 230, 170) if lit else (8, 8, 15)
            elif kind == "glaze":
                px[x, y] = (8, 8, 15) if top else (150 + rnd.randint(-5, 5), 110 + rnd.randint(-5, 5), 70)
            elif kind == "dark":
                px[x, y] = (5, 5, 5)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=90)
    return buf.getvalue()


class FakeWeb:
    def __init__(self):
        self.calls = []
        self.images = {}

    def __call__(self, url, timeout):
        self.calls.append(url)
        if url == LIST_URL:
            return "text/xml", [cctv_xml()], None
        if url.startswith("http://example.test/mjpeg"):
            frame = self.images.get(url, jpeg("clear"))
            stream = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n--frame\r\n"
            return "multipart/x-mixed-replace; boundary=frame", [stream[i:i + 700] for i in range(0, len(stream), 700)], None
        return "image/jpeg", [self.images.get(url, jpeg("clear"))], None


def test_parse_list_handles_namespaces_and_tag_variants():
    recs = cctv.parse_list(cctv_xml())
    assert [r["id"] for r in recs] == ["CCTV-26-014A-031-001", "CCTV-26-014A-032-001", "CCTV-26-014A-041-001",
                                       "CCTV-16-0150-012-001"]
    assert recs[0]["snapshot_url"].endswith("T14A-31K+500/snapshot")
    assert recs[1]["snapshot_url"].endswith("T14A-32K+000/snapshot")
    assert recs[2]["snapshot_url"] is None and recs[2]["stream_url"].startswith("http://example.test/mjpeg")
    assert recs[0]["road"] == "台14甲線" and recs[0]["mile"] == "31K+500"
    near = cctv.nearby(recs, 24.137212, 121.275711, 8)
    assert [r["id"] for r in near] == ["CCTV-26-014A-031-001", "CCTV-26-014A-032-001", "CCTV-26-014A-041-001"]
    assert near[0]["distance_km"] < 0.1


def test_fetch_image_reads_snapshot_and_mjpeg():
    web = FakeWeb()
    web.images["https://x/snap"] = jpeg("sea")
    assert cctv.image_kind(cctv.fetch_image("https://x/snap", 5, web)) == "jpg"
    data = cctv.fetch_image("http://example.test/mjpeg?camera=7", 5, web)
    from PIL import Image
    with Image.open(io.BytesIO(data)) as im:
        assert im.size == (320, 180)
    with pytest.raises(ValueError):
        cctv.fetch_image("https://x/page", 5, lambda u, t: ("text/html", [b"<html>no</html>"], None))


def test_youtube_streams_are_refused(settings):
    for url in ("https://www.youtube.com/watch?v=di-4DCblWq4", "https://youtu.be/di-4DCblWq4",
                "https://m.youtube.com/live/abc"):
        with pytest.raises(ValueError):
            cameras.resolve(settings, {"id": "x", "capture": "ffmpeg", "stream": url})
    assert cameras.resolve(settings, {"id": "x", "capture": "ffmpeg", "stream": "rtsp://192.168.1.20/live"}) == \
        ("ffmpeg", "rtsp://192.168.1.20/live")
    with pytest.raises(RuntimeError):
        cameras.resolve(settings, {"id": "x", "capture": "ytdlp", "stream": "https://www.youtube.com/watch?v=x"})


def test_newest_in_folder(tmp_path):
    old, new = tmp_path / "a.jpg", tmp_path / "b.jpg"
    old.write_bytes(jpeg("dark"))
    new.write_bytes(jpeg("clear"))
    now = time.time()
    os.utime(old, (now - 900, now - 900))
    os.utime(new, (now - 60, now - 60))
    assert cctv.newest_in_folder(tmp_path, now, 300) == new
    assert cctv.newest_in_folder(tmp_path, now + 1000, 300) is None


def test_discover_approve_and_capture(settings, conn):
    web = FakeWeb()
    web.images["https://cctv-ss05.thb.gov.tw:443/T14A-32K+000/snapshot"] = jpeg("dark")
    now = timeutil.parse_iso("2026-11-19T10:00:00+08:00")
    out = cameras.discover(settings, ["wuling"], None, 8, 12, web, now, sleep_s=0)
    assert out["candidates"] == 3 and out["with_image"] == 3
    rows = list(__import__("csv").DictReader(open(out["csv"], encoding="utf-8-sig")))
    first = rows[0]
    assert first["cctv_id"] == "CCTV-26-014A-031-001" and float(first["sky_score"]) > 0.3
    assert "SEA" in first["suggested_use"] and "FIRE_SR" in first["suggested_use"]
    dark = next(r for r in rows if r["cctv_id"] == "CCTV-26-014A-032-001")
    assert float(dark["sky_score"]) < 0.1 and dark["suggested_use"] == "" and "全黑" in dark["hint"]
    cand = json.loads(open(out["json"], encoding="utf-8").read())["candidates"]
    c0 = next(c for c in cand if c["cctv_id"] == first["cctv_id"])
    assert c0["side"] in cameras.COMPASS and 0 <= c0["bearing_deg"] < 360 and c0["width"] > 0 and c0["bytes"] > 0
    # a site with no camera inside the radius still gets the closest few, with their distance
    far = cameras.discover(settings, ["wuling"], None, 0.1, 12, web, now, sleep_s=0)
    assert far["candidates"] == 3
    page = open(out["html"], encoding="utf-8").read()
    assert "python -m skyglow.cameras approve" in page and "CCTV-26-014A-041-001" in page
    assert 'value="GLAZE"' not in page  # 武嶺沒有設定琉璃光，不提供這個選項
    assert os.path.exists(out["sheet"])

    cam = cameras.approve(settings, "CCTV-26-014A-041-001", "wuling", ["SEA"], opener=web)
    assert cam["capture"] == "thb" and cam["distance_km"] > 5
    ids = [c["id"] for c in cameras.load_all(settings)]
    assert "CCTV-26-014A-041-001" in ids and "wuling_pavilion" in ids
    with pytest.raises(ValueError):
        cameras.approve(settings, "CCTV-NOPE", "wuling", ["SEA"], opener=web)
    assert cameras.resolve(settings, cameras.load_all(settings)[-1], web) == ("mjpeg", "http://example.test/mjpeg?camera=7")

    from skyglow import windows as winmod
    wins = winmod.build(settings.active_sites, now, 24, settings.scoring)
    winmod.save(conn, wins, now)
    entries = frames.plan_entries(wins, cameras.load_all(settings), settings.scoring["fire"], settings)
    frames.write_plan(settings.home, entries, now)
    sea_now = [e for e in entries if e["phenomenon"] == "SEA" and e["start_ts"] <= now + 1800 <= e["end_ts"]]
    assert {e["camera_id"] for e in sea_now} == {"wuling_pavilion", "CCTV-26-014A-041-001"}
    t = now + 1800
    assert frames.capture_due(settings, conn, t, web) == 2
    assert frames.capture_due(settings, conn, t + 60, web) == 0
    assert frames.capture_due(settings, conn, t + 600, web) == 2
    rows = conn.execute("SELECT * FROM frame WHERE ok=1").fetchall()
    assert len(rows) == 4 and all(r["phenomenon"] == "SEA" for r in rows)
    f = db.loads(rows[0]["features"])
    assert {"sky", "ground", "global"} <= set(f) and f["ground"]["edge"] > 0
    from skyglow import publish
    st = publish.camera_status(conn, settings, t + 600)
    by = {c["id"]: c for c in st["cameras"]}
    assert by["wuling_pavilion"]["ok_24h"] == 2 and by["wuling_pavilion"]["errors_24h"] == 0
    assert by["wuling_pavilion"]["last_ok"].startswith("2026-11-19T10:40")
    assert not any(c["active"] for c in st["cameras"] if c["capture"] == "none")
    assert "path" not in json.dumps(st)
    assert cameras.remove(settings, "CCTV-26-014A-041-001")
    assert cameras.refresh(settings, web)["missing"] == []


def _window(conn, site, phen, key, start, end, ref=None):
    wid = f"{site}|{phen}|{key}"
    conn.execute("""INSERT OR REPLACE INTO event_window(window_id, site_id, phenomenon, target_key, start_ts, end_ts,
                 ref_ts, sun_az, created_at) VALUES (?,?,?,?,?,?,?,NULL,?)""",
                 (wid, site, phen, key, start, end, ref or start, start))
    return wid


def _frames(conn, tmp, cam, wid, phen, kind, times, seed=0):
    for i, ts in enumerate(times):
        p = tmp / f"{cam}_{wid.replace('|', '_')}_{i}.jpg"
        p.write_bytes(jpeg(kind, seed + i))
        frames.store(conn, {"id": cam}, [{"window_id": wid, "phenomenon": phen}], ts, p)


def _day(date: str, hh: int, mm: int = 0) -> int:
    return timeutil.parse_iso(f"{date}T{hh:02d}:{mm:02d}:00+08:00")


@pytest.fixture
def camera_history(conn, tmp_path):
    cam = "cam_a"
    for d in range(1, 9):
        date = f"2026-11-{d:02d}"
        wid = _window(conn, "wuling", "SEA", f"{date}T08", _day(date, 8), _day(date, 9))
        _frames(conn, tmp_path, cam, wid, "SEA", "clear", [_day(date, 8, m) for m in (0, 15, 30, 45)], seed=d * 10)
        nid = _window(conn, "wuling", "GLAZE", f"{date}T22", _day(date, 22), _day(date, 23))
        _frames(conn, tmp_path, cam, nid, "GLAZE", "night", [_day(date, 22, m) for m in (0, 15, 30, 45)], seed=d * 10)
    conn.commit()
    return cam


def test_rule_judges_sea_fog_and_glaze(settings, conn, tmp_path, camera_history):
    cam = camera_history
    sea = _window(conn, "wuling", "SEA", "2026-11-10T07", _day("2026-11-10", 7), _day("2026-11-10", 8))
    _frames(conn, tmp_path, cam, sea, "SEA", "sea", [_day("2026-11-10", 7, m) for m in (0, 15, 30, 45)])
    fog = _window(conn, "wuling", "SEA", "2026-11-10T09", _day("2026-11-10", 9), _day("2026-11-10", 10))
    _frames(conn, tmp_path, cam, fog, "SEA", "fog", [_day("2026-11-10", 9, m) for m in (0, 15, 30, 45)])
    glz = _window(conn, "wuling", "GLAZE", "2026-11-10T21", _day("2026-11-10", 21), _day("2026-11-10", 22))
    _frames(conn, tmp_path, cam, glz, "GLAZE", "glaze", [_day("2026-11-10", 21, m) for m in (0, 15, 30, 45)])
    conn.commit()
    now = _day("2026-11-10", 23)
    n = judges.label_windows(conn, settings, now, days=1)
    assert n >= 3
    lab = {r["window_id"]: r for r in conn.execute("SELECT * FROM label WHERE source LIKE 'webcam%'")}
    assert lab[sea]["source"] == "webcam_sea" and lab[sea]["occurred"] == 1 and lab[sea]["annotator"] == f"rule:{cam}"
    assert lab[fog]["occurred"] == 0
    assert lab[glz]["source"] == "webcam_glaze" and lab[glz]["occurred"] == 1
    assert lab[sea]["quality"] == pytest.approx(0.3)
    allowed, ag = backtest.allowed_sources(conn, settings.scoring["calibration"])
    assert [x for x in allowed if x.startswith("webcam")] == [] and ag["by_source"]["webcam_sea"]["n"] == 0


def test_judges_learn_from_spot_checks_and_unlock(settings, conn, tmp_path, camera_history):
    cam = camera_history
    for d in range(10, 34):
        date = f"2026-12-{d - 9:02d}"
        kind = "sea" if d % 2 else "clear"
        wid = _window(conn, "wuling", "SEA", f"{date}T07", _day(date, 7), _day(date, 8))
        _frames(conn, tmp_path, cam, wid, "SEA", kind, [_day(date, 7, m) for m in (0, 20, 40)], seed=d)
        conn.execute("""INSERT INTO label(window_id, source, site_id, phenomenon, target_key, occurred, grade, quality,
                     positive_only, annotator, created_at) VALUES (?,?,?,?,?,?,?,1.0,0,'me',?)""",
                     (wid, "report", "wuling", "SEA", f"{date}T07", int(kind == "sea"), int(kind == "sea"), _day(date, 9)))
    conn.commit()
    now = _day("2026-12-25", 12)
    summary = judges.fit_all(conn, settings, now)
    s = summary["SEA"][cam]
    assert s["n"] == 24 and s["status"] == "learned" and s["cv_acc"] >= 0.85
    judges.label_windows(conn, settings, now, days=40)
    lab = conn.execute("SELECT * FROM label WHERE source='webcam_sea' AND annotator LIKE 'learned:%'").fetchall()
    assert len(lab) >= 24
    allowed, ag = backtest.allowed_sources(conn, settings.scoring["calibration"])
    assert "webcam_sea" in allowed and ag["by_source"]["webcam_sea"]["rate"] >= 0.85
    assert "webcam_glaze" not in allowed
    page = review_sheet.build(conn, settings, now, days=40)
    assert page.exists() and "產生 reports.csv 列" in page.read_text(encoding="utf-8")


def test_trust_switch_and_too_few_checks(settings, conn):
    cfg = dict(settings.scoring["calibration"])
    assert backtest.allowed_sources(conn, cfg)[0] == ["report", "obs_station", "obs_metar"]
    cfg["trust_unvalidated_judges"] = True
    assert backtest.allowed_sources(conn, cfg)[0] == ["report", "webcam", "webcam_sea", "webcam_glaze", "obs_station",
                                                      "obs_metar"]
    cfg["observation_labels"] = False
    assert "obs_metar" not in backtest.allowed_sources(conn, cfg)[0]
    cfg = dict(settings.scoring["calibration"])
    assert "obs_metar" not in backtest.calibration_sources(conn, cfg, "FIRE")
    assert "obs_station" in backtest.calibration_sources(conn, cfg, "SEA")


def test_feature_definitions_match_legacy_fire_stats(tmp_path):
    from skyglow.label import fire_color

    p = tmp_path / "x.jpg"
    p.write_bytes(jpeg("glaze", 3))
    a = fire_color.frame_stats(p, (0.0, 0.0, 1.0, 0.45))
    b = image_features.frame_features(p, (0.0, 0.0, 1.0, 0.45))
    for k in ("colorfulness", "warm_ratio", "mean_v"):
        assert a[k] == pytest.approx(b[k], rel=1e-9)


def test_retention_thins_unchecked_windows_only(settings, conn, tmp_path):
    now = _day("2026-12-31", 12)
    old = _day("2026-11-01", 7)
    w1 = _window(conn, "wuling", "SEA", "2026-11-01T07", old, old + 3600)
    _frames(conn, tmp_path, "cam_b", w1, "SEA", "clear", [old + 300 * i for i in range(6)])
    w2 = _window(conn, "wuling", "SEA", "2026-11-01T08", old + 3600, old + 7200)
    _frames(conn, tmp_path, "cam_b", w2, "SEA", "clear", [old + 3600 + 300 * i for i in range(6)])
    conn.execute("""INSERT INTO label(window_id, source, site_id, phenomenon, target_key, occurred, quality,
                 positive_only, created_at) VALUES (?,'report','wuling','SEA','2026-11-01T08',0,1.0,0,?)""", (w2, now))
    conn.commit()
    res = maintenance.prune(conn, settings, now)
    assert res["frames"] == 3
    left = {r["window_id"]: r["n"] for r in conn.execute("SELECT window_id, COUNT(*) AS n FROM frame GROUP BY window_id")}
    assert left == {w1: 3, w2: 6}
    assert sum(1 for p in tmp_path.glob("cam_b_*")) == 9


def test_bearing_and_compass():
    assert cameras.compass(cameras.bearing_deg(25.0, 121.0, 25.1, 121.0)) == "北"
    assert cameras.compass(cameras.bearing_deg(25.0, 121.0, 25.0, 121.1)) == "東"
    assert cameras.compass(cameras.bearing_deg(25.0, 121.0, 24.9, 120.9)) == "西南"



def test_hand_checked_shortlist_is_published(settings):
    """config/camera_shortlist.yaml (the views opened on 2026-11-28) reaches the ops page with approval state."""
    from skyglow import publish

    sl = publish.camera_shortlist(settings)
    cams = sl["cameras"]
    assert sl["checked_at"] == "2026-11-28 16:05" and len(cams) == 19
    by_id = {c["id"]: c for c in cams}
    assert by_id["CCTV-12-0610-002-001"]["verdict"] == "推薦" and by_id["CCTV-12-0610-002-001"]["use"] == ["FIRE_SS"]
    assert by_id["CCTV-26-014A-031-001"]["approved"] is True  # the 武嶺亭 camera configured in cameras.yaml
    assert by_id["dY2cRNr5Buw"]["kind"] == "stream" and by_id["dY2cRNr5Buw"]["url"].startswith("https://www.youtube.com/")
    # no cached highway list in a fresh home: no snapshot links are made up
    assert all(c.get("snapshot_url") is None and c.get("in_list") is None for c in cams if c["kind"] == "thb")
    sites = {s.id for s in settings.sites}
    assert {c["site_id"] for c in cams} <= sites
