from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from skyglow import capture, crypto, db, intake, state, timeutil
from skyglow.ingest import frames, inbox
from skyglow.ingest import openmeteo as om
from test_cameras import FakeWeb, jpeg


class Resp:
    def __init__(self, status: int, body=None, content: bytes = b"", method: str = "GET", url: str = ""):
        self.status_code, self._body, self.content = status, body, content
        self.text = json.dumps(body) if body is not None else content.decode("latin-1")
        self.url = url
        self.request = type("R", (), {"method": method})()

    def json(self):
        return self._body

    def iter_content(self, n):
        for i in range(0, len(self.content), n):
            yield self.content[i:i + n]


class FakeGitHub:
    """Just enough of the releases API: releases by tag, assets, upload, download, delete."""

    def __init__(self):
        self.headers: dict = {}
        self.releases: dict[str, dict] = {}
        self.blobs: dict[int, bytes] = {}
        self.next_id = 100
        self.clock = 0

    def _rel(self, rid: int) -> dict:
        return next(r for r in self.releases.values() if r["id"] == rid)

    def get(self, url, params=None, headers=None, stream=False, timeout=None):
        if "/releases/tags/" in url:
            tag = url.rsplit("/", 1)[1]
            rel = self.releases.get(tag)
            return Resp(404, {"message": "Not Found"}) if rel is None else Resp(200, {"id": rel["id"], "tag_name": tag})
        if url.endswith("/assets"):
            rid = int(url.split("/releases/")[1].split("/")[0])
            assets = self._rel(rid)["assets"]
            page, per = int((params or {}).get("page", 1)), int((params or {}).get("per_page", 30))
            return Resp(200, assets[(page - 1) * per: page * per])
        if "/releases/assets/" in url:
            aid = int(url.rsplit("/", 1)[1])
            return Resp(200, content=self.blobs[aid])
        raise AssertionError(url)

    def post(self, url, json=None, params=None, data=None, headers=None, timeout=None):
        if url.endswith("/releases"):
            rid = self.next_id = self.next_id + 1
            self.releases[json["tag_name"]] = {"id": rid, "assets": []}
            return Resp(201, {"id": rid, "tag_name": json["tag_name"]}, method="POST")
        rid = int(url.split("/releases/")[1].split("/")[0])
        aid = self.next_id = self.next_id + 1
        self.clock += 1
        body = data.read()
        self.blobs[aid] = body
        asset = {"id": aid, "name": params["name"], "size": len(body), "created_at": f"2026-11-23T00:00:{self.clock:02d}Z",
                 "updated_at": f"2026-11-23T00:00:{self.clock:02d}Z"}
        self._rel(rid)["assets"].append(asset)
        return Resp(201, asset, method="POST")

    def delete(self, url, timeout=None):
        aid = int(url.rsplit("/", 1)[1])
        for rel in self.releases.values():
            rel["assets"] = [a for a in rel["assets"] if a["id"] != aid]
        self.blobs.pop(aid, None)
        return Resp(204, method="DELETE")


def test_encryption_roundtrip_and_thumbnail():
    key = crypto.derive_key("correct horse battery", crypto.salt_for("me/skyglow"), iterations=1000)
    img = jpeg("sea")
    thumb = crypto.thumbnail(img, 200)
    blob = crypto.encrypt(key, thumb)
    assert blob[:4] == b"SKG1" and thumb not in blob
    assert crypto.decrypt(key, blob) == thumb
    other = crypto.derive_key("wrong passphrase!", crypto.salt_for("me/skyglow"), iterations=1000)
    with pytest.raises(Exception):
        crypto.decrypt(other, blob)
    from PIL import Image
    import io
    assert Image.open(io.BytesIO(thumb)).size == (200, 112)


def test_view_key_needs_a_real_passphrase(monkeypatch):
    assert crypto.view_key("me/x") is None
    monkeypatch.setenv("SKYGLOW_VIEW_KEY", "short")
    assert crypto.view_key("me/x") is None
    monkeypatch.setenv("SKYGLOW_VIEW_KEY", "a long enough passphrase")
    assert len(crypto.view_key("me/x")) == 32


