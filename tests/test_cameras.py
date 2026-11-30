from __future__ import annotations

import io
import json
import random
import time
from pathlib import Path

import pytest

from skyglow import cameras, db, maintenance, timeutil
from skyglow.ingest import cctv, frames, inbox
from skyglow.label import image_features, judges, review_sheet
from skyglow.verify import backtest

NS = "http://traffic.transportdata.tw/standard/traffic/schema/"
LIST_URL = "https://thbapp.thb.gov.tw/opendata/cctv/info/cctvs.xml"


REAL_LIST = Path(__file__).parent / "data" / "recorded" / "thb_cctvs_subset.xml"
WULING, KUNYANG = "s24137_121275", "s24140_121275"   # 合歡山武嶺 (日出雲海), 合歡山昆陽 (日出雲海, 琉璃光)


def real_xml() -> bytes:
    """29 entries of the real THB list of 2026-11-27 (everything within 8 km of 武嶺, plus every camera configured or
    approved elsewhere), unchanged."""
    return REAL_LIST.read_bytes()


def variant_xml() -> bytes:
    """Format variants the parser accepts (SnapURL instead of VideoImageURL, no snapshot at all). The entries are
    written for this parser test only; every other test reads the real list."""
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
    """The THB list as recorded; camera images are generated (real camera images are never stored in the repository,
    see tests/recorded.py), so only the image-handling code is tested with them."""

    def __init__(self):
        self.calls = []
        self.images = {}

    def __call__(self, url, timeout):
        self.calls.append(url)
        if url == LIST_URL:
            return "text/xml", [real_xml()], None
        if url.startswith("http://example.test/mjpeg"):
            frame = self.images.get(url, jpeg("clear"))
            stream = b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame + b"\r\n--frame\r\n"
            return "multipart/x-mixed-replace; boundary=frame", [stream[i:i + 700] for i in range(0, len(stream), 700)], None
        return "image/jpeg", [self.images.get(url, jpeg("clear"))], None


def test_parse_list_handles_namespaces_and_tag_variants():
    recs = cctv.parse_list(variant_xml())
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


def test_only_highway_snapshots_are_captured(settings):
    """公路局 snapshots are the only automatic source: a YouTube live stream (capture: none) is a link, never grabbed."""
    for cam in ({"id": "x", "capture": "none", "stream": "https://www.youtube.com/watch?v=di-4DCblWq4"},
                {"id": "x", "capture": "ffmpeg", "stream": "https://youtu.be/di-4DCblWq4"},
                {"id": "x", "capture": "ytdlp", "stream": "https://www.youtube.com/watch?v=x"}):
        with pytest.raises(RuntimeError):
            cameras.grab_bytes(settings, cam, time.time(), lambda u, t: pytest.fail("nothing may be fetched"))


def test_real_list_parses_and_finds_the_hehuan_cameras():
    recs = cctv.parse_list(real_xml())
    assert len(recs) == 29 and all(r["snapshot_url"] and r["snapshot_url"].endswith("/snapshot") for r in recs)
    near = cctv.nearby(recs, 24.137, 121.275, 1.2)
    assert [r["id"] for r in near] == ["CCTV-26-014A-031-001", "CCTV-26-014A-032-003", "CCTV-26-014A-032-001",
                                       "CCTV-26-014A-032-002"]
    assert near[0]["road"] == "台14甲線" and near[0]["distance_km"] < 0.2


@pytest.fixture
def hehuan(bare_settings):
    """Settings in which the 合歡山 spots carry their recorded terrain attributes as well (武嶺 3,258 m)."""
    from recorded import NORTH_TIP, write_site_attrs
    from skyglow import settings as settings_mod

    write_site_attrs(bare_settings, ids=NORTH_TIP + (WULING, KUNYANG))
    s = settings_mod.load()
    c = db.connect(s.db_path)
    yield s, c
    c.close()


