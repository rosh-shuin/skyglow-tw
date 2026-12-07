"""The short-range cloud-sea model: one logistic regression per lead time (1..24 h), on what is known at the issue.

Rows: a spot, a data hour i and a lead h. The observations of hour i (stations on the hour, the satellite scan that
starts then) are taken as usable from i:30, the issue time; the forecast is for clock hour i + h.

Truth at i + h: a human report or the camera judge where there is one, else the station pair around the spot -- the
lower station in cloud (humidity >= `down_rh`) and the upper one clear (<= `up_rh`, at least `rh_gap` drier). Pairs
whose lower station sits at that humidity in more than `chronic` of the hours are not used as truth (a damp valley or
a sensor that reads high would otherwise teach the model that the sea of clouds is always there). The satellite is
not used as truth: in a sample of April-December 2026 it saw a deck below a spot in 0.18 % of spot-hours and was
blind under higher cloud in 47 %; in 104 hours the station pairs called a sea of clouds (2026-11-22..12-06) it saw no
deck below and an open sky in 74 and high cloud in 30, and it caught none of the 8 the camera judge saw
(skyglow-tw analysis branch, 2026-12-06).

Inputs, all as known at the issue:
- the station pair now, an hour and three hours earlier, and the temperature difference against a standard lapse rate;
- the satellite scan of hour i: shares of cloud below, around and far above the spot, near it and in a ring;
- the newest model run published by the issue (`lag_h` after it starts), at hour i + h, and how old it is;
- climatology: the spot's rate in the training days and the hour of day of i + h.
Missing inputs are filled with the training mean and flagged.

Fitting: a ridge logistic regression per lead. The climatology inputs carry a light penalty (`l2`); every other input
carries a penalty picked from `l2_grid` by blocked cross-validation inside the training days, taking the largest one
whose Brier score is within one standard error of the best (the one-standard-error rule, on fold-by-fold
differences): with little evidence the model stays at climatology instead of chasing a few cases.

Checked with blocked cross-validation: the days that have answers are cut into `folds` consecutive blocks, each block
is forecast by models fitted on the others (the penalty chosen again inside those, the spot rates counted again), and
every number shown on the site comes from those forecasts of days the model had not seen. Climatology alone (the
spot's rate and the hour of day, fitted the same way) is checked alongside. The model learns from the hours either page
cares about (skyglow.nowcast.hours: around sunrise for 日出雲海, sunset to sunrise for 琉璃光), and each page is checked
on its own hours at its own spots. On a page, a lead shows the model only when it beats climatology there clearly and
by enough to matter: at least `gate_min_pos` hours with cloud sea to check against, the `gate_q` quantile of the Brier
skill score (resampling whole days `boot` times) above 0, and the skill score itself at least `gate_min`. Otherwise
the lead shows climatology and says why. The models in use are then fitted on all days.
"""
from __future__ import annotations

import math
import warnings
from dataclasses import dataclass

import numpy as np

SAT_FIELDS = ("f_below", "f_level", "f_high", "f_unk", "r_below", "r_high")
ST_FIELDS = ("down_rh", "up_rh", "down_t", "up_t")
FEATURES = ("st_cond", "st_cond_1h", "st_cond_3h", "st_down_rh", "st_up_rh", "st_rh_diff", "st_down_rh_chg3",
            "st_inv", "st_missing",
            "s_below", "s_level", "s_high", "s_unk", "s_rbelow", "s_rhigh", "s_missing",
            "n_rh_below", "n_rh_site", "n_rh_above", "n_rh_diff", "n_lcc", "n_age", "n_missing",
            "c_logit", "c_h1s", "c_h1c", "c_h2s", "c_h2c")
CLIM = tuple(f for f in FEATURES if f.startswith("c_"))
CLIM_IDX = [FEATURES.index(c) for c in CLIM]
DEFAULTS = {"leads": 24, "folds": 5, "inner_folds": 4, "l2": 1.0, "l2_grid": [1, 3, 10, 30, 100, 300, 1000, 10000],
            "boot": 1000, "gate_q": 0.1, "gate_min": 0.02, "gate_min_pos": 10, "lag_h": 5.5, "prior_n": 20.0, "min_rows": 400, "min_pos": 20,
            "bins": [0.0, 0.02, 0.05, 0.1, 0.2, 0.4, 0.7, 1.0001], "hit_p": 0.5, "recent_days": 60,
            "down_rh": 97.0, "up_rh": 80.0, "rh_gap": 15.0, "chronic": 0.35, "min_days": 7}