def test_state_push_pull_restores_database_and_payloads(settings, conn, tmp_path):
    now = timeutil.parse_iso("2026-11-23T09:17:00+08:00")
    pts = [om.Point(24.1, 121.2, 3000.0)]
    fid = om.record(conn, settings.home, "site", "u", ["m"], ["v"], 1, pts, [{"x": 1}], now, 1.0, "ok", "h1")
    old = om.record(conn, settings.home, "site", "u", ["m"], ["v"], 1, pts, [{"x": 0}], now - 10 * 86400, 1.0, "ok", "h0")
    rel_path = conn.execute("SELECT path FROM nwp_run WHERE fetch_id=?", (fid,)).fetchone()[0]
    assert not Path(rel_path).is_absolute()
    (settings.home / "cctv_list.xml").write_text("<x/>", encoding="utf-8")
    conn.execute("INSERT INTO meta(key, value) VALUES ('marker', 'kept')")
    conn.commit()
    gh = state.GitHub("me/skyglow", "t", session=FakeGitHub())
    out = state.push(settings, gh, now, backup=True)
    assert out["payload_files"] == 2  # recent one, plus the newest of the older location set
    out2 = state.push(settings, gh, now + 3600)
    assert out2["backup"] is None  # today's backup already exists
    names = [a["name"] for a in gh.assets(gh.release(state.STATE_TAG))]
    assert out["asset"] in names and out2["asset"] in names and any(n.startswith("backup-") for n in names)
    state.push(settings, gh, now + 7200)
    assert len([n for n in (a["name"] for a in gh.assets(gh.release(state.STATE_TAG))) if n.startswith("state-")]) == 2

    from skyglow import settings as settings_mod
    fresh = settings_mod.load(home=tmp_path / "fresh")
    res = state.pull(fresh, gh, now + 7300)
    assert res["state"]["files"] >= 3
    c2 = db.connect(fresh.db_path)
    assert db.get_meta(c2, "marker") == "kept"
    from skyglow import pipeline
    row = pipeline.latest_ok(c2, "site", fresh.home)
    assert row["fetch_id"] == fid
    parsed, body = om.load(row["path"], fresh.home)
    assert body["payloads"] == [{"x": 1}]
    assert (fresh.home / "cctv_list.xml").exists()
    c2.close()
    del old


def test_unpack_refuses_paths_outside_home(settings, tmp_path):
    import tarfile
    bad = tmp_path / "bad.tar.gz"
    evil = tmp_path / "evil.txt"
    evil.write_text("x")
    with tarfile.open(bad, "w:gz") as tar:
        tar.add(evil, arcname="../outside.txt")
        tar.add(evil, arcname="ok.txt")
    assert state.unpack(settings, bad) == 1
    assert not (settings.home.parent / "outside.txt").exists()


CAM, SITE = "hehuan_crystal_32k", "s24140_121275"   # configured camera at 合歡山昆陽 (日出雲海, 琉璃光)
W_GLAZE, W_SEA = f"{SITE}|GLAZE|2026-11-24T05", f"{SITE}|SEA|2026-11-24T05"
T0 = "2026-11-24T05:30:00+08:00"                     # the hour before sunrise: glaze still, cloud sea starting


def _plan(t0: int) -> dict:
    return {"generated_at": t0, "entries": [
        {"camera_id": CAM, "window_id": W_GLAZE, "phenomenon": "GLAZE", "start_ts": t0, "end_ts": t0 + 1200,
         "interval_s": 120},
        {"camera_id": CAM, "window_id": W_SEA, "phenomenon": "SEA", "start_ts": t0 + 600, "end_ts": t0 + 3600,
         "interval_s": 600}]}


