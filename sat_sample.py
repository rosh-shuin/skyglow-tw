"""How often does the satellite see a cloud deck below the cloud-sea spots? Mornings (06 local) and evenings (21 local)
from 2026-04-03 to 2026-12-05, every other day. Writes results/sat_sample/{features.csv,summary.json}."""
import argparse, csv, json, sys, time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import numpy as np, requests
sys.path.insert(0, str(Path(__file__).resolve().parent))
import nowcast_sat as sat

@dataclass
class S:
    id: str; lat: float; lon: float; elev_m: float

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default="results"); a = ap.parse_args()
    out = Path(a.out) / "sat_sample"; out.mkdir(parents=True, exist_ok=True)
    sites = [S(r["site_id"], float(r["lat"]), float(r["lon"]), float(r["elev_m"])) for r in csv.DictReader(open("probe_sites.csv", encoding="utf-8"))]
    sess = requests.Session(); sess.headers["User-Agent"] = "skyglow-tw research (github.com/rosh-shuin/skyglow-tw)"
    cfg = dict(sat.DEFAULTS); win = geoms = None
    hours = []
    d = datetime(2026, 4, 3, tzinfo=timezone.utc)
    while d < datetime(2026, 12, 5, tzinfo=timezone.utc):
        for hh in (22, 13):    # 06 and 21 local
            hours.append(int((d + timedelta(hours=hh)).timestamp()))
        d += timedelta(days=2)
    rows = []; tops = []
    t_end = time.time() + 40 * 60
    for h in hours:
        if time.time() > t_end: break
        try:
            keys = sat.scan_keys(sess, h)
            if not keys: continue
            win, top, mask, st = sat.read_scan(sess, keys, win, cfg["bbox"], 256 * 1024)
            if geoms is None: geoms = sat.geometry(win, sites, cfg["r_in_km"], cfg["r_out_km"])
        except Exception as exc:
            print("fail", h, repr(exc)[:200], flush=True); continue
        cloudy = (mask >= 2) & ~np.isnan(top)
        tops.append(np.histogram(top[cloudy], bins=[-300, 500, 1000, 1500, 2000, 2500, 3000, 4000, 6000, 9000, 20000])[0])
        for g in geoms:
            f = sat.site_features(top, mask, g, cfg)
            rows.append({"site_id": g.site_id, "hour": h, **f, "label": sat.label(f, cfg)})
        print(h, st, flush=True)
    with open(out / "features.csv", "w", newline="") as fo:
        w = csv.DictWriter(fo, fieldnames=list(rows[0].keys())); w.writeheader(); w.writerows(rows)
    lab = Counter(str(r["label"]) for r in rows)
    pos = [r for r in rows if r["label"] == 1]
    summ = {"scans": len(tops), "site_hours": len(rows), "labels": lab,
            "f_below_ge_0.1": sum(1 for r in rows if (r["f_below"] or 0) >= 0.1),
            "f_below_ge_0.3": sum(1 for r in rows if (r["f_below"] or 0) >= 0.3),
            "positive_examples": [(r["site_id"], datetime.fromtimestamp(r["hour"], timezone(timedelta(hours=8))).isoformat(), r["f_below"], r["gap_m"]) for r in pos[:30]],
            "top_hist_bins": [-300, 500, 1000, 1500, 2000, 2500, 3000, 4000, 6000, 9000, 20000],
            "top_hist_total": np.sum(tops, axis=0).tolist() if tops else []}
    (out / "summary.json").write_text(json.dumps(summ, indent=1, default=str))
    print(json.dumps(summ, indent=1, default=str))

if __name__ == "__main__":
    main()