def cfg_of(settings) -> dict:
    return {**DEFAULTS, **((settings.scoring.get("nowcast") or {}).get("model") or {})} if settings else dict(DEFAULTS)


@dataclass
class Data:
    """Everything indexed by [spot, hour] (hours from h0, UTC, hourly) and, for the model runs, [spot, run, step]."""
    sites: list[str]
    h0: int
    st: dict             # station field -> [S, H]; "cond" -> [S, H]; "dz" -> [S]
    sat: dict            # satellite field -> [S, H]
    y: np.ndarray        # truth [S, H]: 1, 0 or NaN
    src: np.ndarray      # truth source [S, H]: 0 none, 1 station pair, 2 camera, 3 human
    runs: np.ndarray     # model run start times, ascending [R]
    nwp: dict            # feature -> [S, R, K]
    lag_h: float

    @property
    def hours(self) -> int:
        return self.y.shape[1]


def station_truth(st: dict, cfg: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(condition [S, H] 1/0/NaN, trusted pair [S], share of hours the lower station is at cloud humidity [S])."""
    down, up = st["down_rh"], st["up_rh"]
    both = ~np.isnan(down) & ~np.isnan(up)
    yes = both & (down >= cfg["down_rh"]) & (up <= cfg["up_rh"]) & (down - up >= cfg["rh_gap"])
    cond = np.where(both, np.where(yes, 1.0, 0.0), np.nan)
    have = (~np.isnan(down)).sum(axis=1)
    wet = np.where(have > 0, (down >= cfg["down_rh"]).sum(axis=1) / np.maximum(have, 1), np.nan)
    ok = (have > 0) & (np.nan_to_num(wet, nan=1.0) <= cfg["chronic"])
    return cond, ok, wet


def _logit(p):
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p))


def design(d: Data, h: int, rate: np.ndarray | None, issue_idx: np.ndarray | None = None):
    """Inputs for lead `h` at every spot and data hour (or the given data-hour indices): X [S, I, F], truth y [S, I],
    source [S, I] and the indices I."""
    S, H = d.y.shape
    I = np.arange(H) if issue_idx is None else np.asarray(issue_idx)
    n = len(I)

    def at(arr, off):
        j = I - off
        v = np.full((S, n), np.nan)
        m = (j >= 0) & (j < H)
        v[:, m] = arr[:, j[m]]
        return v

    cond = d.st["cond"]
    X = {"st_cond": at(cond, 0), "st_cond_1h": at(cond, 1), "st_cond_3h": at(cond, 3)}
    down, up = at(d.st["down_rh"], 0), at(d.st["up_rh"], 0)
    X.update(st_down_rh=down, st_up_rh=up, st_rh_diff=down - up, st_down_rh_chg3=down - at(d.st["down_rh"], 3))
    dz = np.broadcast_to(np.asarray(d.st["dz"], dtype=float)[:, None], (S, n))
    X["st_inv"] = at(d.st["up_t"], 0) - at(d.st["down_t"], 0) + 0.0065 * dz
    X["st_missing"] = (np.isnan(down) | np.isnan(up)).astype(float)
    below = at(d.sat["f_below"], 0)
    X.update(s_below=below, s_level=at(d.sat["f_level"], 0), s_high=at(d.sat["f_high"], 0),
             s_unk=at(d.sat["f_unk"], 0), s_rbelow=at(d.sat["r_below"], 0), s_rhigh=at(d.sat["r_high"], 0),
             s_missing=np.isnan(below).astype(float))
    # the newest model run published by the issue (i:30), at the target hour
    t_issue = d.h0 + I * 3600 + 1800
    t_tgt = d.h0 + (I + h) * 3600
    K = next(iter(d.nwp.values())).shape[2] if d.nwp and len(d.runs) else 0
    r = np.searchsorted(d.runs + d.lag_h * 3600, t_issue, side="right") - 1 if len(d.runs) else np.full(n, -1)
    rc = np.clip(r, 0, None)
    k = np.where(r >= 0, (t_tgt - (d.runs[rc] if len(d.runs) else 0)) // 3600, -1)
    usable = (r >= 0) & (k >= 0) & (k < K)
    for f, name in (("rh_below", "n_rh_below"), ("rh_site", "n_rh_site"), ("rh_above", "n_rh_above"), ("lcc", "n_lcc")):
        v = np.full((S, n), np.nan)
        if usable.any():
            v[:, usable] = d.nwp[f][:, rc[usable], k[usable]]
        X[name] = v
    X["n_rh_diff"] = X["n_rh_below"] - X["n_rh_above"]
    age = np.where(usable, (t_issue - (d.runs[rc] if len(d.runs) else 0)) / 3600.0, np.nan)
    X["n_age"] = np.broadcast_to(age, (S, n)).copy()
    X["n_missing"] = np.isnan(X["n_rh_site"]).astype(float)
    loc_h = ((t_tgt // 3600) + 8) % 24
    rr = rate if rate is not None else np.full(S, np.nan)
    X["c_logit"] = np.broadcast_to(_logit(rr)[:, None], (S, n)).copy()
    for name, val in (("c_h1s", np.sin(2 * np.pi * loc_h / 24)), ("c_h1c", np.cos(2 * np.pi * loc_h / 24)),
                      ("c_h2s", np.sin(4 * np.pi * loc_h / 24)), ("c_h2c", np.cos(4 * np.pi * loc_h / 24))):
        X[name] = np.broadcast_to(val, (S, n)).copy()
    Xa = np.stack([X[f] for f in FEATURES], axis=-1)
    tgt = I + h
    ok_t = tgt < H
    y = np.full((S, n), np.nan)
    src = np.zeros((S, n), dtype=np.int8)
    y[:, ok_t] = d.y[:, tgt[ok_t]]
    src[:, ok_t] = d.src[:, tgt[ok_t]]
    return Xa, y, src, I


def fit_logistic(X: np.ndarray, y: np.ndarray, l2, iters: int = 60) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Ridge logistic regression by damped Newton steps on standardised inputs (NaN -> mean): each step is halved
    until the penalised log-loss goes down, so near-separable inputs cannot blow it up. `l2` is one penalty for every
    input or one per input. Returns (coef with the intercept first, mean, std)."""
    with warnings.catch_warnings():       # inputs missing in every row (no satellite yet, say) are just zero
        warnings.simplefilter("ignore", RuntimeWarning)
        mu = np.nanmean(X, axis=0) if len(X) else np.zeros(X.shape[1])
        sd = np.nanstd(X, axis=0) if len(X) else np.ones(X.shape[1])
    mu = np.where(np.isnan(mu), 0.0, mu)
    sd = np.where((sd < 1e-9) | np.isnan(sd), 1.0, sd)
    Z = np.where(np.isnan(X), 0.0, (X - mu) / sd)
    Z = np.hstack([np.ones((Z.shape[0], 1)), Z])
    w = np.zeros(Z.shape[1])
    base = float(np.clip(y.mean(), 1e-4, 1 - 1e-4))
    w[0] = math.log(base / (1 - base))
    pen = np.empty(Z.shape[1])
    pen[1:] = np.broadcast_to(np.asarray(l2, dtype=float), (Z.shape[1] - 1,))
    pen[0] = 1e-4

    def loss(v):
        eta = Z @ v
        return float(np.sum(np.logaddexp(0.0, eta) - y * eta) + 0.5 * np.sum(pen * v * v))

    f = loss(w)
    for _ in range(iters):
        eta = np.clip(Z @ w, -35, 35)
        p = 1.0 / (1.0 + np.exp(-eta))
        g = Z.T @ (p - y) + pen * w
        Hm = (Z * (p * (1 - p))[:, None]).T @ Z + np.diag(pen + 1e-6)
        step = np.linalg.solve(Hm, g)
        t = 1.0
        while t > 1e-4:
            cand = w - t * step
            fc = loss(cand)
            if fc <= f + 1e-12:
                break
            t /= 2.0
        else:
            break
        moved = np.max(np.abs(cand - w))
        w, f = cand, fc
        if moved < 1e-7:
            break
    return w, mu, sd


def predict(w: np.ndarray, mu: np.ndarray, sd: np.ndarray, X: np.ndarray) -> np.ndarray:
    Z = np.where(np.isnan(X), 0.0, (X - mu) / sd)
    eta = np.clip(w[0] + Z @ w[1:], -30, 30)
    return 1.0 / (1.0 + np.exp(-eta))


def auc(y: np.ndarray, p: np.ndarray) -> float | None:
    """Area under the ROC curve (Mann-Whitney, ties counted half)."""
    pos, neg = p[y == 1], p[y == 0]
    if len(pos) == 0 or len(neg) == 0:
        return None
    allv = np.concatenate([neg, pos])
    order = allv.argsort(kind="mergesort")
    _, first, counts = np.unique(allv[order], return_index=True, return_counts=True)
    ranks = np.empty(len(allv))
    ranks[order] = np.repeat(first + (counts + 1) / 2.0, counts)
    return float((ranks[len(neg):].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def site_rates(y: np.ndarray, rows_site: np.ndarray, S: int, prior_n: float) -> np.ndarray:
    base = float(np.mean(y)) if len(y) else 0.05
    k = np.bincount(rows_site, weights=y, minlength=S)
    n = np.bincount(rows_site, minlength=S).astype(float)
    return (k + prior_n * base) / (n + prior_n)


def metrics(y: np.ndarray, p: np.ndarray, pc: np.ndarray, cfg: dict) -> dict:
    """Checks of forecasts `p` against truth `y`, with climatology `pc` as the reference: Brier score and skill, AUC,
    how often a forecast of at least `hit_p` came true, and per probability band how many forecasts and how many
    came true."""
    out = {"n": int(len(y)), "pos": int(y.sum()), "base": None if not len(y) else round(float(y.mean()), 4)}
    if not len(y):
        return out
    bm, bc = float(np.mean((p - y) ** 2)), float(np.mean((pc - y) ** 2))
    a, ac = auc(y, p), auc(y, pc)
    hit = p >= cfg["hit_p"]
    out.update(auc=None if a is None else round(a, 3), auc_clim=None if ac is None else round(ac, 3),
               brier=round(bm, 5), brier_clim=round(bc, 5), bss=None if bc == 0 else round(1 - bm / bc, 3),
               said=int(hit.sum()), hit=None if not hit.any() else round(float(y[hit].mean()), 3),
               caught=None if not y.any() else round(float(hit[y == 1].mean()), 3))
    bins = []
    edges = cfg["bins"]
    for lo, hi in zip(edges, edges[1:]):
        m = (p >= lo) & (p < hi)
        bins.append({"lo": lo, "hi": min(hi, 1.0), "n": int(m.sum()), "k": int(y[m].sum()),
                     "p": None if not m.any() else round(float(p[m].mean()), 4)})
    out["bins"] = bins
    return out


def penalties(lam: float, cfg: dict) -> np.ndarray:
    """Per input: the light climatology penalty `l2`, `lam` for everything else."""
    return np.array([float(cfg["l2"]) if f in CLIM else float(lam) for f in FEATURES])


def blocks(dv: np.ndarray, k: int) -> tuple[np.ndarray, int]:
    """Fold of each row: the distinct days of `dv` cut into (at most) `k` consecutive blocks."""
    u = np.unique(dv)
    k = max(1, min(int(k), len(u)))
    edges = np.linspace(0, len(u), k + 1).astype(int)
    of = np.zeros(len(u), dtype=int)
    for f in range(k):
        of[edges[f]:edges[f + 1]] = f
    return of[np.searchsorted(u, dv)], k


def with_rate(X: np.ndarray, y_tr: np.ndarray, site_tr: np.ndarray, site: np.ndarray, S: int, prior_n: float):
    """X with the spot-rate input counted from the training rows only."""
    rate = site_rates(y_tr, site_tr, S, prior_n)
    Xf = X.copy()
    Xf[:, FEATURES.index("c_logit")] = _logit(rate[site])
    return Xf, rate


def choose_l2(X: np.ndarray, y: np.ndarray, site: np.ndarray, dv: np.ndarray, S: int, cfg: dict) -> float:
    """Penalty on the non-climatology inputs: blocked cross-validation over the days of these rows, then the largest
    penalty whose Brier score is within one standard error of the best one, the error taken over the fold-by-fold
    differences from the best (folds differ far more in how many cases they hold than penalties differ within a
    fold). Too little to tell -> the largest penalty."""
    grid = sorted(float(x) for x in cfg["l2_grid"])
    if len(grid) == 1:
        return grid[0]
    fold, k = blocks(dv, int(cfg["inner_folds"]))
    sc = np.full((len(grid), k), np.nan)
    for f in range(k):
        tr, te = fold != f, fold == f
        if not te.any() or not tr.any() or y[tr].sum() < 2:
            continue
        Xf, _ = with_rate(X, y[tr], site[tr], site, S, cfg["prior_n"])
        for g, lam in enumerate(grid):
            w, mu, sd = fit_logistic(Xf[tr], y[tr], penalties(lam, cfg))
            sc[g, f] = float(np.mean((predict(w, mu, sd, Xf[te]) - y[te]) ** 2))
    cols = ~np.isnan(sc).any(axis=0)
    if cols.sum() < 2:
        return grid[-1]
    s = sc[:, cols]
    mean = s.mean(axis=1)
    b = int(np.argmin(mean))
    se = (s - s[b]).std(axis=1, ddof=1) / math.sqrt(s.shape[1])
    return max(lam for g, lam in enumerate(grid) if g >= b and mean[g] - mean[b] <= se[g])


def boot_bss(y: np.ndarray, p: np.ndarray, pc: np.ndarray, dv: np.ndarray, n: int, q: float, seed: int = 0):
    """[q, 1-q] quantiles of the Brier skill score of `p` over `pc`, resampling whole days `n` times."""
    u = np.unique(dv)
    if len(u) < 2 or n < 1:
        return None
    day = np.searchsorted(u, dv)
    em = np.bincount(day, weights=(p - y) ** 2, minlength=len(u))
    ec = np.bincount(day, weights=(pc - y) ** 2, minlength=len(u))
    pick = np.random.default_rng(seed).integers(0, len(u), size=(int(n), len(u)))
    bm, bc = em[pick].sum(axis=1), ec[pick].sum(axis=1)
    ok = bc > 0
    if not ok.any():
        return None
    v = 1.0 - bm[ok] / bc[ok]
    return [round(float(np.quantile(v, q)), 3), round(float(np.quantile(v, 1.0 - q)), 3)]


def _pack(w, mu, sd) -> dict:
    return {"coef": [round(float(x), 6) for x in w], "mean": [round(float(x), 6) for x in mu],
            "std": [round(float(x), 6) for x in sd]}


def gate(y: np.ndarray, p: np.ndarray, pc: np.ndarray, dv: np.ndarray, cfg: dict):
    """("model" or "clim", resampled skill range, why not): the model only when it clearly beats climatology here."""
    if int(y.sum()) < int(cfg["gate_min_pos"]):
        return "clim", None, "few"
    rng = boot_bss(y, p, pc, dv, int(cfg["boot"]), float(cfg["gate_q"]))
    bc = float(np.mean((pc - y) ** 2))
    skill = 1.0 - float(np.mean((p - y) ** 2)) / bc if bc > 0 else 0.0
    if rng is not None and rng[0] > 0 and skill >= float(cfg["gate_min"]):
        return "model", rng, None
    return "clim", rng, "no_skill"


def _checks(y, oof, oofc, dv, cfg) -> dict:
    use, rng, why = gate(y, oof, oofc, dv, cfg)
    return {"use": use, "bss_range": rng, "why": why, "days": int(len(np.unique(dv))),
            "model": metrics(y, oof, oofc, cfg), "climatology": metrics(y, oofc, oofc, cfg)}


def train(d: Data, cfg: dict, log=print, learn: np.ndarray | None = None, pages: dict | None = None) -> dict:
    """Per lead: blocked cross-validation (out-of-fold forecasts of the model and of climatology -> checks, and the
    choice between them, overall and per page), then both fitted on everything. `learn` marks the (spot, hour)
    answers to learn from, `pages` the ones each page is checked on (both: every answer). Returns the model."""
    S, H = d.y.shape
    leads = range(1, int(cfg["leads"]) + 1)
    learn = np.ones((S, H), dtype=bool) if learn is None else learn
    pages = pages or {}
    day_of_hour = (d.h0 + np.arange(H) * 3600 + 8 * 3600) // 86400          # local (UTC+8) calendar days
    recent_from = d.h0 + H * 3600 - int(cfg["recent_days"]) * 86400
    out = {"leads": {}, "features": list(FEATURES), "climatology": list(CLIM), "folds": int(cfg["folds"]),
           "lag_h": d.lag_h, "sites": d.sites, "period": [int(d.h0), int(d.h0 + (H - 1) * 3600)],
           "gate_q": float(cfg["gate_q"]), "gate_min": float(cfg["gate_min"]), "gate_min_pos": int(cfg["gate_min_pos"]),
           "boot": int(cfg["boot"]), "pages": sorted(pages)}
    answered = np.unique(day_of_hour[((~np.isnan(d.y)) & learn).any(axis=0)])
    out["days"] = int(len(answered))
    for h in leads:
        X0, y0, src0, I = design(d, h, None)
        tgt = np.minimum(I + h, H - 1)                                        # the forecast hour of each issue
        Srow, Irow = np.where(~np.isnan(y0) & learn[:, tgt])
        if len(Srow) < cfg["min_rows"] or y0[Srow, Irow].sum() < cfg["min_pos"]:
            out["leads"][str(h)] = {"skipped": f"{len(Srow)} rows, {int(y0[Srow, Irow].sum())} positive"}
            continue
        y = y0[Srow, Irow]
        src = src0[Srow, Irow]
        Xr = X0[Srow, Irow, :]
        dv = day_of_hour[tgt[Irow]]                                           # the day of the forecast hour
        fold, k = blocks(dv, int(cfg["folds"]))
        oof = np.full(len(y), np.nan)
        oofc = np.full(len(y), np.nan)
        lams = []
        for f in range(k):
            tr, te = fold != f, fold == f
            if not te.any() or y[tr].sum() < 3:
                continue
            lam = choose_l2(Xr[tr], y[tr], Srow[tr], dv[tr], S, cfg)
            lams.append(lam)
            Xf, _ = with_rate(Xr, y[tr], Srow[tr], Srow, S, cfg["prior_n"])
            w, mu, sd = fit_logistic(Xf[tr], y[tr], penalties(lam, cfg))
            oof[te] = predict(w, mu, sd, Xf[te])
            wc, muc, sdc = fit_logistic(Xf[tr][:, CLIM_IDX], y[tr], cfg["l2"])
            oofc[te] = predict(wc, muc, sdc, Xf[te][:, CLIM_IDX])
        ok = ~np.isnan(oof) & ~np.isnan(oofc)
        lam = choose_l2(Xr, y, Srow, dv, S, cfg)
        Xa, rate = with_rate(Xr, y, Srow, Srow, S, cfg["prior_n"])
        w, mu, sd = fit_logistic(Xa, y, penalties(lam, cfg))
        wc, muc, sdc = fit_logistic(Xa[:, CLIM_IDX], y, cfg["l2"])
        overall = _checks(y[ok], oof[ok], oofc[ok], dv[ok], cfg)
        shown = oof if overall["use"] == "model" else oofc
        t_tgt = d.h0 + tgt[Irow] * 3600
        rec = ok & (t_tgt >= recent_from)
        checked = ok & (src >= 2)
        lead = {**_pack(w, mu, sd), "clim": _pack(wc, muc, sdc), "rate": [round(float(x), 5) for x in rate],
                "l2": lam, "l2_folds": lams, **overall,
                "recent": metrics(y[rec], shown[rec], oofc[rec], cfg),
                "checked": metrics(y[checked], shown[checked], oofc[checked], cfg), "pages": {}}
        for name, pm in pages.items():
            sel = ok & pm[Srow, tgt[Irow]]
            lead["pages"][name] = _checks(y[sel], oof[sel], oofc[sel], dv[sel], cfg)
        out["leads"][str(h)] = lead
        a = lead["model"]
        per_page = " ".join(f"{n}:{v['use']}({v['model']['pos']}/{v['model']['n']})" for n, v in lead["pages"].items())
        log(f"lead {h:2d} h: n={a['n']} pos={a['pos']} days={lead['days']} AUC={a.get('auc')} (clim {a.get('auc_clim')}) "
            f"BSS={a.get('bss')} range={lead['bss_range']} -> {lead['use']}; {per_page}; penalty {lam:g} (folds {lams})")
    return out


def predict_lead(model: dict, h: int, X: np.ndarray, site_idx: np.ndarray):
    """(model probabilities, climatology probabilities, the lead's overall choice) for lead `h`, or None when the lead
    has no model. Each page picks one of the two by its own check (publish)."""
    lead = (model.get("leads") or {}).get(str(h))
    if not lead or "coef" not in lead:
        return None
    rate = np.asarray(lead["rate"], dtype=float)
    X = X.copy()
    X[:, FEATURES.index("c_logit")] = _logit(rate[site_idx])
    p = predict(np.asarray(lead["coef"]), np.asarray(lead["mean"]), np.asarray(lead["std"]), X)
    c = lead.get("clim")
    pc = predict(np.asarray(c["coef"]), np.asarray(c["mean"]), np.asarray(c["std"]), X[:, CLIM_IDX]) if c else p
    return p, pc, lead.get("use", "model")
