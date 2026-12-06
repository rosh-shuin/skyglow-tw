"""Check the satellite cloud-sea truth against the labels the project already has (station pairs, camera judge,
human reports) for the same spots and hours. Writes results/sat_check/{features.csv,summary.json,report.md}."""
import argparse, csv, json, sys, time
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path
import requests
sys.path.insert(0, str(Path(__file__).resolve().parent))
import nowcast_sat as sat

@dataclass
class S:
    id: str; lat: float; lon: float; elev_m: float

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--out", default="results"); a = ap.parse_args()
    out = Path(a.out) / "sat_check"; out.mkdir(parents=True, exist_ok=True)
    sites = [S(r["site_id"], float(r["lat"]), float(r["lon"]), float(r["elev_m"])) for r in csv.DictReader(open("probe_sites.csv", encoding="utf-8"))]
    truth = list(csv.DictReader(open("truth_check.csv")))
    hours = sorted({int(r["start_ts"]) // 3600 * 3600 for r in truth})
    sess = requests.Session(); sess.headers["User-Agent"] = "skyglow-tw research (github.com/rosh-shuin/skyglow-tw)"
    cfg = dict(sat.DEFAULTS)
    win = geoms = None; feats = {}; stats = []
    for h in hours:
        t0 = time.time()
        try:
            f, win, geoms, st = sat.extract(sess, h, sites, cfg, win, geoms)
        except Exception as exc:
            print("fail", h, repr(exc)[:300], flush=True); stats.append({"hour": h, "error": repr(exc)[:200]}); continue
        for sid, v in f.items(): feats[(sid, h)] = v
        st["hour"] = h; st["wall_s"] = round(time.time() - t0, 1); stats.append(st)
        print(h, st, flush=True)
    with open(out / "features.csv", "w", newline="") as fo:
        cols = ["site_id", "hour", *sat.FIELDS, "label"]
        w = csv.writer(fo); w.writerow(cols)
        for (sid, h), v in sorted(feats.items()):
            w.writerow([sid, h, *[v.get(k) for k in sat.FIELDS], sat.label(v, cfg)])
    tab = defaultdict(Counter)
    for r in truth:
        v = feats.get((r["site_id"], int(r["start_ts"]) // 3600 * 3600))
        y = sat.label(v, cfg) if v else "noscan"
        tab[r["source"]][(int(r["occurred"]), "none" if y is None else y)] += 1
    summ = {"hours": len(hours), "window": None if win is None else [win.r0, win.r1, win.c0, win.c1],
            "label_dist": Counter(str(sat.label(v, cfg)) for v in feats.values()),
            "vs": {k: {f"{a}|{b}": n for (a, b), n in c.items()} for k, c in tab.items()},
            "timing": {"n": len([s for s in stats if "bytes" in s]),
                       "MB_per_scan": round(sum(s.get("bytes", 0) for s in stats) / 1e6 / max(1, len([s for s in stats if "bytes" in s])), 2),
                       "s_per_scan": round(sum(s.get("wall_s", 0) for s in stats) / max(1, len(stats)), 2)},
            "errors": [s for s in stats if "error" in s][:5]}
    (out / "summary.json").write_text(json.dumps(summ, indent=1, default=str))
    print(json.dumps(summ, indent=1, default=str))

if __name__ == "__main__":
    main()