def test_discover_approve_and_capture(hehuan):
    settings, conn = hehuan
    web = FakeWeb()
    snap = {r["id"]: r["snapshot_url"] for r in cctv.parse_list(real_xml())}
    web.images[snap["CCTV-26-014A-032-001"]] = jpeg("dark")
    day = timeutil.parse_iso("2026-11-19T10:00:00+08:00")         # discovery needs a daylight picture
    out = cameras.discover(settings, [WULING], None, 8, 12, web, day, sleep_s=0)
    assert out["candidates"] == 12 and out["with_image"] == 12      # 13 cameras lie within 8 km; 12 is the limit
    cand = json.loads(open(out["json"], encoding="utf-8").read())["candidates"]
    first = cand[0]
    assert first["cctv_id"] == "CCTV-26-014A-031-001" and first["sky_score"] > 0.3
    assert first["suggested_use"] == "SEA"                          # 武嶺 is a cloud-sea spot only in the sheet
    dark = next(c for c in cand if c["cctv_id"] == "CCTV-26-014A-032-001")
    assert dark["sky_score"] < 0.1 and dark["suggested_use"] == "" and "全黑" in dark["hint"]
    assert first["side"] in cameras.COMPASS and 0 <= first["bearing_deg"] < 360 and first["width"] > 0 and first["bytes"] > 0
    assert sorted(p.name for p in settings.home.iterdir() if p.name.startswith("camera_candidates")) == \
        ["camera_candidates.json"]                                  # the pictures themselves are not kept
    # a spot with no camera inside the radius still gets the closest one(s), with their distance
    far = cameras.discover(settings, [WULING], None, 0.1, 12, web, day, sleep_s=0)
    assert far["candidates"] == 1

    cam = cameras.approve(settings, "CCTV-26-014A-029-001", WULING, ["SEA"], opener=web)   # 合歡山昆陽停車場
    assert cam["capture"] == "thb" and 1.5 < cam["distance_km"] < 1.8
    ids = [c["id"] for c in cameras.load_all(settings)]
    assert "CCTV-26-014A-029-001" in ids and "hehuan_xiaofengkou" in ids and "wuling_pavilion" not in ids
    with pytest.raises(ValueError):
        cameras.approve(settings, "CCTV-NOPE", WULING, ["SEA"], opener=web)
    assert cameras.resolve(settings, cameras.load_all(settings)[-1], web) == ("snapshot", snap["CCTV-26-014A-029-001"])

    from skyglow import windows as winmod
    now = timeutil.parse_iso("2026-11-20T06:00:00+08:00")
    wins = winmod.build(settings.active_sites, now, 24, settings.scoring)
    winmod.save(conn, wins, now)
    entries = frames.plan_entries(wins, cameras.load_all(settings), settings.scoring["fire"], settings)
    frames.write_plan(settings.home, entries, now)
    t = now + 1800                                                  # 06:30, the sunrise hour on 合歡山
    sea_now = [e for e in entries if e["phenomenon"] == "SEA" and e["start_ts"] <= t <= e["end_ts"]]
    want = {"hehuan_xiaofengkou", "hehuan_snow_gauge_32k781", "hehuan_crystal_32k", "CCTV-26-014A-029-001"}
    assert {e["camera_id"] for e in sea_now} == want
    plan = frames.load_plan(settings.home / "capture_plan.json")
    sink = frames.BundleSink(settings.home / "bundles", None)       # what the capture job does
    assert frames.run_once(settings, plan, t, sink, web) == 4
    assert frames.run_once(settings, plan, t + 60, sink, web) == 0
    assert frames.run_once(settings, plan, t + 600, sink, web) == 4
    sink.flush()
    for b in sink.files:                                            # what the next hourly run does
        inbox.ingest_bundle(conn, b, t + 700)
    rows = conn.execute("SELECT * FROM frame WHERE ok=1").fetchall()
    assert len(rows) == 8 and all(r["phenomenon"] == "SEA" for r in rows)
    f = db.loads(rows[0]["features"])
    assert {"sky", "ground", "global"} <= set(f) and f["ground"]["edge"] > 0
    from skyglow import publish
    st = publish.camera_status(conn, settings, t + 600)
    by = {c["id"]: c for c in st["cameras"]}
    assert by["hehuan_xiaofengkou"]["ok_24h"] == 2 and by["hehuan_xiaofengkou"]["errors_24h"] == 0
    assert by["hehuan_xiaofengkou"]["last_ok"].startswith("2026-11-20T06:40")
    assert not any(c["active"] for c in st["cameras"] if c["capture"] == "none")
    assert "path" not in json.dumps(st)
    assert cameras.remove(settings, "CCTV-26-014A-029-001")
    assert cameras.refresh(settings, web)["missing"] == []          # every configured camera is in the real list


