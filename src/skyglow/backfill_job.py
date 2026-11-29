"""Backfill and learning in one run (the backfill workflow).

1. Replay: every day of the last `--days-back` days (90 by default) on which a sunrise/sunset spot with an airport
   still has no forecast in the database; days and spots already there are skipped, nothing is fetched twice.
   It stops where the Open-Meteo budget stops it (the live forecasts keep their share).
2. Labels: airport reports (IEM) for the replayed windows that have none yet.
3. Learning: member weights, the probability calibration check per family, verification summaries.
4. Report: days added, calls spent, calls left, days still missing and when they should be done; written to the job
   summary, printed, and kept in `backfill_report.json` for the 判讀與資料 page.

    python -m skyglow.backfill_job [--days-back 90] [--max-days 0] [--no-learn]
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter

from . import backfill, db, pipeline, runner, timeutil
from .label import conditions
from .models import physics, registry
from .verify import backtest

REPORT_FILE = "backfill_report.json"
KEEP_RUNS = 20
SOURCE_ZH = {"obs_metar": "機場報文", "obs_station": "氣象署測站", "report": "人工回報"}
FAM_ZH = {"FIRE": "火燒雲", "SEA": "雲海", "GLAZE": "琉璃光"}


def _weights(conn) -> dict:
    p = db.loads(registry.champion(conn, registry.PHYSICS)["params"]) or {}
    return {"weights": {k: round(float(v), 3) for k, v in (p.get("model_weights") or {}).items()},
            "gap": p.get("model_brier_gap"), "windows": p.get("model_windows"), "days": p.get("model_days")}


def _labels_by_day(conn, since: int) -> dict:
    out: dict = {}
    for r in conn.execute("""SELECT l.source, w.target_key FROM label l JOIN event_window w ON w.window_id=l.window_id
                             WHERE l.created_at>=?""", (since,)):
        day = str(r["target_key"])[:10]
        out.setdefault(day, Counter())[r["source"]] += 1
    return {d: dict(c) for d, c in sorted(out.items())}


def _verification(conn, settings, now: int, days: int) -> dict:
    bins = backtest.condition_bins(conn, settings, now, days=days)
    out = {}
    for fam, by_src in (bins.get("families") or {}).items():
        for src, v in by_src.items():
            out[f"{fam}:{src}"] = {"n": v["n"], "occurred": v["occurred"], "auc": v["auc"], "auc_ci": v.get("auc_ci"),
                                   "origins": v.get("origins"), "first": v.get("first"), "last": v.get("last")}
    return out


def job(ctx, days_back: int, max_days: int, learn: bool) -> dict:
    s, conn, now = ctx.settings, ctx.conn, ctx.now
    report: dict = {"started": timeutil.iso_local(now), "days_back": days_back}
    registry.ensure_defaults(conn, s, now)
    db.sync_sites(conn, s.sites, now)
    conn.commit()
    pipeline.ensure_terrain(ctx)
    s = ctx.settings
    report["quota_before"] = backfill.quota(conn, s, now)
    with pipeline.Step(ctx, "replay", fatal=False):
        report["replay"] = backfill.run(ctx, days_back, max_days)
    with pipeline.Step(ctx, "labels", fatal=False):
        st = conditions.update(conn, s, ctx.transport, now, lookback_days=days_back + 2)
        report["label_status"] = {k: v for k, v in (st or {}).items() if k in ("metar", "station")}
    report["labels_added"] = _labels_by_day(conn, now)
    if learn:
        report["weights_before"] = _weights(conn)
        notes: list[str] = []
        with pipeline.Step(ctx, "learn_weights", fatal=False):
            physics.learn(conn, s, now, notes)
        for fam in registry.FAMILIES:
            with pipeline.Step(ctx, f"calibration_{fam}", fatal=False):
                backtest.check_rollback(conn, s, fam, now, notes)
                backtest.consider_challenger(conn, s, fam, now, notes)
        with pipeline.Step(ctx, "verify", fatal=False):
            backtest.rollup(conn, s, now)
            backtest.baselines(conn, s, now)
            backtest.aux_summary(conn, s, now)
            report["verification"] = _verification(conn, s, now, max(90, days_back))
        report["weights_after"] = _weights(conn)
        report["calibration"] = backtest.calibration_progress(conn, s)
        report["notes"] = notes
    end = timeutil.now_ts()
    report["finished"] = timeutil.iso_local(end)
    report["quota_after"] = q = backfill.quota(conn, s, end)
    rp = report.get("replay") or {}
    added = rp.get("added") or []
    per_day = (sum(d.get("weight", 0) for d in added) / len(added)) if added else 440.0
    need = round(per_day * len(rp.get("pending") or []), 0)
    report["outlook"] = {"weight_per_day": round(per_day, 1), "days_missing": len(rp.get("pending") or []),
                         "weight_needed": need,
                         "days_to_finish": round(need / q["replay_per_day"], 1) if q["replay_per_day"] > 0 else None}
    conn.commit()
    save(s.home, report)
    ctx.background["backfill"] = {k: report[k] for k in ("outlook",)}
    return report


def save(home, report: dict) -> None:
    path = home / REPORT_FILE
    try:
        old = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    runs = ([report] + (old.get("runs") or []))[:KEEP_RUNS]
    path.write_text(json.dumps({"last": report, "runs": runs}, ensure_ascii=False), encoding="utf-8")


def markdown(report: dict) -> str:
    rp = report.get("replay") or {}
    qb, qa = report.get("quota_before") or {}, report.get("quota_after") or {}
    out = [f"## 回溯與學習 {report.get('started', '')}", ""]
    rng = rp.get("range") or []
    out.append(f"範圍：{rng[0]} ～ {rng[1]}（{report.get('days_back')} 天，有機場可比對的日出日落地點 {rp.get('spots', 0)} 個）"
               if rng else "範圍：無")
    out.append(f"已經在資料庫、這次跳過：{rp.get('already', 0)} 天")
    added = rp.get("added") or []
    if added:
        out += ["", "| 新增的日期 | 地點 | 事件窗 | 預報 | 機場標註 | 加權呼叫 |", "|---|---|---|---|---|---|"]
        labs = report.get("labels_added") or {}
        for d in added:
            lab = labs.get(d["date"], {}).get("obs_metar", 0)
            out.append(f"| {d['date']} | {d.get('spots', '')} | {d.get('windows', '')} | {d.get('predictions', '')} "
                       f"| {lab} | {d.get('weight', '')} |")
    else:
        out.append("這次沒有新增日期。")
    if rp.get("failed"):
        out.append("失敗：" + "、".join(f"{d['date']}（{d.get('error', '')[:60]}）" for d in rp["failed"]))
    if rp.get("stopped"):
        out.append(f"停下原因：{rp['stopped']}")
    out += ["", "### 免費額度（Open-Meteo，加權呼叫）",
            f"- 這次用掉：{rp.get('weight', 0)}",
            f"- 過去 24 小時：{qb.get('used_24h')} → {qa.get('used_24h')}（本專案上限 {int(qa.get('cap', {}).get('per_day', 8000))}，"
            f"免費版上限 {qa.get('free_tier', {}).get('per_day', 10000)}）",
            f"- 現在還剩：本專案上限內 {qa.get('left_24h_cap')}、免費版上限內 {qa.get('left_24h_free')}；"
            f"其中留給即時預報 {qa.get('live_reserve')}，回溯現在還能用 {qa.get('replay_room_now')}",
            f"- 回溯每天可用約 {qa.get('replay_per_day')}（24 小時滾動計算，舊的用量滿 24 小時後釋出）"]
    ol = report.get("outlook") or {}
    if ol.get("days_missing"):
        out.append(f"- 還缺 {ol['days_missing']} 天，約需 {int(ol['weight_needed'])} 次加權呼叫"
                   f"（每天約 {ol['weight_per_day']}），推估 {ol.get('days_to_finish')} 天補完")
    else:
        out.append("- 範圍內的日期都已補齊")
    labs = report.get("labels_added") or {}
    if labs:
        tot = Counter()
        for c in labs.values():
            tot.update(c)
        out += ["", "### 新增的實況標註", "- " + "、".join(f"{SOURCE_ZH.get(k, k)} {v} 筆" for k, v in tot.items())]
    if "weights_after" in report:
        wb, wa = report["weights_before"]["weights"], report["weights_after"]["weights"]
        out += ["", "### 學習結果",
                "- 模式權重：" + "、".join(f"{m} {wb.get(m, 1.0):.2f}→{wa.get(m, 1.0):.2f}" for m in sorted(wa)
                                       if m in ("dwd_icon_seamless", "ecmwf_ifs025", "ncep_gfs_seamless"))]
        gap = report["weights_after"].get("gap") or {}
        for m, g in gap.items():
            if g and m in ("ecmwf_ifs025", "ncep_gfs_seamless", "dwd_icon_seamless") and g != [0.0, 0.0, 0.0]:
                out.append(f"  - {m} 比最好的成員差 {g[0]:+.4f}（95% 區間 {g[1]:+.4f} ～ {g[2]:+.4f}，"
                           f"{'區間不含 0，權重下調' if g[1] > 0 else '區間含 0，不調整'}）")
        for fam, c in (report.get("calibration") or {}).items():
            out.append(f"- {FAM_ZH.get(fam, fam)}機率校準：{c['windows']}/{c['need_windows']} 窗，發生 {c['occurred']}、"
                       f"沒發生 {c['not_occurred']}（各需 {c['need_each']}）"
                       + (f"；不拿來校準：{'、'.join(SOURCE_ZH.get(x, x) for x in c['excluded'])}" if c.get("excluded") else ""))
        for k, v in (report.get("verification") or {}).items():
            fam, src = k.split(":")
            ci = v.get("auc_ci") or []
            out.append(f"- {FAM_ZH.get(fam, fam)}・{SOURCE_ZH.get(src, src)}：{v['n']} 窗、條件符合 {v['occurred']}，"
                       f"AUC {v['auc']}" + (f"（{ci[0]}～{ci[1]}）" if len(ci) == 2 and ci[0] is not None else ""))
        for n in report.get("notes") or []:
            out.append(f"- {n}")
    out.append("")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m skyglow.backfill_job", description=__doc__.split("\n")[0])
    ap.add_argument("--days-back", type=int, default=0, help="0 = hindcast.default_days")
    ap.add_argument("--max-days", type=int, default=0, help="0 = as many as the budget allows")
    ap.add_argument("--no-learn", action="store_true")
    args = ap.parse_args(argv)
    holder: dict = {}

    def fn(ctx):
        days = args.days_back or int(ctx.settings.models["hindcast"]["default_days"])
        holder["report"] = job(ctx, days, args.max_days, not args.no_learn)
        return ctx

    code = runner.run("backfill", fn)
    rep = holder.get("report")
    if rep:
        md = markdown(rep)
        print(md)
        target = os.environ.get("GITHUB_STEP_SUMMARY")
        if target:
            with open(target, "a", encoding="utf-8") as f:
                f.write(md)
    return code


if __name__ == "__main__":
    sys.exit(main())
