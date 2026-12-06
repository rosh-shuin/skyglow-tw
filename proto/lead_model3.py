"""Prototype v3: site climatology + current observations + as-of model forecasts (ICON, ECMWF from the Single Runs
archive, using only runs that were already published at the issue time). Leave-one-day-out CV, skill per lead."""
import gzip, json, math, sys, csv
from datetime import datetime, timezone, timedelta
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
TZ = timezone(timedelta(hours=8)); UTC = timezone.utc
rows = json.load(open(sys.argv[1])); nwp = json.load(gzip.open(sys.argv[2], "rt"))
EXCL = set(x for x in sys.argv[3].split(",") if x) if len(sys.argv) > 3 else set()
sites = {r["site_id"]: r for r in csv.DictReader(open(sys.argv[4]))}
LAG = {"dwd_icon_seamless": 5.1, "ecmwf_ifs025": 8.0}          # hours from run start to publication (measured upper ends)
LEV = [1000, 925, 850, 700, 600]
runs = {m: sorted((int(datetime.strptime(k, "%Y-%m-%dT%HZ").replace(tzinfo=UTC).timestamp()), k) for k in nwp[m]) for m in nwp}
def asof_run(m, t):
    ok = [(i, k) for i, k in runs[m] if i + LAG[m] * 3600 <= t]
    return ok[-1] if ok else None
cache = {}
def nwp_feats(m, site, t, T):
    r = asof_run(m, t)
    if r is None: return None
    init, key = r
    d = nwp[m][key].get(site)
    if not d or T not in d["time"]: return None
    i = d["time"].index(T)
    z = [d[f"geopotential_height_{p}hPa"][i] for p in LEV]; rh = [d[f"relative_humidity_{p}hPa"][i] for p in LEV]
    if any(v is None for v in z + rh): return None
    def at(h):
        if h <= z[0]: return rh[0]
        for k in range(len(z) - 1):
            if z[k] <= h <= z[k + 1]:
                w = (h - z[k]) / (z[k + 1] - z[k]); return rh[k] * (1 - w) + rh[k + 1] * w
        return rh[-1]
    s = sites[site]; lo, up = at(float(s["down_elev"])), at(float(s["up_elev"]))
    cl = d["cloud_cover_low"][i]
    return [lo, up, lo - up, cl if cl is not None else np.nan, (t - init) / 3600]
rows = [r for r in rows if r["site"] not in EXCL]
by = {(r["site"], r["t"]): r for r in rows}
def nz(v): return np.nan if v is None else v
LEADS = [1, 2, 3, 4, 6, 8, 10, 12]
res = {}
for h in LEADS:
    O, N, Y, D, S = [], [], [], [], []
    for (site, t), r in by.items():
        tgt = by.get((site, t + h * 3600))
        if not tgt: continue
        T = t + h * 3600
        f1 = nwp_feats("dwd_icon_seamless", site, t, T); f2 = nwp_feats("ecmwf_ifs025", site, t, T)
        if f1 is None or f2 is None: continue
        p1 = by.get((site, t - 3600)); prev = [by.get((site, t - k * 3600)) for k in (1, 2, 3)]
        pv = [q["y"] for q in prev if q]
        d_drh = (r["down_rh"] - p1["down_rh"]) if (p1 and r["down_rh"] is not None and p1["down_rh"] is not None) else np.nan
        hr = datetime.fromtimestamp(T, TZ).hour
        O.append([r["y"], r["down_in"], r["up_clear"], nz(r["down_rh"]), nz(r["up_rh"]), d_drh, np.mean(pv) if pv else np.nan])
        N.append(f1 + f2 + [math.sin(2 * math.pi * hr / 24), math.cos(2 * math.pi * hr / 24)])
        Y.append(tgt["y"]); D.append(datetime.fromtimestamp(t, TZ).date().isoformat()); S.append(site)
    O = np.array(O, float); N = np.array(N, float); Y = np.array(Y); D = np.array(D); S = np.array(S)
    preds = {k: np.full(len(Y), np.nan) for k in ("clim", "obs", "nwp", "both")}
    for d in np.unique(D):
        tr, te = D != d, D == d
        if Y[tr].sum() < 3: continue
        base = Y[tr].mean()
        rate = {s: (Y[tr & (S == s)].sum() + 5 * base) / ((tr & (S == s)).sum() + 5) for s in np.unique(S)}
        clim = np.array([rate[s] for s in S]); lc = np.log(clim / (1 - clim))
        preds["clim"][te] = clim[te]
        for name, X in (("obs", np.column_stack([O, N[:, -2:], lc])), ("nwp", np.column_stack([N, lc])), ("both", np.column_stack([O, N, lc]))):
            Xtr, Xte = X[tr].copy(), X[te].copy(); med = np.nanmedian(Xtr, axis=0)
            for M in (Xtr, Xte):
                miss = np.isnan(M); M[miss] = np.take(med, np.where(miss)[1])
            mu, sd = Xtr.mean(0), Xtr.std(0) + 1e-9
            m = LogisticRegression(C=0.5, max_iter=4000).fit((Xtr - mu) / sd, Y[tr])
            preds[name][te] = m.predict_proba((Xte - mu) / sd)[:, 1]
    ok = ~np.isnan(preds["both"]); y = Y[ok]; days = D[ok]
    P = {k: v[ok] for k, v in preds.items()}
    bs = lambda p, yy=None: float(np.mean((p - (y if yy is None else yy)) ** 2))
    rng = np.random.default_rng(3); ud = np.unique(days); boot = {k: [] for k in ("obs", "nwp", "both")}
    for _ in range(1000):
        pick = rng.choice(ud, len(ud)); sel = np.concatenate([np.where(days == u)[0] for u in pick]); yy = y[sel]
        for k in boot: boot[k].append(1 - np.mean((P[k][sel] - yy) ** 2) / np.mean((P["clim"][sel] - yy) ** 2))
    res[h] = {"n": int(ok.sum()), "pos": int(y.sum()), "days": int(len(ud)),
              **{f"bss_{k}": [round(1 - bs(P[k]) / bs(P["clim"]), 3), round(float(np.percentile(boot[k], 2.5)), 3), round(float(np.percentile(boot[k], 97.5)), 3)] for k in boot},
              **{f"auc_{k}": round(roc_auc_score(y, P[k]), 3) for k in P},
              "both p>=0.5 n/hit%": [int((P["both"] >= 0.5).sum()), round(100 * float(y[P["both"] >= 0.5].mean()), 1) if (P["both"] >= 0.5).any() else None]}
    print(h, json.dumps(res[h], ensure_ascii=False))
json.dump(res, open(sys.argv[5], "w"), indent=1)