def test_capture_loop_bundles_then_inbox_ingest(settings, conn, tmp_path, monkeypatch):
    monkeypatch.setenv("SKYGLOW_VIEW_KEY", "a long enough passphrase")
    t0 = timeutil.parse_iso(T0)
    clock = {"t": float(t0)}
    sleeps = []

    def sleep(d):
        sleeps.append(d)
        clock["t"] += d

    web = FakeWeb()
    uploaded = []
    sink = frames.BundleSink(tmp_path / "b", crypto.view_key(), uploader=uploaded.append)
    n = frames.capture_loop(settings, _plan(t0), t0 + 1800, sink, web, clock=lambda: clock["t"], sleep=sleep,
                            flush_every=600)
    assert n == 11  # every 120 s from t0 to t0+1200; the next cloud-sea grab (t0+1800) falls at the end of the job
    assert len(uploaded) >= 2 and all(p.exists() for p in uploaded)
    recs = [r for p in uploaded for r in inbox.read_bundle(p)]
    both = [r for r in recs if len(r["entries"]) == 2]
    assert both and all(r["thumb"] for r in recs)
    assert crypto.decrypt(crypto.view_key(), crypto.unb64(recs[0]["thumb"]))[:2] == b"\xff\xd8"

    for p in uploaded:
        inbox.ingest_bundle(conn, p, t0 + 2000)
    rows = conn.execute("SELECT window_id, COUNT(*) AS n FROM frame GROUP BY window_id").fetchall()
    counts = {r["window_id"]: r["n"] for r in rows}
    assert counts[W_GLAZE] == 11 and counts[W_SEA] == 6
    thumbs = conn.execute("SELECT slot FROM thumb WHERE window_id=?", (W_GLAZE,)).fetchall()
    assert sorted(r["slot"] for r in thumbs) == ["first", "last", "peak"]
    again = inbox.ingest_bundle(conn, uploaded[0], t0 + 2100)
    assert again["frames"] == 0 and again["duplicates"] > 0
    f = db.loads(conn.execute("SELECT features FROM frame LIMIT 1").fetchone()[0])
    assert {"sky", "ground", "global"} <= set(f)


def test_capture_without_key_keeps_no_image(settings, tmp_path):
    t0 = timeutil.parse_iso(T0)
    sink = frames.BundleSink(tmp_path / "b", None)
    clock = {"t": float(t0)}
    frames.capture_loop(settings, _plan(t0), t0 + 300, sink, FakeWeb(), clock=lambda: clock["t"],
                        sleep=lambda d: clock.__setitem__("t", clock["t"] + d))
    assert sink.lines == 3
    stuck = frames.BundleSink(tmp_path / "c", None)
    frames.capture_loop(settings, _plan(t0), t0 + 300, stuck, FakeWeb(), clock=lambda: float(t0), sleep=lambda d: None)
    assert stuck.lines == 1
    recs = [r for p in sink.files for r in inbox.read_bundle(p)]
    assert recs and all(r["thumb"] is None for r in recs)
    raw = b"".join(gzip.open(p).read() for p in sink.files)
    assert b"\xff\xd8\xff" not in raw


def test_capture_check_window(settings):
    t0 = timeutil.parse_iso(T0)
    assert capture.check(settings, _plan(t0), t0 - 3000, 65) == t0 + 900
    assert capture.check(settings, _plan(t0), t0 - 6000, 65) is None
    assert capture.check(settings, None, t0, 65) is None


def test_intake_review_rows(settings, tmp_path):
    path = tmp_path / "reports.csv"
    path.write_text(",".join(intake.HEADER) + "\n", encoding="utf-8")
    body = """<!-- skyglow:review -->
```csv
site_id,phenomenon,date,hour,grade,peak_time,positive_only,annotator,note
s24137_121275,SEA,2026-11-14,7,2,07:20,0,,web
s25160_121433,FIRE_SS,2026-11-14,,1,17:12,0,review,
nowhere,SEA,2026-11-14,7,2,,0,,
s24137_121275,SEA,2026-11-14,25,2,,0,,
```"""
    action, lines = intake.parse("[skyglow] review 2026-11-23", body)
    assert action == "review"
    res = intake.apply_review(settings, lines, path)
    assert res["added"] == 2 and len(res["errors"]) == 2
    text = path.read_text(encoding="utf-8").splitlines()
    assert text[0] == ",".join(intake.HEADER) and text[1].startswith("s24137_121275,SEA,2026-11-14,7,2,07:20,0,web,web")


