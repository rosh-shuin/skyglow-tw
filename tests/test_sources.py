from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import pytest

from skyglow import backfill, db, import_photos, pipeline, preflight, publish, timeutil
from skyglow.geo import sun
from skyglow.ingest import meteoblue as mb
from skyglow.ingest import references
from skyglow.ingest.transport import TransportError
from synthetic import SyntheticTransport

NOW = "2026-11-18T09:17:00+08:00"


class RejectingTransport(SyntheticTransport):
    """Answers like the real API does for a model ID it does not know: HTTP 400."""

    def __init__(self, reject: str):
        super().__init__()
        self.reject = reject

    def get_json(self, url: str, params: dict):
        if self.reject in str(params.get("models", "")).split(","):
            self.calls.append((url, dict(params)))
            raise TransportError(f"HTTP 400: Cannot initialize model {self.reject}")
        return super().get_json(url, params)


class ThreeHourlyTransport(SyntheticTransport):
    def value(self, var, lat, lon, t, mi):
        if mi == 0 and var.startswith("cloud_cover") and (t // 3600) % 3:
            return None
        return super().value(var, lat, lon, t, mi)


class NoDateRangeTransport(SyntheticTransport):
    def get_json(self, url: str, params: dict):
        if "start_date" in params and "single-runs" in url:
            self.calls.append((url, dict(params)))
            raise TransportError("HTTP 400: Parameter start_date not supported")
        return super().get_json(url, params)


def hourly(settings, conn, transport, when: str = NOW):
    ctx = pipeline.Context(settings, conn, timeutil.parse_iso(when), transport)
    pipeline.hourly(ctx)
    return ctx


def test_preflight_drops_rejected_model(settings, conn):
    t = RejectingTransport("dwd_icon_seamless")
    rep = preflight.run(settings, conn, t, timeutil.parse_iso(NOW), with_meteoblue=False)
    assert rep["ok"]
    assert rep["forecast"]["dwd_icon_seamless"]["usable"] is False
    assert "HTTP 400" in rep["forecast"]["dwd_icon_seamless"]["error"]
    assert rep["usable_models"] == ["ecmwf_ifs025", "ncep_gfs_seamless"]
    assert preflight.models_in_use(conn, settings) == ["ecmwf_ifs025", "ncep_gfs_seamless"]
    assert rep["forecast"]["ecmwf_ifs025"]["profile_levels"] == [1000, 925, 850, 700, 600]
    ctx = hourly(settings, conn, t)
    assert all(v["ok"] for v in ctx.steps.values()), ctx.steps
    models = {r[0] for r in conn.execute("SELECT DISTINCT model FROM feature_snapshot")}
    assert models == {"ecmwf_ifs025", "ncep_gfs_seamless"}


def test_hourly_recovers_when_model_is_withdrawn(settings, conn):
    hourly(settings, conn, SyntheticTransport())
    t = RejectingTransport("dwd_icon_seamless")
    ctx = hourly(settings, conn, t, "2026-11-18T12:17:00+08:00")
    assert all(v["ok"] for v in ctx.steps.values()), ctx.steps
    assert any("改用這些模式重試" in n for n in ctx.notes), ctx.notes
    issue = timeutil.parse_iso("2026-11-18T12:17:00+08:00")
    models = {r[0] for r in conn.execute("SELECT DISTINCT model FROM feature_snapshot WHERE issue_time=?", (issue,))}
    assert models == {"ecmwf_ifs025", "ncep_gfs_seamless"}


def test_three_hourly_model_stays_usable(settings, conn):
    rep = preflight.run(settings, conn, ThreeHourlyTransport(), timeutil.parse_iso(NOW), with_meteoblue=False)
    assert rep["forecast"]["ecmwf_ifs025"]["usable"] is True
    assert rep["forecast"]["ecmwf_ifs025"]["cloud_max_gap_h"] == 3.0
    ctx = hourly(settings, conn, ThreeHourlyTransport())
    assert all(v["ok"] for v in ctx.steps.values()), ctx.steps
    n = conn.execute("SELECT COUNT(*) FROM feature_snapshot WHERE model='ecmwf_ifs025'").fetchone()[0]
    assert n > 0


def test_meteoblue_parse_and_member(settings, conn, monkeypatch):
    t = SyntheticTransport()
    site = settings.active_sites[0]
    series, meta = mb.parse(t.meteoblue(mb.params(site, "k"), timeutil.parse_iso(NOW)))
    assert series.times[1] - series.times[0] == 3600
    assert set(mb.LAYERS) <= set(series.data)
    assert series.times[0] == timeutil.parse_iso("2026-11-18T00:00:00+00:00")
    with pytest.raises(ValueError):
        mb.parse({"error_message": "invalid apikey"})
    three, meta3 = mb.parse(t.meteoblue(mb.params(site, "k"), timeutil.parse_iso(NOW), 3))
    assert meta3["block"] == "data_3h" and three.times[1] - three.times[0] == 10800
    mid = three.times[0] + 5400
    assert three.at("cloud_cover_low", mid) is not None
    assert mb.page_url(site).startswith("https://www.meteoblue.com/en/weather/week/25.159N121.435E0_")

    monkeypatch.setenv("METEOBLUE_API_KEY", "test-key")
    ctx = hourly(settings, conn, t)
    assert all(v["ok"] for v in ctx.steps.values()), ctx.steps
    mb_calls = [p for u, p in t.calls if "meteoblue" in u]
    cfg = settings.models["providers"]["meteoblue"]
    assert 0 < len(mb_calls) <= cfg["max_calls_per_day"]
    assert all(p["apikey"] == "test-key" and p["tz"] == "GMT" for p in mb_calls)
    assert {u for u, _ in t.calls if "meteoblue" in u} == {"https://my.meteoblue.com/packages/clouds-3h"}
    rows = conn.execute("""SELECT f.window_id FROM feature_snapshot f JOIN event_window w ON w.window_id=f.window_id
                           WHERE f.model='meteoblue'""").fetchall()
    assert rows
    phen = {r[0] for r in conn.execute("""SELECT DISTINCT w.phenomenon FROM feature_snapshot f
                                          JOIN event_window w ON w.window_id=f.window_id WHERE f.model='meteoblue'""")}
    assert phen <= {"FIRE_SS", "FIRE_SR"}
    f = json.loads((settings.home / "export" / "forecast.json").read_text(encoding="utf-8"))
    # meteoblue is a background member: kept and compared, but not part of the published score or member list
    assert f["sources"]["meteoblue"] is False and "meteoblue" in f["sources"]["background"]
    fire_items = [it for s in f["sites"] for it in s.get("fire", [])]
    assert fire_items and all("meteoblue" not in it["members"] for it in fire_items)
    assert any("meteoblue" in it.get("background", []) for it in fire_items)
    hourly(settings, conn, t, "2026-11-18T10:17:00+08:00")
    assert len([1 for u, _ in t.calls if "meteoblue" in u]) == len(mb_calls)
    fetched = [r[0] for r in conn.execute("SELECT points_hash FROM nwp_run WHERE kind='meteoblue' ORDER BY fetch_id")]
    hourly(settings, conn, t, "2026-11-19T09:47:00+08:00")
    later = [r[0] for r in conn.execute("SELECT points_hash FROM nwp_run WHERE kind='meteoblue' ORDER BY fetch_id")]
    fire_sites = [x.id for x in settings.active_sites if {"FIRE_SS", "FIRE_SR"} & set(x.phenomena)]
    assert len(fetched) == min(3, len(fire_sites))
    assert len(later) - len(fetched) == min(3, len(fire_sites))
    assert set(later[len(fetched):]) >= set(fire_sites) - set(fetched)
    ages = [db.loads(r[0]).get("meteoblue_age_h") for r in conn.execute(
        "SELECT features FROM feature_snapshot WHERE model='meteoblue' AND issue_time=?",
        (timeutil.parse_iso("2026-11-19T09:47:00+08:00"),))]
    assert ages and all(a is not None and a < 48 for a in ages)


def test_reference_images_and_links(settings, conn, monkeypatch):
    monkeypatch.setenv("METEOGRAMS_URL_TEMPLATE", "https://example.test/m.png?lat={lat}&lon={lon}&h={elev}&t={token}")
    monkeypatch.setenv("METEOGRAMS_TOKEN", "tok")
    t = SyntheticTransport()
    ctx = hourly(settings, conn, t)
    assert ctx.steps["references"]["ok"], ctx.steps
    urls = [u for u, _ in t.calls if u.startswith("https://example.test/")]
    assert len(urls) == len(settings.active_sites)
    assert "t=tok" in urls[0] and "h=" in urls[0]
    f = json.loads((settings.home / "export" / "forecast.json").read_text(encoding="utf-8"))
    refs = f["sites"][0]["references"]
    assert [x["label"] for x in refs["links"]][:2] == ["meteoblue 7 日", "meteoblue 多模式"]
    assert refs["images"][0]["provider"] == "meteograms" and refs["images"][0]["src"].endswith(".png")
    out = publish.build_site(settings)
    assert (out / refs["images"][0]["src"]).exists()
    again = references.refresh(settings, t, [])
    assert len([u for u, _ in t.calls if u.startswith("https://example.test/")]) == len(urls)
    assert again[settings.active_sites[0].id][0]["src"] == refs["images"][0]["src"]


def test_backfill_uses_archived_runs_without_lookahead(settings, conn, capsys):
    assert backfill.main(["--days", "2"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert [r.get("predictions", 0) > 0 for r in report["results"]] == [True, True]
    rows = conn.execute("SELECT issue_time, origin, p, p_source FROM prediction").fetchall()
    assert rows and {r["origin"] for r in rows} == {"hindcast"}
    assert all(r["p"] is None and r["p_source"] == "index" for r in rows)
    for r in report["results"]:
        issue = timeutil.parse_iso(r["issue"])
        run = timeutil.parse_iso(r["run"] + "+00:00")
        assert run <= issue - 8 * 3600
        assert timeutil.to_utc(run).hour in (0, 6, 12, 18)
    kinds = {r[0] for r in conn.execute("SELECT DISTINCT kind FROM nwp_run WHERE status='ok'")}
    assert {"hc_site", "hc_path", "hc_aq"} <= kinds
    assert backfill.main(["--days", "2"]) == 0
    again = json.loads(capsys.readouterr().out)
    assert all(r.get("skipped") == "exists" for r in again["results"])
    f = publish.build_forecast(conn, settings, timeutil.parse_iso(NOW), [])
    assert f["sites"] == [] and f["issue_time"] is None


def test_backfill_falls_back_when_date_range_rejected(settings, conn, monkeypatch):
    t = NoDateRangeTransport()
    monkeypatch.setattr("skyglow.ingest.transport.make_transport", lambda: t)
    day = (datetime.fromisoformat(NOW).date() - timedelta(days=1)).isoformat()
    assert backfill.main(["--start", day, "--end", day]) == 0
    runs = [p for u, p in t.calls if "single-runs" in u]
    assert any("start_date" in p for p in runs) and any("start_date" not in p and "run" in p for p in runs)
    assert conn.execute("SELECT COUNT(*) FROM prediction WHERE origin='hindcast'").fetchone()[0] > 0


def make_photo(path, when: datetime, lat: float, lon: float) -> None:
    from PIL import Image
    from PIL.TiffImagePlugin import IFDRational

    def dms(x: float):
        d = int(x)
        m = int((x - d) * 60)
        s = round(((x - d) * 60 - m) * 60 * 100)
        return (IFDRational(d), IFDRational(m), IFDRational(s, 100))

    im = Image.new("RGB", (8, 8), (220, 90, 40))
    exif = Image.Exif()
    sub = exif.get_ifd(0x8769)
    sub[36867] = when.strftime("%Y:%m:%d %H:%M:%S")
    sub[36881] = "+08:00"
    gps = exif.get_ifd(0x8825)
    gps[1], gps[2], gps[3], gps[4] = "N", dms(lat), "E", dms(lon)
    im.save(path, exif=exif)


def test_import_photos_matches_site_and_sunset(settings, conn, tmp_path):
    site = next(s for s in settings.sites if s.id == "bali_ferry")
    day = date(2026, 11, 17)
    ss = sun.sun_event(site.lat, site.lon, site.elev_m, day, "sunset")
    folder = tmp_path / "photos"
    folder.mkdir()
    for i, minutes in enumerate((5, 12, 20)):
        make_photo(folder / f"ss{i}.jpg", timeutil.to_local(ss + minutes * 60).replace(tzinfo=None), site.lat, site.lon)
    make_photo(folder / "noon.jpg", datetime(2026, 11, 17, 12, 0), site.lat, site.lon)
    make_photo(folder / "far.jpg", timeutil.to_local(ss + 600).replace(tzinfo=None), 24.0, 120.6)
    rows = import_photos.scan(settings, folder, 3.0)
    assert len(rows) == 1
    r = rows[0]
    assert (r["site_id"], r["phenomenon"], r["date"], r["n_photos"]) == ("bali_ferry", "FIRE_SS", "2026-11-17", 3)
    assert r["peak_ts"] == ss + 12 * 60
    assert import_photos.insert_labels(conn, rows, timeutil.parse_iso(NOW)) == 1
    lab = conn.execute("SELECT * FROM label WHERE source='exif'").fetchone()
    assert lab["positive_only"] == 1 and lab["occurred"] == 1 and lab["window_id"] == "bali_ferry|FIRE_SS|2026-11-17"


def test_preflight_probes_single_runs_and_backfill_follows_it(settings, conn, monkeypatch, capsys):
    rep = preflight.run(settings, conn, SyntheticTransport(), timeutil.parse_iso(NOW), with_meteoblue=False)
    assert rep["single_runs"]["ok"] and rep["single_runs"]["date_range"] is True
    t = NoDateRangeTransport()
    rep = preflight.run(settings, conn, t, timeutil.parse_iso(NOW), with_meteoblue=False)
    assert rep["single_runs"]["ok"] and rep["single_runs"]["date_range"] is False
    assert "HTTP 400" in rep["single_runs"]["date_range_error"]
    hourly(settings, conn, SyntheticTransport(), "2026-11-19T10:17:00+08:00")
    assert preflight.latest(conn)["single_runs"]["date_range"] is False
    monkeypatch.setattr("skyglow.ingest.transport.make_transport", lambda: t)
    n_probe = len(t.calls)
    assert backfill.main(["--start", "2026-11-10", "--end", "2026-11-10"]) == 0
    assert json.loads(capsys.readouterr().out)["results"][0]["predictions"] > 0
    runs = [p for u, p in t.calls[n_probe:] if "single-runs" in u]
    assert runs and all("start_date" not in p for p in runs)


def test_reference_template_keeps_json_braces(settings):
    site = settings.active_sites[0]
    tpl = 'https://example.test/getMeteogram/{"token":"{token}","latitude":"{lat}","longitude":"{lon}","title":"{name}"}'
    url = references.fill(tpl, site, "abc")
    assert url.startswith('https://example.test/getMeteogram/{"token":"abc","latitude":"25.1588"')
    assert '"longitude":"121.4352"' in url and "{lat}" not in url


def test_meteoblue_images_use_documented_endpoint(settings, conn, monkeypatch):
    monkeypatch.setenv("METEOBLUE_API_KEY", "k")
    settings.models["references"]["meteoblue_images"]["enabled"] = True
    t = SyntheticTransport()
    out = references.refresh(settings, t, [])
    calls = [(u, p) for u, p in t.calls if "/images/" in u]
    assert calls and all(u == "https://my.meteoblue.com/images/meteogram" for u, _ in calls)
    assert set(calls[0][1]) == {"lat", "lon", "asl", "apikey"}
    first = out[settings.active_sites[0].id][0]
    assert first["provider"] == "meteoblue" and first["link"].startswith("https://www.meteoblue.com/")
