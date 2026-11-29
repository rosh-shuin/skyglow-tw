"""Camera registry: discovery of official CCTV near each site, one-time approval, URL refresh.

    python -m skyglow.cameras discover [--radius-km 3] [--site s24137_121275] [--around 24.13,121.27]
    python -m skyglow.cameras approve CCTV-26-014A-031-001 --site wuling --use SEA,GLAZE,FIRE_SR
    python -m skyglow.cameras list
    python -m skyglow.cameras remove CCTV-26-014A-031-001
    python -m skyglow.cameras refresh

Approved cameras live in config/cameras_approved.json (committed to the repository), next to the manual list in
config/cameras.yaml. Raw images are never published; camera_candidates.json carries an encrypted thumbnail only when
a viewing key (SKYGLOW_VIEW_KEY) is configured.
"""
from __future__ import annotations

import argparse
import csv
import html
import json
import math
import os
import shutil
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

from . import crypto, settings as settings_mod, timeutil
from .geo import sun
from .ingest import cctv
from .label import image_features
from .mathutil import haversine_km

APPROVED = "cameras_approved.json"
LIST_CACHE = "cctv_list.xml"
FIRE = ("FIRE_SS", "FIRE_SR")
ALL_USES = ("FIRE_SS", "FIRE_SR", "SEA", "GLAZE")


def cfg(settings) -> dict:
    return settings.camera_cfg or {}


def approved_path(settings) -> Path:
    """Approved cameras are committed to the repository (config/cameras_approved.json), because a GitHub-hosted
    runner keeps nothing between runs. SKYGLOW_CAMERAS_APPROVED overrides the location (tests)."""
    env = os.environ.get("SKYGLOW_CAMERAS_APPROVED")
    return Path(env) if env else settings.root / "config" / APPROVED


def load_approved(settings) -> list[dict]:
    path = approved_path(settings)
    if not path.exists():
        legacy = settings.home / APPROVED  # older self-hosted installs kept the list in SKYGLOW_HOME
        if not legacy.exists():
            return []
        path = legacy
    return json.loads(path.read_text(encoding="utf-8")).get("cameras", [])


def save_approved(settings, cams: list[dict]) -> Path:
    path = approved_path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"cameras": cams}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return path


def load_all(settings) -> list[dict]:
    """Configured cameras plus approved ones. An approval of a camera that is already configured for the same spot
    (same THB id) adds its uses to that entry instead of a second camera, which would grab every picture twice."""
    cams = [dict(c) for c in settings.cameras]
    for c in load_approved(settings):
        same_id = [i for i, x in enumerate(cams) if x["id"] == c["id"]]
        same_view = [i for i, x in enumerate(cams) if c.get("cctv_id") and x.get("cctv_id") == c.get("cctv_id")
                     and x.get("site_id") == c.get("site_id")]
        if same_id:
            cams[same_id[0]] = c
        elif same_view:
            x = cams[same_view[0]]
            if x.get("use") is not None and c.get("use") is not None:
                x["use"] = list(dict.fromkeys(list(x["use"]) + list(c["use"])))
            x.setdefault("approved_at", c.get("approved_at"))
        else:
            cams.append(c)
    return cams


def active(cam: dict) -> bool:
    return cam.get("capture", "none") not in ("none", None)


def uses(cam: dict) -> set[str]:
    u = cam.get("use")
    return set(FIRE) if u is None else set(u)


def interval_s(settings, cam: dict, phenomenon: str) -> int:
    own = cam.get("interval_s")
    if isinstance(own, dict):
        own = own.get(phenomenon) or own.get("FIRE" if phenomenon in FIRE else phenomenon)
    if own:
        return int(own)
    table = (cfg(settings).get("capture") or {}).get("intervals_s") or {}
    return int(table.get("FIRE" if phenomenon in FIRE else phenomenon, 120))


def transport_opener(transport):
    """Adapter so pipeline code fetches through the session transport (tests swap it out)."""
    def opener(url: str, timeout: float):
        content, ctype = transport.get_bytes(url, None)
        return ctype or "", [content], None
    return opener


def download(url: str, timeout: float, opener=None) -> bytes:
    _, chunks, close = (opener or cctv.requests_opener)(url, timeout)
    try:
        return b"".join(chunks)
    finally:
        if close:
            close()


def thb_records(settings, opener=None, max_age_h: float = 24.0, force: bool = False) -> list[dict]:
    src = (cfg(settings).get("sources") or {}).get("thb") or {}
    path = settings.home / LIST_CACHE
    stale = force or not path.exists() or time.time() - path.stat().st_mtime > max_age_h * 3600
    if stale:
        data = download(src["list_url"], float(src.get("timeout_s", 60)), opener)
        cctv.parse_list(data)
        path.write_bytes(data)
    return cctv.parse_list(path.read_bytes())