def test_intake_approve_remove_and_discover(settings):
    web = FakeWeb()
    res = intake.run(settings, "[skyglow] approve", "CCTV-26-014A-029-001 s24137_121275 SEA\nbad line here x\n",
                     opener=web)
    assert res["changed"] and res["approved"] and len(res["errors"]) == 1
    from skyglow import cameras
    assert any(c["id"] == "CCTV-26-014A-029-001" for c in cameras.load_approved(settings))
    res = intake.run(settings, "[skyglow] remove", "CCTV-26-014A-029-001\n")
    assert res["removed"] == ["CCTV-26-014A-029-001"]
    res = intake.run(settings, "[skyglow] discover", "site: s24137_121275\nradius_km: 5\naround: 40,10\n; rm -rf /")
    assert res["args"] == {"site": "s24137_121275", "radius_km": "5"} and len(res["errors"]) == 2
    assert intake.run(settings, "please help", "x")["action"] is None


def test_site_carries_review_queue_and_encrypted_thumbnails(settings, conn, tmp_path, monkeypatch):
    from skyglow import publish, run_nightly
    from skyglow.models import registry
    from test_cameras import _day, _frames, _window

    monkeypatch.setenv("SKYGLOW_VIEW_KEY", "a long enough passphrase")
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/skyglow")
    now = timeutil.parse_iso("2026-11-23T20:17:00+08:00")
    registry.ensure_defaults(conn, settings, now)
    db.sync_sites(conn, settings.sites, now)
    for d in range(10, 22):
        date = f"2026-11-{d:02d}"
        wid = _window(conn, SITE, "SEA", f"{date}T08", _day(date, 8), _day(date, 9))
        _frames(conn, tmp_path, CAM, wid, "SEA", "clear", [_day(date, 8, m) for m in (0, 15, 30, 45)], seed=d)
        conn.execute("""INSERT INTO label(window_id, source, site_id, phenomenon, target_key, occurred, grade, quality,
                     positive_only, annotator, created_at) VALUES (?,'report',?,'SEA',?,0,0,1.0,0,'me',?)""",
                     (wid, SITE, f"{date}T08", now))
    t0 = _day("2026-11-23", 7)
    _window(conn, SITE, "SEA", "2026-11-23T07", t0, t0 + 3600)
    conn.commit()
    plan = {"entries": [{"camera_id": CAM, "window_id": f"{SITE}|SEA|2026-11-23T07", "phenomenon": "SEA",
                         "start_ts": t0, "end_ts": t0 + 3600, "interval_s": 600}]}
    sink = frames.BundleSink(tmp_path / "b", crypto.view_key())
    clock = {"t": float(t0)}
    frames.capture_loop(settings, plan, t0 + 3600, sink, FakeWeb(), clock=lambda: clock["t"],
                        sleep=lambda d: clock.__setitem__("t", clock["t"] + d))
    for p in sink.files:
        inbox.ingest_bundle(conn, p, now)
    out = publish.export(conn, settings, now, [])
    review = json.loads((out / "review.json").read_text(encoding="utf-8"))
    item = next(i for i in review["items"] if i["window_id"] == f"{SITE}|SEA|2026-11-23T07")
    assert review["thumbs_enabled"] and len(item["thumbs"]) == 3 and item["hour"] == 7
    blob = (out / item["thumbs"][0]["file"]).read_bytes()
    assert crypto.decrypt(crypto.view_key(), blob)[:2] == b"\xff\xd8"
    m = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
    assert m["repo"]["url"] == "https://github.com/me/skyglow"
    key = crypto.derive_key("a long enough passphrase", m["imagery"]["key_salt"].encode(), m["imagery"]["key_iterations"])
    assert crypto.decrypt(key, __import__("base64").b64decode(m["imagery"]["key_check"])) == crypto.CHECK_PLAINTEXT
    assert set(m["background"]["members"]) == {"meteoblue", "cwa_wrf3"}
    assert not any(v["active"] for v in m["background"]["members"].values())
    site = publish.build_site(settings)
    assert (site / "data" / "review.json").exists() and (site / "data" / item["thumbs"][0]["file"]).exists()
    assert (site / "ops.js").exists()
    raw = b"".join(p.read_bytes() for p in (site / "data").rglob("*") if p.is_file())
    assert b"\xff\xd8\xff" not in raw  # no plain JPEG anywhere in the published site

    assert run_nightly.due(conn, now)
    conn.execute("INSERT INTO run_log(run_id, kind, started_at, status) VALUES ('n1','nightly',?, 'ok')", (now - 5 * 3600,))
    assert not run_nightly.due(conn, now)
    assert run_nightly.due(conn, timeutil.parse_iso("2026-11-24T03:20:00+08:00"))  # a manual afternoon run does not skip it
    assert not run_nightly.due(conn, timeutil.parse_iso("2026-11-24T02:20:00+08:00"))
    conn.execute("INSERT INTO run_log(run_id, kind, started_at, status) VALUES ('n2','nightly',?, 'ok')",
                 (timeutil.parse_iso("2026-11-24T03:20:00+08:00"),))
    assert not run_nightly.due(conn, timeutil.parse_iso("2026-11-24T04:20:00+08:00"))