def _window(conn, site, phen, key, start, end, ref=None):
    wid = f"{site}|{phen}|{key}"
    conn.execute("""INSERT OR REPLACE INTO event_window(window_id, site_id, phenomenon, target_key, start_ts, end_ts,
                 ref_ts, sun_az, created_at) VALUES (?,?,?,?,?,?,?,NULL,?)""",
                 (wid, site, phen, key, start, end, ref or start, start))
    return wid


def _frames(conn, tmp, cam, wid, phen, kind, times, seed=0):  # generated images, see FakeWeb; stored as bundles are
    for i, ts in enumerate(times):
        f = image_features.frame_features(io.BytesIO(jpeg(kind, seed + i)))
        conn.execute("""INSERT INTO frame(camera_id, window_id, ts, path, colorfulness, warm_ratio, mean_v, ok, error,
                     features, phenomenon) VALUES (?,?,?,'',?,?,?,1,NULL,?,?)""",
                     (cam, wid, ts, f["colorfulness"], f["warm_ratio"], f["mean_v"], db.dumps(f), phen))


def _day(date: str, hh: int, mm: int = 0) -> int:
    return timeutil.parse_iso(f"{date}T{hh:02d}:{mm:02d}:00+08:00")


@pytest.fixture
def camera_history(conn, tmp_path):
    cam = "cam_a"
    for d in range(1, 9):
        date = f"2026-11-{d:02d}"
        wid = _window(conn, KUNYANG, "SEA", f"{date}T08", _day(date, 8), _day(date, 9))
        _frames(conn, tmp_path, cam, wid, "SEA", "clear", [_day(date, 8, m) for m in (0, 15, 30, 45)], seed=d * 10)
        nid = _window(conn, KUNYANG, "GLAZE", f"{date}T22", _day(date, 22), _day(date, 23))
        _frames(conn, tmp_path, cam, nid, "GLAZE", "night", [_day(date, 22, m) for m in (0, 15, 30, 45)], seed=d * 10)
    conn.commit()
    return cam


def test_rule_judges_sea_fog_and_glaze(settings, conn, tmp_path, camera_history):
    cam = camera_history
    sea = _window(conn, KUNYANG, "SEA", "2026-11-10T07", _day("2026-11-10", 7), _day("2026-11-10", 8))
    _frames(conn, tmp_path, cam, sea, "SEA", "sea", [_day("2026-11-10", 7, m) for m in (0, 15, 30, 45)])
    fog = _window(conn, KUNYANG, "SEA", "2026-11-10T09", _day("2026-11-10", 9), _day("2026-11-10", 10))
    _frames(conn, tmp_path, cam, fog, "SEA", "fog", [_day("2026-11-10", 9, m) for m in (0, 15, 30, 45)])
    glz = _window(conn, KUNYANG, "GLAZE", "2026-11-10T21", _day("2026-11-10", 21), _day("2026-11-10", 22))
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
        wid = _window(conn, KUNYANG, "SEA", f"{date}T07", _day(date, 7), _day(date, 8))
        _frames(conn, tmp_path, cam, wid, "SEA", kind, [_day(date, 7, m) for m in (0, 20, 40)], seed=d)
        conn.execute("""INSERT INTO label(window_id, source, site_id, phenomenon, target_key, occurred, grade, quality,
                     positive_only, annotator, created_at) VALUES (?,?,?,?,?,?,?,1.0,0,'me',?)""",
                     (wid, "report", KUNYANG, "SEA", f"{date}T07", int(kind == "sea"), int(kind == "sea"), _day(date, 9)))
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
    queue = review_sheet.candidates(conn, settings, now, days=40)   # what the 判讀與資料 page offers next
    assert all(c["window_id"].startswith(KUNYANG) for c in queue)


