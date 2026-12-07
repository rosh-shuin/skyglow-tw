"""Short-range cloud-sea model (skyglow.nowcast): satellite reading over range requests, the per-spot satellite
features, the as-published model inputs, the per-lead model and its checks, and the data it is trained on."""
from __future__ import annotations

import io
import json
import math
import re
from dataclasses import dataclass

import numpy as np
import pytest

from skyglow import db, maintenance, publish, timeutil
from skyglow.nowcast import model as mdl
from skyglow.nowcast import nwp, run, sat


@dataclass
class Spot:
    id: str
    lat: float
    lon: float
    elev_m: float


def _window(lat0=23.8, lon0=120.8, n=41, step=0.02):
    la = lat0 + step * (n // 2) - step * np.arange(n)[:, None] * np.ones((1, n))
    lo = lon0 - step * (n // 2) + step * np.arange(n)[None, :] * np.ones((n, 1))
    return sat.Window(0, n, 0, n, la, lo)


def test_satellite_features_and_label():
    win = _window()
    spot = Spot("a", 23.8, 120.8, 2000.0)
    g = sat.geometry(win, [spot], 10.0, 30.0)[0]
    assert len(g.inner) > 20 and len(g.ring) > len(g.inner)
    cfg = dict(sat.DEFAULTS)
    # a deck at 1,200 m everywhere, the spot's own pixel clear: a sea of clouds below
    top = np.full(win.lat.shape, 1200.0)
    mask = np.full(win.lat.shape, 3, dtype=np.int8)
    top.flat[g.nearest], mask.flat[g.nearest] = np.nan, 0
    f = sat.site_features(top, mask, g, cfg)
    assert f["f_below"] > 0.9 and f["gap_m"] == 800.0 and f["state"] == sat.STATE["clear"]
    assert sat.label(f, cfg) == 1
    # high cloud over it: hidden, not "no"
    mask = np.full(win.lat.shape, 3, dtype=np.int8)
    f = sat.site_features(np.full(win.lat.shape, 9000.0), mask, g, cfg)
    assert f["f_high"] > 0.9 and sat.label(f, cfg) is None
    # cloud at the spot's level: no view
    f = sat.site_features(np.full(win.lat.shape, 2100.0), mask, g, cfg)
    assert sat.label(f, cfg) == 0 and f["state"] == sat.STATE["level"]
    # clear sky: no deck
    f = sat.site_features(np.full(win.lat.shape, np.nan), np.zeros(win.lat.shape, dtype=np.int8), g, cfg)
    assert f["f_cloud"] == 0.0 and sat.label(f, cfg) == 0


def test_approx_pixel_puts_taiwan_west_of_the_subpoint():
    r, c = sat.approx_pixel(24.0, 121.0)
    r0, c0 = sat.approx_pixel(0.0, sat.SUB_LON)
    assert abs(r0 - 2749.5) < 1 and abs(c0 - 2749.5) < 1      # the sub-satellite point is the centre
    assert r < r0 and c < c0                                   # north and west of it
    assert 1300 < r < 1800 and 1600 < c < 2000                 # where the real files have Taiwan (rows 1419-1608, cols 1723-1860)


class _FakeS3:
    """Serves in-memory files by key: a bucket listing for a prefix, HEAD and ranged GET."""

    def __init__(self, files: dict[str, bytes]):
        self.files = files
        self.ranges = 0

    class R:
        def __init__(self, status, content=b"", headers=None):
            self.status_code, self.content, self.headers = status, content, headers or {}

        def raise_for_status(self):
            if self.status_code >= 400:
                raise RuntimeError(self.status_code)

    def head(self, url, timeout=None):
        key = url.split(".com/", 1)[1]
        body = self.files.get(key)
        return self.R(404) if body is None else self.R(200, headers={"Content-Length": str(len(body))})

    def get(self, url, params=None, headers=None, timeout=None):
        if params and params.get("list-type"):
            keys = [k for k in self.files if k.startswith(params["prefix"])]
            xml = "<ListBucketResult xmlns=\"http://s3.amazonaws.com/doc/2006-03-01/\">" + "".join(
                f"<Contents><Key>{k}</Key><Size>{len(self.files[k])}</Size></Contents>" for k in keys) + "</ListBucketResult>"
            return self.R(200, xml.encode())
        key = url.split(".com/", 1)[1]
        a, b = map(int, re.match(r"bytes=(\d+)-(\d+)", headers["Range"]).groups())
        self.ranges += 1
        return self.R(206, self.files[key][a:b + 1])


def _full_disk_files(tmp_path):
    """Two NetCDF-4 files on the 5500 x 5500 grid with 200 x 200 gzip chunks, like NOAA's, with values only around
    Taiwan: a deck at 900 m over the west half of the window, clear to the east."""
    h5py = pytest.importorskip("h5py")
    lat0, lon0, lat1, lon1 = sat.DEFAULTS["bbox"]
    ra, ca = sat.approx_pixel(lat1, lon0)
    rb, cb = sat.approx_pixel(lat0, lon1)
    r0, r1, c0, c1 = int(ra) - 60, int(rb) + 60, int(ca) - 60, int(cb) + 60
    rows = np.arange(r0, r1)[:, None]
    cols = np.arange(c0, c1)[None, :]
    lat = (lat1 + (rows - ra) * (lat0 - lat1) / (rb - ra)) * np.ones((1, c1 - c0))
    lon = (lon0 + (cols - ca) * (lon1 - lon0) / (cb - ca)) * np.ones((r1 - r0, 1))
    top = np.where(lon < 120.9, 900.0, -999.0)
    mask = np.where(lon < 120.9, 3, 0).astype(np.int8)
    out = {}
    for name, sets in (("CHGT", {"Latitude": lat, "Longitude": lon, "CldTopHght": top}), ("CMSK", {"CloudMask": mask})):
        path = tmp_path / f"{name}.nc"
        with h5py.File(path, "w") as h:
            for var, arr in sets.items():
                fill = -128 if arr.dtype == np.int8 else -999.0
                ds = h.create_dataset(var, shape=(5500, 5500), dtype=arr.dtype if arr.dtype == np.int8 else "f4",
                                      chunks=(200, 200), compression="gzip", fillvalue=fill)
                ds[r0:r1, c0:c1] = arr
                # the rest of the disk: data the reader must not download
                far = np.random.default_rng(0).random((400, 400)) * 100
                ds[4000:4400, 4000:4400] = far.astype(ds.dtype) if arr.dtype != np.int8 else (far % 3).astype(np.int8)
        out[name] = path.read_bytes()
    return out


def test_extract_reads_only_the_chunks_around_taiwan(tmp_path):
    files = _full_disk_files(tmp_path)
    hour = timeutil.parse_iso("2026-12-05T20:00:00+08:00")
    prefix = "AHI-L2-FLDK-Clouds/2026/12/05/1200/"
    store = {prefix + "AHI-CHGT_v1r1_h09_s202612051200207_e1_c1.nc": files["CHGT"],
             prefix + "AHI-CMSK_v1r1_h09_s202612051200207_e1_c1.nc": files["CMSK"]}
    fake = _FakeS3(store)
    spots = [Spot("west", 23.5, 120.7, 1500.0), Spot("east", 23.5, 121.5, 1500.0)]
    feats, win, geoms, st = sat.extract(fake, hour, spots, {**sat.DEFAULTS, "block_kb": 16})
    assert st["scan_ts"] == hour and win is not None
    assert sat.label(feats["west"]) == 1 and feats["west"]["gap_m"] == 600.0
    assert sat.label(feats["east"]) == 0
    total = sum(len(v) for v in files.values())
    assert st["bytes"] < total / 2      # range requests around Taiwan, not the whole files
    # an hour with no scan in the archive
    assert sat.extract(fake, hour + 3600, spots, dict(sat.DEFAULTS))[3].get("missing")


def test_rh_at_and_run_features():
    assert nwp.rh_at([100, 800, 1500], [90, 60, 30], 450) == 75.0
    assert nwp.rh_at([100, 800, 1500], [90, 60, None], 2000) == 60.0     # above the top known level: that level
    assert nwp.rh_at([None, None], [1, 2], 0) is None
    t0 = timeutil.parse_iso("2026-12-05T06:00:00Z")
    times = [t0 - 6 * 3600 + k * 3600 for k in range(48)]
    data = {f"geopotential_height_{p}hPa": [z] * 48 for p, z in zip(nwp.LEVELS, (100, 760, 1480, 3000, 4300))}
    data.update({f"relative_humidity_{p}hPa": [r] * 48 for p, r in zip(nwp.LEVELS, (95, 90, 50, 30, 20))})
    data["cloud_cover_low"] = [40] * 48
    from skyglow.ingest.openmeteo import Series

    first, feats = nwp.run_features(Series(times, data), 1200.0, t0)
    assert first == t0 and len(feats["rh_site"]) == nwp.HOURS
    assert feats["rh_below"][0] == pytest.approx(90 - 40 * (800 - 760) / 720, abs=0.1)
    assert feats["lcc"][0] == 40.0
    assert feats["rh_site"][-1] is None or feats["rh_site"][41 - 6] is not None


def _markov(rng, n, stay1=0.8, start1=0.03):
    s = np.zeros(n)
    for i in range(1, n):
        s[i] = rng.random() < (stay1 if s[i - 1] else start1)
    return s


def _synthetic(S=6, days=24, seed=1):
    rng = np.random.default_rng(seed)
    H = days * 24
    cond = np.stack([_markov(rng, H) for _ in range(S)])
    down = np.where(cond == 1, 98.0, 80.0 + 10 * rng.random((S, H)))
    up = np.where(cond == 1, 60.0, 70.0 + 20 * rng.random((S, H)))
    st = {"down_rh": down, "up_rh": up, "down_t": np.full((S, H), 15.0), "up_t": np.full((S, H), 10.0)}
    c, ok, wet = mdl.station_truth(st, dict(mdl.DEFAULTS))
    st.update(cond=c, dz=np.full(S, 800.0), ok=ok, wet=wet)
    sat_arr = {f: np.full((S, H), np.nan) for f in mdl.SAT_FIELDS}
    y = c.copy()
    src = np.where(np.isnan(y), 0, 1).astype(np.int8)
    return mdl.Data([f"s{i}" for i in range(S)], 1_796_000_400, st, sat_arr, y, src, np.array([], dtype=np.int64), {}, 5.5)


def test_model_learns_persistence_and_reports_unseen_days():
    d = _synthetic()
    cfg = {**mdl.DEFAULTS, "leads": 6, "folds": 4, "min_pos": 5, "min_rows": 50}
    m = mdl.train(d, cfg, log=lambda *_: None)
    one, six = m["leads"]["1"]["model"], m["leads"]["6"]["model"]
    assert one["auc"] > 0.85 and one["bss"] > 0.2             # an hour ahead the current state says a lot
    assert six["auc"] < one["auc"]                             # less six hours ahead
    assert one["n"] > 1000 and one["said"] >= 1 and 0 <= one["hit"] <= 1
    assert [b["n"] for b in one["bins"]] and sum(b["n"] for b in one["bins"]) == one["n"]
    assert sum(b["k"] for b in one["bins"]) == one["pos"]
    lead1 = m["leads"]["1"]
    assert lead1["use"] == "model" and lead1["bss_range"][0] > 0 and lead1["l2"] in cfg["l2_grid"]
    assert m["leads"]["1"]["climatology"]["bss"] == 0.0
    X, _, _, _ = mdl.design(d, 1, None, np.array([d.hours - 2]))
    p, pc, used = mdl.predict_lead(m, 1, X[:, 0, :], np.arange(len(d.sites)))
    assert used == "model" and p.shape == pc.shape and not np.allclose(p, pc)
    now = d.st["cond"][:, d.hours - 2]
    assert np.all(p[now == 1] > p[now == 0].max() if (now == 0).any() and (now == 1).any() else True)
    strict = mdl.train(d, {**cfg, "leads": 1, "gate_min": 0.99}, log=lambda *_: None)   # skill too small to count
    assert strict["leads"]["1"]["use"] == "clim" and strict["leads"]["1"]["bss_range"][0] > 0


def test_without_signal_the_page_shows_climatology():
    d = _synthetic(seed=5)
    rng = np.random.default_rng(11)
    noise = (rng.random(d.y.shape) < 0.08).astype(float)     # truth unrelated to every input
    d = mdl.Data(d.sites, d.h0, d.st, d.sat, noise, np.ones_like(d.src), d.runs, d.nwp, d.lag_h)
    cfg = {**mdl.DEFAULTS, "leads": 3, "folds": 4, "min_pos": 5, "min_rows": 50, "boot": 300}
    m = mdl.train(d, cfg, log=lambda *_: None)
    for h in ("1", "2", "3"):
        lead = m["leads"][h]
        assert lead["use"] == "clim", (h, lead["model"]["bss"], lead["bss_range"])
        assert lead["bss_range"][0] <= 0 and lead["l2"] in cfg["l2_grid"]
    X, _, _, _ = mdl.design(d, 1, None, np.array([d.hours - 2]))
    p, pc, used = mdl.predict_lead(m, 1, X[:, 0, :], np.arange(len(d.sites)))
    assert used == "clim" and np.all((pc > 0) & (pc < 0.3))


def test_learns_from_chosen_hours_and_checks_each_page_on_its_own():
    d = _synthetic(seed=2)
    S, H = d.y.shape
    hour = (d.h0 // 3600 + np.arange(H) + 8) % 24
    night = np.broadcast_to((hour >= 17) | (hour <= 8), (S, H)).copy()
    dawn = np.broadcast_to((hour >= 5) & (hour <= 8), (S, H)).copy()
    dawn[1:] = False                                           # one spot only: few cases to check against
    cfg = {**mdl.DEFAULTS, "leads": 2, "folds": 4, "min_pos": 5, "min_rows": 50, "boot": 200}
    m = mdl.train(d, cfg, log=lambda *_: None, learn=night, pages={"GLAZE": night, "SEA": dawn})
    one = m["leads"]["1"]
    X0, y0, _, I = mdl.design(d, 1, None)
    learnable = (~np.isnan(y0) & night[:, np.minimum(I + 1, H - 1)]).sum()
    assert one["model"]["n"] <= learnable and one["model"]["n"] > 0.9 * learnable
    assert one["pages"]["GLAZE"]["model"]["n"] == one["model"]["n"]          # the same hours, every spot
    sea = one["pages"]["SEA"]
    assert sea["model"]["n"] < one["model"]["n"] / 3
    if sea["model"]["pos"] < cfg["gate_min_pos"]:
        assert sea["use"] == "clim" and sea["why"] == "few" and sea["bss_range"] is None
    assert one["pages"]["GLAZE"]["use"] in ("model", "clim") and m["pages"] == ["GLAZE", "SEA"]


def test_page_hours_follow_sunrise_and_sunset():
    from types import SimpleNamespace
    from skyglow.nowcast import hours
    site = SimpleNamespace(lat=24.05, lon=121.17, elev_m=2000.0, phenomena=["SEA", "GLAZE"], id="x")
    t0 = timeutil.parse_iso("2026-12-08T00:00:00+08:00")
    sea = hours.page_hours(site, t0, 24, "SEA", (-1, 2))
    glaze = hours.page_hours(site, t0, 24, "GLAZE", (-1, 2))
    assert list(np.flatnonzero(sea)) == [5, 6, 7, 8]           # sunrise about 06:20: 05:20-08:20
    assert list(np.flatnonzero(glaze)) == [0, 1, 2, 3, 4, 5, 6] + list(range(17, 24))   # sunset about 17:10
    learn, pages = hours.masks([site], ["x"], t0, 24, (-1, 2))
    assert learn[0].sum() == 16 and pages["SEA"][0].sum() == 4 and pages["GLAZE"][0].sum() == 14


def test_boot_bss_and_blocks():
    dv = np.repeat(np.arange(10), 5)
    fold, k = mdl.blocks(dv, 4)
    assert k == 4 and all(len(set(dv[fold == f])) in (2, 3) for f in range(4))
    assert all(np.all(np.diff(np.flatnonzero(fold == f)) == 1) for f in range(4))   # consecutive days
    y = (np.arange(50) % 5 == 0).astype(float)
    good, clim = np.where(y == 1, 0.8, 0.05), np.full(50, 0.2)
    lo, hi = mdl.boot_bss(y, good, clim, dv, 500, 0.1)
    assert 0 < lo <= hi
    lo2, hi2 = mdl.boot_bss(y, clim, clim, dv, 500, 0.1)
    assert lo2 == hi2 == 0.0


def test_pair_stations_keep_the_record_nearest_each_hour(settings, conn):
    now = timeutil.parse_iso("2026-12-06T21:30:00+08:00")
    old = now - 20 * 86400
    old -= old % 3600
    db.set_meta(conn, "cwa_obs_status", db.dumps({"sites": {"x": {"up": {"id": "U1"}, "down": {"id": "D1"}}}}))
    rows = []
    for sid in ("D1", "U1", "Z9"):
        for off in (-600, 0, 600, 1800, 3000):           # :50 before, :00, :10, :30, :50
            rows.append((sid, old + off, "O-A0001-001", db.dumps({"rh": 90})))
    rows.append(("D1", old + 7200 + 1200, "O-A0001-001", db.dumps({"rh": 91})))   # an hour fetched only at :20
    rows.append(("D1", now - 3600, "O-A0001-001", db.dumps({"rh": 92})))          # recent: untouched
    conn.executemany("INSERT INTO obs(station_id, ts, source, data) VALUES (?,?,?,?)", rows)
    conn.commit()
    maintenance.prune(conn, settings, now)
    left = {(r[0], r[1] - old) for r in conn.execute("SELECT station_id, ts FROM obs WHERE station_id IN ('D1','U1','Z9')")}
    assert ("D1", 0) in left and ("U1", 0) in left and ("D1", 3000) in left and ("D1", 8400) in left
    assert not any(sid == "Z9" for sid, _ in left)            # not a pair station: gone after obs_days
    assert {off for sid, off in left if sid == "U1"} == {0, 3000}   # :00 for its hour, :50 nearest the next hour
    assert ("D1", now - 3600 - old) in left


def test_station_truth_drops_chronically_wet_pairs():
    S, H = 2, 100
    st = {"down_rh": np.vstack([np.full(H, 99.0), np.r_[np.full(10, 99.0), np.full(H - 10, 85.0)]]),
          "up_rh": np.full((S, H), 60.0)}
    cond, ok, wet = mdl.station_truth(st, dict(mdl.DEFAULTS))
    assert list(ok) == [False, True] and wet[0] == 1.0 and wet[1] == 0.1
    assert cond[1, :10].tolist() == [1.0] * 10 and cond[1, 10] == 0.0


def test_auc_counts_ties_half():
    y = np.array([0, 0, 1, 1])
    assert mdl.auc(y, np.array([0.1, 0.4, 0.4, 0.9])) == pytest.approx(0.875)


def test_train_and_predict_from_the_database(settings, conn):
    spots = run.sites_of(settings)
    assert spots, "the recorded north-tip spots include cloud-sea spots"
    spot = spots[0]
    now = timeutil.parse_iso("2026-11-28T09:17:00+08:00")
    start = now - 12 * 86400
    start -= start % 3600
    picks = {spot.id: {"up": {"id": "U1", "elev_m": spot.elev_m + 100}, "down": {"id": "D1", "elev_m": spot.elev_m - 600}}}
    db.set_meta(conn, "cwa_obs_status", db.dumps({"sites": picks}))
    rng = np.random.default_rng(3)
    state = _markov(rng, 12 * 24 + 1, stay1=0.85, start1=0.08)
    for k, wet in enumerate(state):
        ts = start + k * 3600
        conn.execute("INSERT INTO obs(station_id, ts, source, data) VALUES (?,?,?,?)",
                     ("D1", ts, "O-A0001-001", db.dumps({"rh": 99 if wet else 80, "t": 14.0})))
        conn.execute("INSERT INTO obs(station_id, ts, source, data) VALUES (?,?,?,?)",
                     ("U1", ts, "O-A0001-001", db.dumps({"rh": 55 if wet else 75, "t": 12.0})))
        conn.execute("INSERT INTO nowcast_sat(site_id, ts, n, f_cloud, f_below, f_level, f_high, f_unk, r_below, r_high)"
                     " VALUES (?,?,?,?,?,?,?,?,?,?)", (spot.id, ts, 50, 0.5, 0.4 if wet else 0.0, 0.0, 0.1, 0.0, 0.2, 0.1))
    conn.commit()
    d = run.load_data(conn, settings, [spot.id], "dwd_icon_seamless", 5.5)
    assert d.hours >= 12 * 24 and np.nansum(d.y) == state.sum()
    assert d.st["ok"][0] and (d.src[0] == 1).sum() == len(state)
    settings.scoring.setdefault("nowcast", {}).setdefault("model", {}).update(min_pos=5, min_rows=50, leads=3, folds=3)
    res = run.train(conn, settings, now, log=lambda *_: None)
    assert res.get("leads") == 3, res
    model = json.loads(db.get_meta(conn, run.MODEL_KEY))
    assert model["sites"] == [s.id for s in spots] and model["truth"]["station"] == len(state)
    pred = run.predict_now(conn, settings, now)
    assert pred["predictions"] >= 3, pred
    rows = conn.execute("SELECT lead_h, p, basis FROM nowcast_pred WHERE site_id=? ORDER BY lead_h", (spot.id,)).fetchall()
    assert [r[0] for r in rows] == [1, 2, 3] and all(0 <= r[1] <= 1 for r in rows)
    assert all(r[2] in ("model", "clim") for r in rows)
    assert conn.execute("SELECT COUNT(*) FROM nowcast_pred WHERE p_clim IS NULL").fetchone()[0] == 0
    items, meta = publish.nowcast_items(conn)
    assert meta["available"] and set(meta["leads"]) == {"1", "2", "3"} and items[spot.id][0]["lead"] == 1
    lead1 = meta["leads"]["1"]
    assert lead1["use"] in ("model", "clim") and items[spot.id][0]["basis"] == rows[0][2]
    assert sum(b["n"] for b in lead1["bins"]) == lead1["n"] and all("k" in b for b in lead1["bins"])
    assert model["truth"]["learn"] < model["truth"]["station"]                 # daytime answers are not learned from
    from skyglow.nowcast import hours
    for page in [p for p in ("SEA", "GLAZE") if p in spot.phenomena]:
        assert set(meta["pages"][page]) == {"1", "2", "3"}
        shown = publish.nowcast_for_page(spot, items[spot.id], meta, page, (-1, 2))
        t0 = items[spot.id][0]["ts"]
        keep = hours.page_hours(spot, t0, 3, page, (-1, 2))
        assert [x["ts"] for x in shown] == [x["ts"] for x in items[spot.id] if keep[(x["ts"] - t0) // 3600]]
        for x in shown:
            raw = next(r for r in items[spot.id] if r["ts"] == x["ts"])
            want = raw["p"] if meta["pages"][page][str(x["lead"])]["use"] == "model" else raw["p_clim"]
            assert x["p"] == round(want, 3) and x["basis"] == meta["pages"][page][str(x["lead"])]["use"]
        assert publish.nowcast_page_meta(meta, page)["leads"] == meta["pages"][page]