def test_api_keys_never_reach_stored_or_published_files(settings, conn, tmp_path, monkeypatch):
    import tarfile

    import requests

    from skyglow import publish, redact
    from skyglow.ingest import transport as net

    key = "CWA-0123ABCD-4567-89EF-0123-456789ABCDEF"
    monkeypatch.setenv("CWA_API_KEY", key)

    class Down:
        headers: dict = {}

        def get(self, url, params=None, timeout=None):  # what urllib3 really says when a host is unreachable
            raise requests.ConnectionError("HTTPSConnectionPool(host='opendata.cwa.gov.tw', port=443): Max retries "
                                           f"exceeded with url: /api/v1/rest/datastore/O-A0003-001?Authorization={key}"
                                           "&format=JSON (Caused by NameResolutionError)")

    t = net.HttpTransport(retries=1, sleeper=lambda s: None)
    t.session = Down()
    with pytest.raises(net.TransportError) as err:
        t.get_json("https://opendata.cwa.gov.tw/api/v1/rest/datastore/O-A0003-001", {"Authorization": key})
    assert key not in str(err.value) and "Authorization=***" in str(err.value)
    assert redact.text("https://x/y?lat=1&apikey=abc123def&lon=2") == "https://x/y?lat=1&apikey=***&lon=2"

    now = timeutil.parse_iso("2026-11-23T09:17:00+08:00")
    conn.execute("INSERT INTO run_log(run_id, kind, started_at, status, error) VALUES ('r1','hourly',1,'error',?)",
                 (f"Traceback ... Authorization={key}",))
    conn.execute("INSERT INTO meta(key, value) VALUES ('leak', ?)", (json.dumps({"url": f"?Authorization={key}"}),))
    conn.commit()
    (settings.home / "capture_plan.json").write_text(json.dumps({"note": key}), encoding="utf-8")
    out = tmp_path / "state.tar.gz"
    info = state.pack(settings, out, now)
    assert info["masked_cells"] == 2
    with tarfile.open(out) as tar:
        for m in tar.getmembers():
            assert key.encode() not in tar.extractfile(m).read(), m.name
    assert key in conn.execute("SELECT error FROM run_log WHERE run_id='r1'").fetchone()[0]  # the working copy is untouched

    publish._write(tmp_path / "x.json", {"notes": [f"cwa: failed ?Authorization={key}"]})
    assert key not in (tmp_path / "x.json").read_text(encoding="utf-8")
    site = tmp_path / "site"
    site.mkdir()
    (site / "a.json").write_text(json.dumps({"e": key}), encoding="utf-8")
    (site / "b.png").write_bytes(b"\x89PNG" + key.encode())
    (site / "c.json").write_text("{}", encoding="utf-8")
    assert publish.scrub_tree(site) == ["a.json", "b.png"]
    assert not (site / "b.png").exists() and key not in (site / "a.json").read_text(encoding="utf-8")


