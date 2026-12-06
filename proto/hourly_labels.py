"""Hourly station-pair cloud-sea condition for every site and clock hour, from the stored observations.
Same rule and pairs as skyglow.label.conditions.label_hourly (lower station in cloud, upper station clear)."""
import bisect, json, sqlite3, sys
from collections import defaultdict
DB = sys.argv[1]; OUT = sys.argv[2]
c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
cfg = {"down_rh_min": 96, "down_vis_km": 2.0, "up_rh_max": 85}
picks = json.loads(c.execute("select value from meta where key='cwa_obs_status'").fetchone()[0])["sites"]
PAIRS = (("up", "down"), ("up_m", "down_m"))
pairs = {s: [(r[a], r[b]) for a, b in PAIRS if r.get(a) and r.get(b) and r[a]["id"] != r[b]["id"]] for s, r in picks.items()}
pairs = {k: v for k, v in pairs.items() if v}
obs = defaultdict(list)
for sid, ts, data in c.execute("select station_id, ts, data from obs where source!='metar' order by ts"):
    obs[sid].append((ts, json.loads(data)))
idx = {k: [t for t, _ in v] for k, v in obs.items()}
TOL = 40 * 60
def nearest(sid, t):
    a = idx.get(sid)
    if not a: return None
    i = bisect.bisect_left(a, t); best = None
    for j in (i - 1, i):
        if 0 <= j < len(a) and abs(a[j] - t) <= TOL and (best is None or abs(a[j] - t) < abs(a[best] - t)): best = j
    return None if best is None else obs[sid][best][1]
def has(d, w): return w in str(d.get("weather") or "")
def cond(down, up):
    vis = down.get("vis_km")
    din = ((down.get("rh") is not None and down["rh"] >= cfg["down_rh_min"]) or (vis is not None and vis < cfg["down_vis_km"]) or has(down, "霧"))
    upc = (up.get("rh") is not None and up["rh"] <= cfg["up_rh_max"] and not has(up, "霧") and not has(up, "雨")
           and not (up.get("precip") or 0) > 0 and (up.get("vis_km") is None or up["vis_km"] >= 5))
    return int(din and upc), int(din), int(upc)
t0 = 1796270400 - 86400 * 0  # placeholder, replaced below
lo = min(min(v) for v in idx.values()); hi = max(max(v) for v in idx.values())
lo = (lo // 3600 + 1) * 3600
rows = []
for site, prs in pairs.items():
    for t in range(lo, hi + 1, 3600):
        for up_st, down_st in prs:
            down, up = nearest(down_st["id"], t), nearest(up_st["id"], t)
            if down is None or up is None: continue
            y, din, upc = cond(down, up)
            rows.append({"site": site, "t": t, "y": y, "down_in": din, "up_clear": upc,
                         "down_rh": down.get("rh"), "up_rh": up.get("rh"), "pair": f"{down_st['id']}/{up_st['id']}",
                         "down_elev": down_st.get("elev_m"), "up_elev": up_st.get("elev_m")})
            break
json.dump(rows, open(OUT, "w"))
print("sites with pairs", len(pairs), "labelled site-hours", len(rows), "positives", sum(r["y"] for r in rows),
      "hours span", (hi - lo) // 3600)
