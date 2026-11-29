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
import sys
from collections import Counter

from . import backfill, db, pipeline, runner, runreport, timeutil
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
    pend = rp.get("pending") or []
    need = round(sum(float(d.get("weight") or 0.0) for d in pend), 1)
    report["outlook"] = {"days_missing": len(pend), "weight_needed": need,
                         "partial": sum(1 for d in pend if d.get("missing", 0) < (rp.get("spots") or 0)),
                         "next_day": pend[0] if pend else None, "next_at": rp.get("next_at"),
                         "days_to_finish": round(need / q["replay_per_day"], 1) if pend and q["replay_per_day"] > 0
                         else None}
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


def _zh(msg: str) -> str:
    """The budget's own messages (raised inside a fetch) in the report's language."""
    return (str(msg).replace("daily weighted-call budget reached", "24 小時的加權呼叫額度用完")
            .replace("hourly weighted-call budget reached", "這個小時的加權呼叫額度用完")
            .replace(" (the rest is kept for live forecasts)", "（其餘留給即時預報）"))


def markdown(report: dict) -> str:
    """The backfill's own details (the run report adds goals, results and the quota sections)."""
    rp = report.get("replay") or {}
    out = ["### 回溯範圍與新增的日子"]
    rng = rp.get("range") or []
    out.append(f"範圍：{rng[0]} ～ {rng[1]}（{report.get('days_back')} 天，有機場可比對的日出日落地點 {rp.get('spots', 0)} 個）"
               if rng else "範圍：無")
    out.append(f"整天都已在資料庫、這次跳過：{rp.get('already', 0)} 天；只缺部分地點（只補缺的地點）：{rp.get('partial', 0)} 天")
    added = rp.get("added") or []
    if added:
        out += ["", "| 新增的日期 | 補的地點 | 事件窗 | 預報 | 機場標註 | 加權呼叫 |", "|---|---|---|---|---|---|"]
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
        out.append(f"停下原因：{_zh(rp['stopped'])}")
    if rp.get("error"):
        out.append(f"錯誤：{rp['error']}")
    ol = report.get("outlook") or {}
    qa = report.get("quota_after") or {}
    out += ["", "### 回溯進度"]
    nd = ol.get("next_day")
    if nd:
        when = f"最早 {ol['next_at'][11:16]}（{ol['next_at'][:10]}）可以補" if ol.get("next_at") else "24 小時內的額度補不了"
        out.append(f"- 下一天 {nd['date']}（{nd['missing']} 個地點，需 {nd['weight']}）：{when}")
    if ol.get("days_missing"):
        out.append(f"- 還缺 {ol['days_missing']} 天（其中 {ol.get('partial', 0)} 天只缺部分地點），依每天要抓的點數算共需 "
                   f"{ol['weight_needed']} 次加權呼叫；回溯每天可用約 {qa.get('replay_per_day')}（即時預報用剩的部分），"
                   f"若每天都用滿，約 {ol.get('days_to_finish')} 天補完")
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
                       + (f"AUC {v['auc']}" if v.get("auc") is not None else "AUC 無法計算（只有一類）")
                       + (f"（{ci[0]}～{ci[1]}）" if len(ci) == 2 and ci[0] is not None else ""))
        for n in report.get("notes") or []:
            out.append(f"- {n}")
    out.append("")
    return "\n".join(out)


def part(report: dict, learn: bool = True) -> runreport.Part:
    """The backfill's goals and results for the run report."""
    rp = report.get("replay") or {}
    ol = report.get("outlook") or {}
    p = runreport.Part("backfill-detail")
    p.goal(f"補齊過去 {report.get('days_back')} 天缺的回推預報（{rp.get('spots', '?')} 個有機場可比對的日出日落地點；"
           "資料庫已有的日子與地點跳過，只抓缺的）")
    p.goal("替新的事件窗抓機場報文標註")
    if learn:
        p.goal("更新模式權重、檢查各景觀的機率校準、重算驗證指標")
    p.ok("辨識資料庫已有的資料", f"整天都有的 {rp.get('already', 0)} 天跳過；只缺部分地點的 {rp.get('partial', 0)} 天只補缺的地點")
    labs = report.get("labels_added") or {}
    for d in rp.get("added") or []:
        lab = labs.get(d["date"], {}).get("obs_metar", 0)
        p.ok(f"補 {d['date']}", f"{d.get('spots')} 個地點、{d.get('windows')} 個事件窗、{d.get('predictions')} 筆預報、"
                                f"機場標註 {lab} 筆、{d.get('weight')} 次加權呼叫")
    for d in rp.get("failed") or []:
        p.failed(f"補 {d['date']}", d.get("error", ""))
    if rp.get("error"):
        p.failed("回溯", rp["error"])
    if ol.get("days_missing"):
        nd = ol.get("next_day") or {}
        when = f"下一天 {nd.get('date')} 最早 {ol['next_at'][5:16].replace('T', ' ')} 可以補" if ol.get("next_at") else ""
        p.skipped(f"還缺的 {ol['days_missing']} 天", "；".join(x for x in (_zh(rp.get("stopped") or "額度留給下一次"), when) if x))
    tot = Counter()
    for c in labs.values():
        tot.update(c)
    if tot:
        p.ok("實況標註", "、".join(f"{SOURCE_ZH.get(k, k)} {v} 筆" for k, v in tot.items()))
    if "weights_after" in report:
        wb, wa = report["weights_before"]["weights"], report["weights_after"]["weights"]
        p.ok("模式權重", "、".join(f"{runreport.MODEL_ZH.get(m, m)} {wb.get(m, 1.0):.2f}→{wa.get(m, 1.0):.2f}" for m in sorted(wa)
                                if m in runreport.MODEL_ZH))
    p.details = markdown(report)
    return p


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
        print(markdown(rep))
        try:
            part(rep, not args.no_learn).save()     # the workflow's last step turns it into the run report
        except OSError as exc:
            print(f"runreport: {exc}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