def test_replay_keeps_budget_for_the_live_forecasts(conn):
    from skyglow.ingest import openmeteo as om

    now = timeutil.now_ts()
    conn.execute("INSERT INTO nwp_run(kind, models, fetched_at, n_points, weight, status) VALUES "
                 "('hc_site', '[]', ?, 5, 3300, 'ok')", (now - 60,))
    limits = {"per_hour": 4000, "per_day": 8000}
    om.Budget(conn, limits, sleeper=lambda s: None).acquire(200)  # a live fetch still fits
    replay = om.Budget(conn, limits, sleeper=lambda s: None, reserve_hour=600, reserve_day=3000)
    with pytest.raises(om.BudgetExceeded, match="kept for live forecasts"):
        replay.acquire(200)


def test_hourly_workflow_runs_every_hour_without_help():
    """Twelve schedule slots an hour, a manual/outside trigger, a guard that skips an hour already done, the keep-alive,
    the forecast job serialised on the state, and capture jobs allowed to start a missed hour."""
    import yaml

    root = Path(__file__).resolve().parents[1]
    wf = yaml.safe_load((root / ".github" / "workflows" / "hourly.yml").read_text(encoding="utf-8"))
    on = wf[True] if True in wf else wf["on"]           # YAML 1.1 reads the key "on" as True
    assert on["schedule"][0]["cron"] == "2,7,12,17,22,27,32,37,42,47,52,57 * * * *" and "workflow_dispatch" in on
    guard = wf["jobs"]["guard"]
    text = json.dumps(guard)
    assert "skip=true" in text and "actions/workflows/hourly.yml/enable" in text
    fc = wf["jobs"]["forecast"]
    assert fc["needs"] == "guard" and "skip" in fc["if"] and fc["concurrency"]["group"] == "skyglow-state"
    assert wf["permissions"]["actions"] == "write"
    cap = yaml.safe_load((root / ".github" / "workflows" / "capture.yml").read_text(encoding="utf-8"))
    assert cap["permissions"]["actions"] == "write"
    left = sorted(p.name for p in (root / ".github" / "workflows").glob("*.yml"))
    assert left == ["backfill.yml", "capture.yml", "discover.yml", "hourly.yml", "intake.yml", "nowcast.yml", "test.yml"]
    nc = yaml.safe_load((root / ".github" / "workflows" / "nowcast.yml").read_text(encoding="utf-8"))
    assert nc["jobs"]["nowcast"]["concurrency"]["group"] == "skyglow-state"    # holds the state like the others
    assert "skyglow.nowcast.run backfill" in json.dumps(nc)
    bf = yaml.safe_load((root / ".github" / "workflows" / "backfill.yml").read_text(encoding="utf-8"))
    bon = bf[True] if True in bf else bf["on"]
    assert set(bon["workflow_dispatch"]["inputs"]) == {"days_back", "max_days"} and "schedule" not in bon
    assert bf["jobs"]["backfill"]["concurrency"]["group"] == "skyglow-state"   # never writes the state beside hourly
    assert "skyglow.run_nightly --days-back" in json.dumps(bf)                 # the nightly learning, started now
    # every workflow ends with a run report, also when a step failed; hourly has a job of its own for it
    rep = wf["jobs"]["report"]
    assert rep["if"] == "always()" and set(rep["needs"]) == {"guard", "forecast", "deploy"}
    assert "runreport finish --workflow hourly" in json.dumps(rep)
    for name in ("backfill", "capture", "discover", "intake", "nowcast", "test"):
        w = yaml.safe_load((root / ".github" / "workflows" / f"{name}.yml").read_text(encoding="utf-8"))
        steps = [st for job in w["jobs"].values() for st in job["steps"]]
        last = [st for st in steps if "runreport finish" in str(st.get("run", ""))]
        assert len(last) == 1 and last[0]["if"] == "always()" and f"--workflow {name}" in last[0]["run"], name
    intake_wf = (root / ".github" / "workflows" / "intake.yml").read_text(encoding="utf-8")
    assert "gh workflow run hourly.yml -f force=true" in intake_wf     # answered items leave the page within minutes