def test_review_queue_leaves_out_sent_windows_and_retired_spots(settings, conn, tmp_path, monkeypatch, camera_history):
    """On 2026-11-30 the queue still showed seven windows answered in issue #8 and one of the retired spot 'wuling'."""
    from skyglow.label import reports

    now = _day("2026-11-08", 12)
    gone = _window(conn, "wuling", "SEA", "2026-11-07T08", _day("2026-11-07", 8), _day("2026-11-07", 9))
    _frames(conn, tmp_path, camera_history, gone, "SEA", "clear", [_day("2026-11-07", 8, m) for m in (0, 15, 30, 45)], seed=7)
    conn.commit()
    first = [c["window"]["window_id"] for c in review_sheet.candidates(conn, settings, now)]
    assert first and not any(w.startswith("wuling|") for w in first)
    monkeypatch.setattr(reports, "reviewed_ids", lambda folder: {first[0]})
    again = [c["window"]["window_id"] for c in review_sheet.candidates(conn, settings, now)]
    assert again and first[0] not in again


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


def test_retention_thins_unchecked_windows_only(settings, conn, tmp_path):
    now = _day("2026-12-31", 12)
    old = _day("2026-11-01", 7)
    w1 = _window(conn, KUNYANG, "SEA", "2026-11-01T07", old, old + 3600)
    _frames(conn, tmp_path, "cam_b", w1, "SEA", "clear", [old + 300 * i for i in range(6)])
    w2 = _window(conn, KUNYANG, "SEA", "2026-11-01T08", old + 3600, old + 7200)
    _frames(conn, tmp_path, "cam_b", w2, "SEA", "clear", [old + 3600 + 300 * i for i in range(6)])
    conn.execute("""INSERT INTO label(window_id, source, site_id, phenomenon, target_key, occurred, quality,
                 positive_only, created_at) VALUES (?,'report',?,'SEA','2026-11-01T08',0,1.0,0,?)""", (w2, KUNYANG, now))
    conn.commit()
    res = maintenance.prune(conn, settings, now)
    assert res["frames"] == 3
    left = {r["window_id"]: r["n"] for r in conn.execute("SELECT window_id, COUNT(*) AS n FROM frame GROUP BY window_id")}
    assert left == {w1: 3, w2: 6}


def test_bearing_and_compass():
    assert cameras.compass(cameras.bearing_deg(25.0, 121.0, 25.1, 121.0)) == "北"
    assert cameras.compass(cameras.bearing_deg(25.0, 121.0, 25.0, 121.1)) == "東"
    assert cameras.compass(cameras.bearing_deg(25.0, 121.0, 24.9, 120.9)) == "西南"



def test_official_streams_are_spot_links_only(settings):
    """capture: none cameras (YouTube live streams, config/cameras.yaml) appear as links on their spot's forecast and
    are never captured or listed as active cameras."""
    from skyglow import publish

    links = {}
    for c in cameras.load_all(settings):
        if not cameras.active(c) and c.get("stream"):
            links.setdefault(c["site_id"], []).append(c)
    assert links and all(c["capture"] == "none" for v in links.values() for c in v)
    site = next(x for x in settings.sites if x.id in links)
    out = publish.site_links(site, links)
    assert [x["url"] for x in out if x["label"].startswith("即時影像")] == [c["stream"] for c in links[site.id]]
    assert all("即時影像" not in x["label"] for x in publish.site_links(site, {}))


def test_thb_stand_in_pictures_are_not_frames():
    """A camera that is down answers with a 1024 x 1024 stand-in (seen 2026-11-29 for 鼻頭隧道口 and 福隆); discovery
    scored those as sky. They are refused like a failed fetch."""
    import io

    from PIL import Image

    def png(w, h, color):
        b = io.BytesIO()
        Image.new("RGB", (w, h), color).save(b, "PNG")
        return b.getvalue()

    stand_in, live = png(1024, 1024, (230, 230, 230)), png(320, 180, (120, 160, 210))
    opener = lambda url, timeout: ("image/png", [stand_in if "down" in url else live], None)  # noqa: E731
    assert cctv.is_placeholder(stand_in) and not cctv.is_placeholder(live)
    with pytest.raises(ValueError, match="替代圖"):
        cctv.fetch_image("https://x/down/snapshot", 5, opener)
    assert cctv.fetch_image("https://x/up/snapshot", 5, opener) == live