def resolve(settings, cam: dict, opener=None) -> tuple[str, str]:
    method = cam.get("capture", "none")
    if method == "thb":
        rec = next((r for r in thb_records(settings, opener) if r["id"] == cam["cctv_id"]), None)
        if rec is None:
            raise RuntimeError(f"{cam['cctv_id']} is no longer in the 公路局 CCTV list")
        if rec.get("snapshot_url"):
            return "snapshot", rec["snapshot_url"]
        if rec.get("stream_url"):
            return "mjpeg", rec["stream_url"]
        raise RuntimeError(f"{cam['cctv_id']} has no image URL")
    if method == "snapshot_url":
        return "snapshot", cam["snapshot_url"]
    if method == "mjpeg":
        return "mjpeg", cam["stream"]
    if method == "folder":
        return "folder", cam["folder"]
    if method == "ffmpeg":
        if _is_youtube(cam["stream"]):
            raise ValueError("YouTube 依服務條款不得自動擷取；請改用官方快照網址或自有鏡頭")
        return "ffmpeg", cam["stream"]
    raise RuntimeError(f"capture method {method!r} is disabled")


def _is_youtube(url: str) -> bool:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host == "youtu.be" or host == "youtube.com" or host.endswith(".youtube.com")


def grab_bytes(settings, cam: dict, now: float, opener=None) -> bytes:
    kind, target = resolve(settings, cam, opener)
    timeout = float((cfg(settings).get("capture") or {}).get("timeout_s", 15))
    if kind in ("snapshot", "mjpeg"):
        return cctv.fetch_image(target, timeout, opener)
    if kind == "folder":
        p = cctv.newest_in_folder(target, now, float(cam.get("max_age_s", 300)))
        if p is None:
            raise RuntimeError(f"no image newer than {cam.get('max_age_s', 300)} s in {target}")
        return p.read_bytes()
    # ffmpeg: one frame from an HLS / RTSP stream you are allowed to read (e.g. your own IP camera).
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found on PATH")
    out = subprocess.run([ffmpeg, "-loglevel", "error", "-i", target, "-frames:v", "1", "-f", "image2",
                          "-c:v", "mjpeg", "pipe:1"], capture_output=True, timeout=60, check=True)
    if cctv.image_kind(out.stdout) is None:
        raise RuntimeError("ffmpeg returned no image")
    return out.stdout


COMPASS = ("北", "東北", "東", "東南", "南", "西南", "西", "西北")


