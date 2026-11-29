"""Weekly spot-check page: the few camera judgements the system is least sure about.

Writes SKYGLOW_HOME/review/index.html with thumbnails. Ticking an answer and pressing the button
produces ready-to-paste lines for labels/reports.csv; those human labels are what the camera judges
learn from and are checked against. Images stay on the runner and are never published.
"""
from __future__ import annotations

import html
import shutil
from pathlib import Path

from .. import timeutil
from . import judges, reports

PHEN = {"FIRE_SS": "日落火燒雲", "FIRE_SR": "朝燒", "SEA": "雲海", "GLAZE": "琉璃光"}


def candidates(conn, settings, now: int, days: int = 7, size: int = 12) -> list[dict]:
    """The windows the camera judges are least sure about. Windows already sent in a spot-check issue
    (labels/reviewed.csv, written by the intake workflow) and windows of spots no longer in the list are left out: on
    2026-11-30 the queue still held seven windows answered in issue #8 and one of the retired spot 'wuling', rejected
    by the intake every time since issue #2."""
    ctx = judges.Context(conn, settings, now)
    seen = reports.reviewed_ids(settings.root / "labels")
    known = {s.id for s in settings.sites}
    rows = conn.execute(
        """SELECT * FROM event_window w WHERE w.end_ts<=? AND w.end_ts>=?
        AND EXISTS (SELECT 1 FROM frame f WHERE f.window_id=w.window_id AND f.ok=1)
        AND NOT EXISTS (SELECT 1 FROM label l WHERE l.window_id=w.window_id AND l.source='report')""",
        (now - 1800, now - days * 86400)).fetchall()
    scored = []
    for w in rows:
        if w["window_id"] in seen or w["site_id"] not in known:
            continue
        res = judges.judge(ctx, dict(w))
        if res is None:
            continue
        ps = [d["p"] for d in res["cameras"]]
        disagree = len({d["occurred"] for d in res["cameras"]}) > 1
        uncertainty = 1.0 - abs(res["p"] - 0.5) * 2 + (0.5 if disagree else 0.0) + (0.3 if "rule" in res["annotator"] else 0)
        scored.append((uncertainty, dict(w), res, ps))
    scored.sort(key=lambda t: -t[0])
    picked, per_phen = [], {}
    for u, w, res, _ in scored:
        if per_phen.get(w["phenomenon"], 0) >= max(2, size // 3):
            continue
        per_phen[w["phenomenon"]] = per_phen.get(w["phenomenon"], 0) + 1
        picked.append({"window": w, "judge": res, "uncertainty": round(u, 3)})
        if len(picked) >= size:
            break
    return picked


def thumbs(conn, window_id: str, out_dir: Path, k: int = 3) -> list[str]:
    from PIL import Image

    frames = [dict(r) for r in conn.execute("SELECT * FROM frame WHERE window_id=? AND ok=1 ORDER BY ts", (window_id,))]
    if not frames:
        return []
    pick = [frames[0], max(frames, key=lambda f: f["mean_v"] or 0.0), frames[-1]]
    names = []
    seen = set()
    for f in pick[:k]:
        if f["frame_id"] in seen:
            continue
        seen.add(f["frame_id"])
        if not f["path"]:  # captured on a GitHub-hosted runner: no image file (see the web page instead)
            continue
        src = Path(f["path"])
        if not src.is_file():
            continue
        name = f"{f['frame_id']}.jpg"
        try:
            with Image.open(src) as im:
                im.convert("RGB").resize((320, 180)).save(out_dir / name, quality=80)
        except Exception:
            shutil.copy2(src, out_dir / name)
        names.append((name, timeutil.to_local(f["ts"]).strftime("%H:%M"), f["camera_id"]))
    return names


def build(conn, settings, now: int, days: int = 7, size: int = 12) -> Path:
    root = settings.home / "review"
    img = root / "img"
    if img.exists():
        shutil.rmtree(img)
    img.mkdir(parents=True, exist_ok=True)
    items = candidates(conn, settings, now, days, size)
    blocks = []
    for i, it in enumerate(items):
        w, res = it["window"], it["judge"]
        pics = "".join(f'<figure><img src="img/{n}"><figcaption>{t} {html.escape(c)}</figcaption></figure>'
                       for n, t, c in thumbs(conn, w["window_id"], img))
        fire = w["phenomenon"] in ("FIRE_SS", "FIRE_SR")
        date, hour = (w["target_key"], "") if fire else w["target_key"].split("T")
        hint = timeutil.to_local(w["ref_ts"] if fire else w["start_ts"] + 1800).strftime("%H:%M")
        peak = "最紅時刻" if fire else "最明顯時刻"
        guess = "有" if res["occurred"] else "沒有"
        radios = "".join(f'<label><input type="radio" name="g{i}" value="{g}">{lab}</label> '
                         for g, lab in ((0, "沒發生"), (1, "弱"), (2, "明顯"), (3, "強")))
        blocks.append(
            f'<section data-site="{html.escape(w["site_id"])}" data-ph="{w["phenomenon"]}" data-date="{date}" '
            f'data-hour="{int(hour) if hour else ""}"><h3>{html.escape(w["site_id"])}・{PHEN[w["phenomenon"]]}・'
            f'{html.escape(w["target_key"])}</h3><p class="meta">判讀器猜「{guess}」（p={res["p"]:.2f}，{html.escape(res["note"])}）</p>'
            f'<div class="pics">{pics}</div><p>{radios}<label>{peak}（可留空）<input name="t{i}" size="5" placeholder="{hint}"></label></p>'
            f'</section>')
    page = f"""<!doctype html><meta charset="utf-8"><title>抽查</title>
<style>body{{font-family:sans-serif;margin:16px;max-width:1100px}}section{{border-bottom:1px solid #ccc;padding:8px 0}}
.pics{{display:flex;gap:8px;flex-wrap:wrap}}figure{{margin:0}}figcaption{{font-size:12px;color:#555}}.meta{{color:#555}}
textarea{{width:100%;height:10em}}</style>
<h2>本週抽查（{timeutil.iso_local(now)}）</h2>
<p>只列判讀器最沒把握的 {len(items)} 個事件窗。看不出來就留空。按下按鈕後，把產生的列貼到 labels/reports.csv 的最後面。</p>
{''.join(blocks) or '<p>這週沒有需要抽查的事件窗。</p>'}
<p><button onclick="gen()">產生 reports.csv 列</button></p><textarea id="out"></textarea>
<script>
function gen() {{
  const out = [];
  document.querySelectorAll("section[data-site]").forEach((s, i) => {{
    const g = s.querySelector(`input[name=g${{i}}]:checked`);
    if (!g) return;
    const t = s.querySelector(`input[name=t${{i}}]`).value.trim();
    out.push([s.dataset.site, s.dataset.ph, s.dataset.date, s.dataset.hour, g.value, t, 0, "review", "spot check"].join(","));
  }});
  document.getElementById("out").value = out.join("\\n");
}}
</script>"""
    path = root / "index.html"
    path.write_text(page, encoding="utf-8")
    return path