class _Resp:
    def __init__(self, status, body):
        self.status, self._body = status, body

    def read(self):
        return json.dumps(self._body).encode() if self._body is not None else b""

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_capture_job_starts_an_hourly_run_when_an_hour_has_none():
    from skyglow import kick

    calls = []
    runs = {"workflow_runs": []}

    def opener(req, timeout):
        calls.append((req.get_method(), req.full_url))
        if req.get_method() == "GET":
            return _Resp(200, runs)
        return _Resp(204, None)

    t0 = timeutil.parse_iso("2026-11-29T05:41:00+08:00")
    k = kick.HourlyKick("rosh-shuin/skyglow-tw", "tok", clock=lambda: t0, opener=opener, log=lambda m: None)
    assert k.next_at == timeutil.parse_iso("2026-11-29T06:05:00+08:00")   # the hour that started the job is covered
    k(t0 + 600)
    assert calls == []
    k(k.next_at)                                       # 06:05, no run since 06:00 -> start one
    assert [m for m, _ in calls] == ["GET", "POST"] and "created=%3E%3D2026-11-28T22:00:00Z" in calls[0][1]
    assert calls[1][1].endswith("/actions/workflows/hourly.yml/dispatches") and len(k.started) == 1
    calls.clear()
    runs["workflow_runs"] = [{"status": "completed", "conclusion": "success"}]
    k(k.next_at)                                       # 07:05, the schedule fired this time -> nothing to do
    assert [m for m, _ in calls] == ["GET"]

    def broken(req, timeout):
        raise OSError("network down")
    k2 = kick.HourlyKick("r/x", "tok", clock=lambda: t0, opener=broken, log=lambda m: None)
    k2(k2.next_at)                                     # a failed check never stops the capture
    assert k2.next_at > t0 + 3600


def test_capture_loop_wakes_for_the_hourly_check(settings):
    from skyglow.ingest import frames

    t0 = timeutil.parse_iso("2026-11-24T05:50:00+08:00")
    t = {"now": t0}
    seen = []

    class Tick:
        next_at = t0 + 15 * 60                        # 06:05

        def __call__(self, now):
            seen.append(now)
            if now >= self.next_at:
                self.next_at += 3600

    class Sink:
        lines = 0
        key = None

        def __init__(self):
            self.when = {}

        def last(self):
            return self.when

        def saved(self, cam, entries, now, data):
            self.when[cam["id"]] = now

        failed = saved

        def flush(self):
            pass

    # a grab every 20 minutes (05:50, 06:10): the loop must still wake at 06:05 for the hourly check
    plan = {"entries": [{"camera_id": "hehuan_crystal_32k", "window_id": "w", "phenomenon": "SEA",
                         "start_ts": t0, "end_ts": t0 + 1800, "interval_s": 1200}]}

    def sleep(sec):
        t["now"] += sec
    frames.capture_loop(settings, plan, t0 + 1800, Sink(), opener=lambda u, timeout: None,
                        clock=lambda: t["now"], sleep=sleep, tick=Tick())
    assert t0 + 15 * 60 in seen and t0 + 20 * 60 in seen