def bearing_deg(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Initial bearing from point 1 to point 2, degrees clockwise from north."""
    p1, p2, dl = math.radians(lat1), math.radians(lat2), math.radians(lon2 - lon1)
    x = math.sin(dl) * math.cos(p2)
    y = math.cos(p1) * math.sin(p2) - math.sin(p1) * math.cos(p2) * math.cos(dl)
    return (math.degrees(math.atan2(x, y)) + 360.0) % 360.0


def compass(deg: float) -> str:
    return COMPASS[int(((deg % 360) + 22.5) // 45) % 8]


def candidate_uses(site, score: float | None, mean_v: float | None, sun_alt: float) -> tuple[list[str], str]:
    """Boxes pre-ticked on the approval page, plus a hint. Only a hint: the person decides from the picture."""
    if score is None or mean_v is None:
        return [], "沒有影像"
    if sun_alt <= 0:
        return [], "夜間畫面：白天再執行一次，才看得出鏡頭方向"
    if mean_v < 0.1:
        return [], "白天畫面幾乎全黑：可能故障或鏡頭被遮住"
    if score < 0.25:
        return [], "畫面上方看不到天空：多半只拍路面"
    out = [p for p in FIRE if p in site.phenomena]
    out += [p for p in ("SEA", "GLAZE") if p in site.phenomena]
    return out, "看得到天空；請確認方向：朝西才留日落、朝東才留朝燒，看得到山谷才留雲海、看得到山下燈光才留琉璃光"


def discover(settings, site_ids=None, around=None, radius_km=None, limit=None, opener=None, now=None,
             sleep_s=None) -> dict:
    dcfg = cfg(settings).get("discovery") or {}
    radius_km = float(radius_km or dcfg.get("radius_km", 8))
    limit = int(limit or dcfg.get("max_candidates_per_site", 12))
    min_per_site = int(dcfg.get("min_per_site", 3))
    max_radius = float(dcfg.get("max_radius_km", 40))
    sleep_s = float(dcfg.get("polite_delay_s", 1.0) if sleep_s is None else sleep_s)
    now = now or timeutil.now_ts()
    records = thb_records(settings, opener, force=True)
    targets = []
    if around:
        lat, lon = around
        targets.append(("around", lat, lon, None))
    for site in settings.sites:  # only coordinates are needed, so terrain attributes need not exist yet
        if site_ids and site.id not in site_ids:
            continue
        targets.append((site.id, site.lat, site.lon, site))
    folder = settings.home / "camera_candidates"
    folder.mkdir(parents=True, exist_ok=True)
    key = crypto.view_key()
    thumbs: dict[str, str] = {}
    rows = []
    for name, lat, lon, site in targets:
        near = cctv.nearby(records, lat, lon, radius_km, limit)
        if len(near) < min_per_site:  # a remote site: still show the closest few, with their distance
            near = cctv.nearby(records, lat, lon, max(max_radius, radius_km), min_per_site)
        for rec in near:
            brg = bearing_deg(lat, lon, rec["lat"], rec["lon"])
            row = {"site_id": name, "cctv_id": rec["id"], "distance_km": rec["distance_km"], "road": rec["road"],
                   "mile": rec["mile"], "lat": rec["lat"], "lon": rec["lon"],
                   "bearing_deg": round(brg), "side": compass(brg),
                   "snapshot_url": rec["snapshot_url"] or "", "stream_url": rec["stream_url"] or "",
                   "image": "", "width": None, "height": None, "bytes": None, "checked_at": int(time.time()),
                   "sky_score": None, "sun_alt_deg": round(sun.geometric_elevation(rec["lat"], rec["lon"], now), 1),
                   "mean_v": None, "suggested_use": "", "hint": "", "error": ""}
            url = rec["snapshot_url"] or rec["stream_url"]
            try:
                data = cctv.fetch_image(url, 20.0, opener)
                img = folder / f"{rec['id']}.jpg"
                img.write_bytes(data)
                row["image"] = img.name
                row["bytes"] = len(data)
                try:
                    from PIL import Image

                    with Image.open(img) as im:
                        row["width"], row["height"] = im.size
                except Exception:
                    pass
                if key is not None:
                    thumbs[rec["id"]] = crypto.b64(crypto.encrypt(key, crypto.thumbnail(data, 360)))
                row["sky_score"] = image_features.sky_score(img)
                row["mean_v"] = round(image_features.frame_features(img)["global"]["mean_v"], 3)
            except Exception as exc:
                row["error"] = str(exc)[:160]
            if site is not None:
                use, row["hint"] = candidate_uses(site, row["sky_score"], row["mean_v"], row["sun_alt_deg"])
                row["suggested_use"] = ",".join(use)
            rows.append(row)
            cctv.polite_sleep(sleep_s)
    csv_path = settings.home / "camera_candidates.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]) if rows else ["site_id"])
        w.writeheader()
        w.writerows(rows)
    html_path = write_candidates_html(settings, rows, now)
    sheet = write_contact_sheet(folder, rows, settings.home / "camera_candidates.jpg")
    json_path = write_candidates_json(settings, rows, thumbs, now)
    by_site: dict = {}
    for name, *_ in targets:
        by_site[name] = {"n": 0, "ok": 0, "sky": 0, "error": ""}
    for r in rows:
        b = by_site.setdefault(r["site_id"], {"n": 0, "ok": 0, "sky": 0, "error": ""})
        b["n"] += 1
        b["ok"] += 1 if r["image"] else 0
        b["sky"] += 1 if (r["sky_score"] or 0) >= 0.25 else 0
        b["error"] = b["error"] or r["error"]
    return {"candidates": len(rows), "csv": str(csv_path), "html": str(html_path), "sheet": str(sheet) if sheet else None,
            "json": str(json_path), "with_image": sum(1 for r in rows if r["image"]), "radius_km": radius_km,
            "by_site": by_site}


def discover_part(settings, out: dict, around=None):
    """Goals and results of a camera search for the run report."""
    from . import runreport

    names = {x.id: x.name for x in settings.sites}
    sites = [k for k in out.get("by_site", {}) if k != "around"]
    p = runreport.Part("discover")
    where = f"{len(sites)} 個地點" + ("與指定座標" if around else "") if sites else "指定座標"
    p.goal(f"在{where}周圍 {out.get('radius_km')} km 內找公路局鏡頭，每支抓一張畫面，檢查抓不抓得到、看不看得到天空")
    for site_id, b in out.get("by_site", {}).items():
        name = "指定座標" if site_id == "around" else names.get(site_id, site_id)
        if not b["n"]:
            p.skipped(name, "附近沒有公路局鏡頭")
        elif b["ok"]:
            p.ok(name, f"{b['n']} 支候選，{b['ok']} 支抓得到畫面，{b['sky']} 支看得到天空")
        else:
            p.failed(name, f"{b['n']} 支候選都抓不到畫面：{b['error']}")
    p.event("候選清單交給網頁「判讀與資料 → 鏡頭」，勾選用途送出就核准")
    p.use("thb", out.get("candidates", 0))
    return p


def write_candidates_json(settings, rows: list[dict], thumbs: dict[str, str], now: int) -> Path:
    """What the web page needs to show candidates: no image URLs to private copies, no raw images."""
    keys = ("site_id", "cctv_id", "distance_km", "road", "mile", "lat", "lon", "bearing_deg", "side", "width", "height",
            "bytes", "checked_at", "sky_score", "sun_alt_deg", "mean_v", "suggested_use", "hint", "error")
    out = [{**{k: r.get(k) for k in keys}, "thumb": thumbs.get(r["cctv_id"])} for r in rows]
    path = settings.home / "camera_candidates.json"
    path.write_text(json.dumps({"generated_at": now, "candidates": out}, ensure_ascii=False), encoding="utf-8")
    return path


def write_contact_sheet(folder: Path, rows: list[dict], out: Path, tile=(320, 180), cols: int = 3) -> Path | None:
    from PIL import Image, ImageDraw

    imgs = [r for r in rows if r["image"]]
    if not imgs:
        return None
    rows_n = (len(imgs) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * tile[0], rows_n * (tile[1] + 22)), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    for i, r in enumerate(imgs):
        x, y = (i % cols) * tile[0], (i // cols) * (tile[1] + 22)
        with Image.open(folder / r["image"]) as im:
            sheet.paste(im.convert("RGB").resize(tile), (x, y))
        draw.text((x + 4, y + tile[1] + 4), f"{r['cctv_id']}  {r['distance_km']} km  sky {r['sky_score']}", fill=(0, 0, 0))
    sheet.save(out, quality=85)
    return out


USE_NAME = {"FIRE_SS": "日落火燒雲", "FIRE_SR": "朝燒", "SEA": "雲海", "GLAZE": "琉璃光"}


def write_candidates_html(settings, rows: list[dict], now: int) -> Path:
    path = settings.home / "camera_candidates.html"
    phen = {s.id: s.phenomena for s in settings.sites}
    body = []
    for i, r in enumerate(rows):
        img = f'<img src="camera_candidates/{html.escape(r["image"])}" width="320">' if r["image"] else \
            f'<div class="err">{html.escape(r["error"] or "沒有影像")}</div>'
        picked = r["suggested_use"].split(",")
        boxes = "".join(
            f'<label><input type="checkbox" name="u{i}" value="{u}"{" checked" if u in picked else ""}>{USE_NAME[u]}</label>'
            for u in ALL_USES if u in phen.get(r["site_id"], ALL_USES))
        hint = f'<br><span class="hint">{html.escape(r.get("hint") or "")}</span>' if r.get("hint") else ""
        body.append(f'<tr data-id="{html.escape(r["cctv_id"])}" data-site="{html.escape(r["site_id"])}">'
                    f'<td>{img}</td><td><b>{html.escape(r["cctv_id"])}</b><br>{html.escape(r["road"] or "")} '
                    f'{html.escape(r["mile"] or "")}<br>觀測點 {html.escape(r["site_id"])}・{r["distance_km"]} km'
                    f'<br>天空分數 {r["sky_score"]}・太陽高度 {r["sun_alt_deg"]}°{hint}</td><td>{boxes}</td></tr>')
    page = f"""<!doctype html><meta charset="utf-8"><title>候選鏡頭</title>
<style>body{{font-family:sans-serif;margin:16px}}td{{vertical-align:top;padding:6px;border-bottom:1px solid #ddd}}
.err{{width:320px;color:#a00}}.hint{{color:#8a5a00;font-size:13px}}label{{display:block;white-space:nowrap}}
textarea{{width:100%;height:9em}}</style>
<h2>候選鏡頭（{timeutil.iso_local(now)}，來源：交通部公路局，政府資料開放授權條款-第1版）</h2>
<p>勾選每支鏡頭能判讀的現象：看得到太陽方向的天空才勾火燒雲；看得到山谷才勾雲海；夜間看得到山下燈光才勾琉璃光。
預先勾選只是依「畫面上方有沒有天空」的粗略建議，看不出鏡頭方向，請逐張確認。按下按鈕後，把產生的指令貼到 runner 的 PowerShell 執行。</p>
<table>{''.join(body)}</table>
<p><button onclick="gen()">產生核准指令</button></p><textarea id="out"></textarea>
<script>
function gen() {{
  const lines = [];
  document.querySelectorAll("tr[data-id]").forEach((tr, i) => {{
    const use = [...tr.querySelectorAll("input:checked")].map(x => x.value);
    if (use.length) lines.push(`python -m skyglow.cameras approve ${{tr.dataset.id}} --site ${{tr.dataset.site}} --use ${{use.join(",")}}`);
  }});
  document.getElementById("out").value = lines.join("\\n");
}}
</script>"""
    path.write_text(page, encoding="utf-8")
    return path


def approve(settings, cctv_id: str, site_id: str, use: list[str], sky_box=None, ground_box=None, opener=None) -> dict:
    if site_id not in {s.id for s in settings.sites}:
        raise ValueError(f"unknown site {site_id}")
    bad = [u for u in use if u not in ALL_USES]
    if bad:
        raise ValueError(f"unknown phenomena {bad}")
    rec = next((r for r in thb_records(settings, opener) if r["id"] == cctv_id), None)
    if rec is None:
        raise ValueError(f"{cctv_id} not found in the 公路局 CCTV list")
    src = (cfg(settings).get("sources") or {}).get("thb") or {}
    site = settings.site(site_id)
    cam = {"id": cctv_id, "site_id": site_id, "capture": "thb", "cctv_id": cctv_id, "use": list(use),
           "sky_box": list(sky_box or image_features.SKY_BOX), "ground_box": list(ground_box or image_features.GROUND_BOX),
           "lat": rec["lat"], "lon": rec["lon"], "road": rec["road"], "mile": rec["mile"],
           "distance_km": round(haversine_km(site.lat, site.lon, rec["lat"], rec["lon"]), 3),
           "source": src.get("attribution", "交通部公路局"), "license": src.get("license", ""),
           "approved_at": timeutil.iso_local(timeutil.now_ts())}
    cams = [c for c in load_approved(settings) if c["id"] != cctv_id] + [cam]
    save_approved(settings, cams)
    return cam


def remove(settings, cam_id: str) -> bool:
    cams = load_approved(settings)
    keep = [c for c in cams if c["id"] != cam_id]
    save_approved(settings, keep)
    return len(keep) != len(cams)


def refresh(settings, opener=None) -> dict:
    """Nightly: re-download the list; cameras that disappeared are reported (not deleted)."""
    try:
        ids = {r["id"] for r in thb_records(settings, opener, force=True)}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}
    missing = [c["id"] for c in load_all(settings) if c.get("capture") == "thb" and c.get("cctv_id") not in ids]
    return {"ok": True, "cameras_in_list": len(ids), "missing": missing}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m skyglow.cameras")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("discover")
    d.add_argument("--radius-km", type=float)
    d.add_argument("--site", action="append")
    d.add_argument("--around")
    d.add_argument("--limit", type=int)
    a = sub.add_parser("approve")
    a.add_argument("cctv_id")
    a.add_argument("--site", required=True)
    a.add_argument("--use", required=True)
    r = sub.add_parser("remove")
    r.add_argument("cam_id")
    sub.add_parser("list")
    sub.add_parser("refresh")
    args = ap.parse_args(argv)
    s = settings_mod.load()
    try:
        if args.cmd == "discover":
            around = tuple(float(v) for v in args.around.split(",")) if args.around else None
            out = discover(s, args.site, around, args.radius_km, args.limit)
            try:
                discover_part(s, out, around).save()
            except OSError as exc:
                print(f"runreport: {exc}", file=sys.stderr)
        elif args.cmd == "approve":
            out = approve(s, args.cctv_id, args.site, [u.strip() for u in args.use.split(",") if u.strip()])
        elif args.cmd == "remove":
            out = {"removed": remove(s, args.cam_id)}
        elif args.cmd == "refresh":
            out = refresh(s)
        else:
            out = [{k: c.get(k) for k in ("id", "site_id", "capture", "use", "road", "mile", "distance_km")}
                   for c in load_all(s)]
    except ValueError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 2
    except OSError as exc:  # requests' exceptions derive from OSError
        print(f"網路錯誤（公路局鏡頭清單或影像下載失敗）：{exc}", file=sys.stderr)
        return 3
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
