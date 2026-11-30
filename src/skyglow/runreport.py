"""Run reports: every workflow run ends with one, in the same four parts.

  本輪目標        what this run set out to do
  成功與失敗      each target or event that succeeded, failed or was skipped
  消耗的額度      what the run spent: Open-Meteo weighted calls, CWA and meteoblue calls, camera pictures, GitHub API
                 requests, Actions time
  預計剩下的額度  what is left now, and what should be left 24 hours from now if use stays as in the last 24 hours

The run's own steps write pieces ("parts") into SKYGLOW_REPORT_DIR: runner.run does it for every Python run that holds
the state (hourly, nightly, backfill); capture, discovery, the issue intake and the tests add their own. The last step
of each workflow (`python -m skyglow.runreport finish`) merges the parts with the outcomes of the workflow's steps and
the quota figures, writes the job summary (the run's page on GitHub), and keeps the report in the "skyglow-state"
release as report-<workflow>.json (the last 20 runs). The hourly job gathers those files into data/reports.json for
the 判讀與資料 page.

Every quota figure is a measurement, never an estimate shown as one:
- Open-Meteo: the weights recorded in nwp_run by the job that holds the state; jobs without the database show the last
  snapshot (quota.json, written by the last job that held the state) with its time.
- GitHub API: our own requests, counted as they are made (state.GitHub, skyglow.kick, this module; one byte per
  request in SKYGLOW_REPORT_DIR, so the job's separate Python processes add up); the gh commands of the workflow files
  are not counted. What is left comes from GET /rate_limit, which does not count against the limit. (Differences of
  two rate_limit readings were tried first: within one job on 2026-11-30 "used" went from 68 to 66, so the window
  is not fixed and the difference is not this job's use.)
- Actions time: the run's start and end. "GitHub Actions usage is free for standard GitHub-hosted runners in public
  repositories, and for self-hosted runners" (docs.github.com, Billing and usage, read 2026-11-30).
The 24-hour outlook assumes the live forecasts use what they used in the last 24 hours and the replay uses its share
while days are missing; it says so wherever it is shown.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import db, redact, settings as settings_mod, timeutil

API = "https://api.github.com"
KEEP_RUNS = 20
REPORT_ASSET = "report-{}.json"
QUOTA_ASSET = "quota.json"
WORKFLOW_ZH = {"hourly": "每小時預報", "capture": "鏡頭擷取", "discover": "找鏡頭", "intake": "處理網頁送出的 Issue",
               "test": "程式測試", "backfill": "回溯與學習"}
STATUS_ZH = {"ok": "成功", "partial": "部分失敗", "failed": "失敗", "skipped": "略過"}
OUTCOME_ZH = {"success": "成功", "failure": "失敗", "cancelled": "取消", "skipped": "略過", "": "未執行"}
EVENT_ZH = {"schedule": "GitHub 排程", "workflow_dispatch": "手動或其他工作啟動", "issues": "網頁送出的 Issue",
            "push": "推送程式", "local": "本機"}
STEP_ZH = {
    "preflight": "事前檢查", "windows": "事件窗", "ingest": "下載預報", "score": "計分", "capture_plan": "擷取排程",
    "label": "人工回報與鏡頭標註", "obs_labels": "觀測標註", "replay": "回溯", "evaluate": "驗證", "export": "輸出網頁資料",
    "cameras": "鏡頭清單", "judges": "影像判讀", "review_sheet": "抽查表", "physics": "物理參數", "metrics": "指標",
    "baselines": "基準比較", "positive_only": "正例排名", "drift": "分數偏移", "review": "抽查", "prune": "清理",
    "backup": "備份", "labels": "機場報文標註", "learn_weights": "模式權重", "verify": "驗證", "terrain": "地形資料",
}
MODEL_ZH = {"ecmwf_ifs025": "ECMWF IFS", "ncep_gfs_seamless": "NOAA GFS", "dwd_icon_seamless": "DWD ICON"}
LIVE_KINDS = ("site_p:", "site_f:", "path", "aq")
REPLAY_KINDS = ("hc_",)
# Open-Meteo free API (non-commercial): 600 calls a minute, 5,000 an hour, 10,000 a day (open-meteo.com terms)
FREE_TIER = {"per_minute": 600, "per_hour": 5000, "per_day": 10000}
GOALS = {
    "hourly": ["為 {spots} 個攝影點更新火燒雲、雲海、琉璃光預報（未來 {horizon} 小時的事件窗）",
               "下載模式預報（DWD ICON、ECMWF IFS、NOAA GFS）、光路雲量與空氣品質；未到更新時間的沿用上一輪",
               "替已結束的事件窗補實況標註（機場報文、氣象署測站、網頁抽查與鏡頭判讀）",
               "額度允許時補過去缺的日子（每輪最多 {replay_days} 天）",
               "安排接下來的鏡頭擷取，更新驗證指標，輸出網頁資料"],
    "nightly": ["重新學習鏡頭判讀器、模式權重與物理參數", "檢查各景觀的機率校準是否可以啟用或要退回",
                "更新驗證指標、基準比較與分數偏移", "清理過期資料、寫每日備份"],
}


def _iso(ts) -> str | None:
    return timeutil.iso_local(ts) if ts else None


def _num(v, nd: int = 1) -> str:
    if v is None:
        return "—"
    v = float(v)
    return f"{v:,.0f}" if nd == 0 or v.is_integer() else f"{v:,.{nd}f}"


def report_dir(create: bool = True) -> Path | None:
    """Where parts go: SKYGLOW_REPORT_DIR, else RUNNER_TEMP/skyglow-report inside GitHub Actions, else nowhere (a
    local run writes no parts unless asked to)."""
    d = os.environ.get("SKYGLOW_REPORT_DIR")
    if not d and os.environ.get("RUNNER_TEMP"):
        d = os.path.join(os.environ["RUNNER_TEMP"], "skyglow-report")
    if not d:
        return None
    p = Path(d)
    if create:
        p.mkdir(parents=True, exist_ok=True)
    return p


class Part:
    """One piece of a run report, written by one step."""

    def __init__(self, name: str, title: str | None = None):
        self.name, self.title = name, title
        self.goals: list[str] = []
        self.results: list[dict] = []
        self.events: list[str] = []
        self.used: dict[str, float] = {}
        self.quota: dict | None = None
        self.details = ""
        self.steps: dict[str, str] = {}
        self.skipped_run = False
        self.order = 50              # parts are shown by order, then by time (the guard first, the deployment last)
        self.github_used: int | None = None

    def goal(self, text: str) -> Part:
        if text and text not in self.goals:
            self.goals.append(text)
        return self

    def _add(self, status: str, target: str, detail: str = "") -> Part:
        self.results.append({"target": str(target), "status": status, "detail": redact.text(str(detail or ""))[:400]})
        return self

    def ok(self, target: str, detail: str = "") -> Part:
        return self._add("ok", target, detail)

    def failed(self, target: str, detail: str = "") -> Part:
        return self._add("failed", target, detail)

    def skipped(self, target: str, detail: str = "") -> Part:
        return self._add("skipped", target, detail)

    def event(self, text: str) -> Part:
        if text:
            self.events.append(redact.text(str(text))[:400])
        return self

    def use(self, key: str, amount: float) -> Part:
        if amount:
            self.used[key] = round(self.used.get(key, 0) + float(amount), 1)
        return self

    def to_dict(self) -> dict:
        return {"name": self.name, "title": self.title, "at": time.time(), "goals": self.goals, "results": self.results,
                "events": self.events, "used": self.used, "quota": self.quota, "details": self.details,
                "steps": self.steps, "skipped_run": self.skipped_run, "order": self.order,
                "github_used": self.github_used}

    def save(self, folder: Path | None = None) -> Path | None:
        folder = folder or report_dir()
        if folder is None:
            return None
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"part-{self.name}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.to_dict(), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
        return path


# ---------------------------------------------------------------- quota measurements

def _group(kind: str) -> str:
    kind = str(kind)
    if kind.startswith(REPLAY_KINDS):
        return "replay"
    if kind.startswith(LIVE_KINDS):
        return "live"
    return "other"


def _replay_need(settings) -> float | None:
    """Weighted calls the replay still needs, from the last backfill report (None when unknown)."""
    try:
        body = json.loads((settings.home / "backfill_report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    ol = (body.get("last") or {}).get("outlook") or {}
    if ol.get("days_missing") == 0:
        return 0.0
    v = ol.get("weight_needed")
    return float(v) if v is not None else None


def openmeteo_status(conn, settings, now: int, since: int | None = None) -> dict:
    """Weighted Open-Meteo calls of the last 24 hours and hour (and since `since`), what is left against this
    project's caps and the free tier, and what should be left after the next 24 hours at the present rate."""
    limits = settings.models.get("budget") or {}
    per_day, per_hour = float(limits.get("per_day", 8000)), float(limits.get("per_hour", 4000))
    lo = min(now - 86400, since if since is not None else now)
    rows = conn.execute("SELECT kind, weight, fetched_at FROM nwp_run WHERE fetched_at>=?", (lo,)).fetchall()
    g24 = {"live": 0.0, "replay": 0.0, "other": 0.0}
    run = {"live": 0.0, "replay": 0.0, "other": 0.0}
    used_1h = 0.0
    for r in rows:
        w, t, g = float(r["weight"] or 0.0), int(r["fetched_at"]), _group(r["kind"])
        if t >= now - 86400:
            g24[g] += w
            if t >= now - 3600:
                used_1h += w
        if since is not None and t >= since:
            run[g] += w
    used_24h = sum(g24.values())
    n_runs = conn.execute("SELECT COUNT(*) FROM run_log WHERE kind='hourly' AND started_at>=? AND status IN "
                          "('ok','partial')", (now - 86400,)).fetchone()[0]
    reserve = max(float(limits.get("backfill_reserve_day", 3500)), 1.2 * g24["live"])
    replay_per_day = max(0.0, per_day - reserve)
    need = _replay_need(settings)
    replay_next = replay_per_day if need is None else min(replay_per_day, need)
    total = g24["live"] + replay_next + g24["other"]
    out = {"as_of": _iso(now), "used_24h": round(used_24h, 1), "used_1h": round(used_1h, 1),
           "by_kind_24h": {k: round(v, 1) for k, v in g24.items()},
           "cap": {"per_day": per_day, "per_hour": per_hour}, "free": FREE_TIER,
           "left_24h_cap": round(per_day - used_24h, 1), "left_24h_free": round(FREE_TIER["per_day"] - used_24h, 1),
           "left_1h_cap": round(per_hour - used_1h, 1), "left_1h_free": round(FREE_TIER["per_hour"] - used_1h, 1),
           "hourly_runs_24h": n_runs, "live_per_run": round(g24["live"] / n_runs, 1) if n_runs else None,
           "replay_per_day": round(replay_per_day, 1), "replay_need": None if need is None else round(need, 1),
           "next_24h": {"live": round(g24["live"], 1), "replay": round(replay_next, 1), "other": round(g24["other"], 1),
                        "total": round(total, 1), "left_cap": round(per_day - total, 1),
                        "left_free": round(FREE_TIER["per_day"] - total, 1)}}
    if since is not None:
        out["used_run"] = {k: round(v, 1) for k, v in run.items()}
        out["used_run_total"] = round(sum(run.values()), 1)
    return out


def calls_since(conn, since: int) -> dict:
    """Calls that carry no Open-Meteo weight but are worth counting: CWA and meteoblue."""
    out = {"cwa": 0, "meteoblue": 0}
    for r in conn.execute("SELECT kind FROM nwp_run WHERE fetched_at>=?", (since,)):
        k = str(r["kind"])
        if k.startswith("cwa"):
            out["cwa"] += 1
        elif k.startswith("meteoblue"):
            out["meteoblue"] += 1
    return out


GITHUB_HOSTS = ("api.github.com", "uploads.github.com")


def _calls_file(folder: Path) -> Path:
    return folder / f"github-calls-{os.environ.get('GITHUB_JOB') or 'job'}.log"


def count_github_call(url: str) -> None:
    """One request of ours to the GitHub API, remembered for this job's report (one byte per request, appended, so
    the separate Python processes of a job add up). GET /rate_limit is not counted: GitHub does not count it either."""
    from urllib.parse import urlparse

    u = urlparse(str(url))
    if (u.hostname or "") not in GITHUB_HOSTS or u.path.rstrip("/") == "/rate_limit":
        return
    folder = report_dir(create=False)
    if folder is None:
        return
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with _calls_file(folder).open("a", encoding="ascii") as f:
            f.write(".")
    except OSError:
        pass


def github_calls(folder: Path | None) -> int | None:
    if folder is None:
        return None
    try:
        return _calls_file(folder).stat().st_size
    except OSError:
        return 0


def github_rate(session=None) -> dict | None:
    """GITHUB_TOKEN's core rate limit (GET /rate_limit does not count against it)."""
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if not token:
        return None
    try:
        import requests

        s = session or requests
        r = s.get(f"{API}/rate_limit", timeout=15, headers={"Authorization": f"Bearer {token}",
                                                           "Accept": "application/vnd.github+json",
                                                           "User-Agent": "skyglow-tw"})
        core = r.json()["resources"]["core"]
        return {"limit": int(core["limit"]), "remaining": int(core["remaining"]), "used": int(core["used"]),
                "reset": int(core["reset"])}
    except Exception:
        return None


def run_started(session=None) -> int | None:
    """When this workflow run started (GitHub's own record), for the run's duration."""
    repo, run_id, token = (os.environ.get(k) for k in ("GITHUB_REPOSITORY", "GITHUB_RUN_ID", "GITHUB_TOKEN"))
    if not (repo and run_id and token):
        return None
    try:
        import requests

        s = session or requests
        count_github_call(f"{API}/repos/{repo}/actions/runs/{run_id}")
        r = s.get(f"{API}/repos/{repo}/actions/runs/{run_id}", timeout=15,
                  headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                           "User-Agent": "skyglow-tw"})
        return timeutil.parse_iso(r.json()["run_started_at"].replace("Z", "+00:00"))
    except Exception:
        return None


# ---------------------------------------------------------------- the release store

def _gh():
    from . import state

    return state.client()


def _download_json(name: str) -> dict | None:
    gh = _gh()
    if gh is None:
        return None
    import tempfile

    from . import state

    with tempfile.TemporaryDirectory() as tmp:
        dest = Path(tmp) / name
        try:
            if not state.get(gh, state.STATE_TAG, name, dest):
                return None
            return json.loads(dest.read_text(encoding="utf-8"))
        except Exception:
            return None


def _upload_json(name: str, body) -> bool:
    gh = _gh()
    if gh is None:
        return False
    import tempfile

    from . import state

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / name
        path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
        try:
            state.put(gh, state.STATE_TAG, path, name)
            return True
        except Exception as exc:
            print(f"runreport: could not upload {name}: {redact.text(str(exc))[:200]}", file=sys.stderr)
            return False


def snapshot(settings, now: int | None = None, upload: bool = True) -> dict | None:
    """Open-Meteo figures from the local database (a job that holds the state), shared as quota.json."""
    if not settings.db_path.exists():
        return None
    now = now or timeutil.now_ts()
    conn = db.connect(settings.db_path)
    try:
        st = openmeteo_status(conn, settings, now)
    finally:
        conn.close()
    if upload:
        _upload_json(QUOTA_ASSET, st)
    return st


# ---------------------------------------------------------------- composing

def _start_file(folder: Path) -> Path:
    # one per job: each job has its own GITHUB_TOKEN, whose rate-limit window is its own
    return folder / f"start-{os.environ.get('GITHUB_JOB') or 'job'}.json"


def start(folder: Path | None = None) -> dict:
    folder = folder or report_dir()
    body = {"t": time.time(), "github": github_rate()}
    if folder is not None:
        _start_file(folder).write_text(json.dumps(body), encoding="utf-8")
    return body


def job_start(folder: Path | None) -> dict:
    try:
        return json.loads(_start_file(folder).read_text(encoding="utf-8")) if folder else {}
    except (OSError, ValueError):
        return {}


def load_parts(folder: Path) -> list[dict]:
    out = []
    for p in sorted(folder.glob("part-*.json")) if folder and folder.exists() else []:
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda d: (d.get("order", 50), d.get("at") or 0))


def compose(workflow: str, parts: list[dict], steps: dict[str, str] | None = None, *, title: str | None = None,
            started: float | None = None, finished: float | None = None, openmeteo: dict | None = None,
            github: dict | None = None, github_used: int | None = None, env=os.environ) -> dict:
    steps = {k: v for k, v in (steps or {}).items()}
    for p in parts:
        for k, v in (p.get("steps") or {}).items():
            steps.setdefault(k, v)
    finished = finished or time.time()
    goals, results, events, used, details = [], [], [], {}, []
    skipped_run = False
    for p in parts:
        for g in p.get("goals") or []:
            if g not in goals:
                goals.append(g)
        results += p.get("results") or []
        events += p.get("events") or []
        for k, v in (p.get("used") or {}).items():
            used[k] = round(used.get(k, 0) + float(v), 1)
        if p.get("details"):
            details.append(p["details"])
        skipped_run = skipped_run or bool(p.get("skipped_run"))
    bad = {k: v for k, v in steps.items() if v in ("failure", "cancelled")}
    for k, v in bad.items():
        results.append({"target": f"步驟：{k}", "status": "failed", "detail": OUTCOME_ZH.get(v, v)})
    n = {s: sum(1 for r in results if r["status"] == s) for s in ("ok", "failed", "skipped")}
    if bad:
        status = "failed"
    elif skipped_run and not n["ok"] and not n["failed"]:
        status = "skipped"
    elif n["failed"]:
        status = "partial"
    else:
        status = "ok"
    repo, run_id = env.get("GITHUB_REPOSITORY"), env.get("GITHUB_RUN_ID")
    used_gh = github_used
    for p in parts:                                  # other jobs of the run counted their own requests
        if p.get("github_used") is not None:
            used_gh = (used_gh or 0) + int(p["github_used"])
    return {
        "workflow": workflow, "title": title or WORKFLOW_ZH.get(workflow, workflow), "status": status,
        "run_id": int(run_id) if run_id and run_id.isdigit() else None,
        "run_url": f"{env.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo}/actions/runs/{run_id}" if repo and run_id else None,
        "event": env.get("GITHUB_EVENT_NAME", "local"), "sha": (env.get("GITHUB_SHA") or "")[:7] or None,
        "started": _iso(started) if started else None, "finished": _iso(finished),
        "seconds": round(finished - started) if started is not None else None,
        "goals": goals, "results": results, "counts": n, "events": events[:30], "steps": steps,
        "used": used, "openmeteo": openmeteo, "github": github, "github_used": used_gh,
        "billing": "public" if env.get("GITHUB_ACTIONS") == "true" else None,
        "details": "\n\n".join(details)[:12000],
    }


def _duration(sec) -> str:
    if sec is None:
        return "—"
    m, s = divmod(int(sec), 60)
    return f"{m} 分 {s} 秒" if m else f"{s} 秒"


def markdown(rep: dict) -> str:
    when = (rep.get("finished") or "")[:16].replace("T", " ")
    out = [f"## {rep['title']}｜{when}｜{STATUS_ZH.get(rep['status'], rep['status'])}", ""]
    meta = [f"觸發：{EVENT_ZH.get(rep.get('event'), rep.get('event'))}", f"耗時 {_duration(rep.get('seconds'))}"]
    if rep.get("sha"):
        meta.append(f"程式版本 {rep['sha']}")
    out.append("；".join(meta) + (f"｜[GitHub 執行紀錄]({rep['run_url']})" if rep.get("run_url") else ""))
    out += ["", "### 本輪目標"] + [f"- {g}" for g in rep.get("goals") or ["（這一輪沒有登記目標）"]]
    c = rep.get("counts") or {}
    out += ["", f"### 成功與失敗（成功 {c.get('ok', 0)}、失敗 {c.get('failed', 0)}、略過 {c.get('skipped', 0)}）"]
    for status, head in (("failed", "失敗"), ("ok", "成功"), ("skipped", "略過")):
        rows = [r for r in rep.get("results") or [] if r["status"] == status]
        if rows:
            out.append(f"**{head}**")
            out += [f"- {r['target']}" + (f"：{r['detail']}" if r.get("detail") else "") for r in rows]
    steps = rep.get("steps") or {}
    if steps:
        out.append("**各步驟**：" + "、".join(f"{k} {OUTCOME_ZH.get(v, v)}" for k, v in steps.items()))
    if rep.get("events"):
        out.append("**事件**")
        out += [f"- {e}" for e in rep["events"]]
    out += ["", "### 消耗的額度"]
    om = rep.get("openmeteo") or {}
    used = rep.get("used") or {}
    run = om.get("used_run") if om.get("used_run") is not None else None
    if run is not None or "openmeteo" in used:
        total = om.get("used_run_total", used.get("openmeteo", 0.0))
        split = f"（即時預報 {_num(run['live'])}、回溯 {_num(run['replay'])}、其他 {_num(run['other'])}）" if run else ""
        out.append(f"- Open-Meteo：本輪 {_num(total)} 次加權呼叫{split}")
    elif rep.get("workflow") in ("hourly", "backfill"):
        out.append("- Open-Meteo：本輪 0（這一輪沒有下載）")
    else:
        out.append("- Open-Meteo：本輪 0（這個工作不呼叫 Open-Meteo）")
    if used.get("cwa") or used.get("meteoblue"):
        out.append(f"- 氣象署開放資料 {int(used.get('cwa', 0))} 次、meteoblue {int(used.get('meteoblue', 0))} 次"
                   "（meteoblue 本專案每天最多 3 次；氣象署本專案未設上限）")
    if used.get("thb"):
        out.append(f"- 公路局即時影像：{int(used['thb'])} 張（不計額度）")
    gh = rep.get("github")
    if rep.get("github_used") is not None:
        out.append(f"- GitHub API：本輪程式發出 {rep['github_used']} 次請求（存取資料、上傳下載；"
                   "workflow 本身的 gh 指令與報告最後上傳的幾次沒有算進來）")
    if rep.get("seconds") is not None:
        out.append(f"- GitHub Actions：{_duration(rep['seconds'])}" +
                   ("（公開 repo 的標準 runner 不計費、不限分鐘）" if rep.get("billing") == "public" else ""))
    out += ["", "### 預計剩下的額度"]
    if om.get("used_24h") is not None:
        src = f"（{om['as_of'][5:16].replace('T', ' ')} 的快照）" if om.get("snapshot") else f"（{om['as_of'][11:16]}）"
        cap, free = om.get("cap") or {}, om.get("free") or FREE_TIER
        out.append(f"- Open-Meteo 過去 24 小時已用 {_num(om['used_24h'])}{src}：本專案上限 {_num(cap.get('per_day'), 0)} 內剩 "
                   f"{_num(om['left_24h_cap'])}，免費版 {_num(free['per_day'], 0)} 內剩 {_num(om['left_24h_free'])}")
        out.append(f"- Open-Meteo 這一小時已用 {_num(om['used_1h'])}：本專案上限 {_num(cap.get('per_hour'), 0)} 內剩 "
                   f"{_num(om['left_1h_cap'])}，免費版 {_num(free['per_hour'], 0)} 內剩 {_num(om['left_1h_free'])}")
        nx = om.get("next_24h") or {}
        runs = om.get("hourly_runs_24h")
        per = f"過去 24 小時 {runs} 輪、每輪約 {_num(om.get('live_per_run'))}" if runs else "過去 24 小時沒有成功的每小時預報"
        out.append(f"- 未來 24 小時預計用掉約 {_num(nx.get('total'))}（即時預報 {_num(nx.get('live'))}：{per}；回溯 "
                   f"{_num(nx.get('replay'))}；其他 {_num(nx.get('other'))}），本專案上限內預計剩約 {_num(nx.get('left_cap'))}，"
                   f"免費版內預計剩約 {_num(nx.get('left_free'))}（照過去 24 小時的用量推估）")
    else:
        out.append("- Open-Meteo：還沒有額度快照（第一次由每小時預報或回溯寫入）")
    if gh:
        reset = timeutil.to_local(gh["reset"]).strftime("%H:%M")
        out.append(f"- GitHub API：這一小時剩 {gh['remaining']:,} / {gh['limit']:,}（{reset} 重置）")
    if rep.get("billing") == "public":
        out.append("- GitHub Actions：公開 repo 的標準 runner 不限分鐘")
    if rep.get("details"):
        out += ["", "### 細節", "", rep["details"]]
    out.append("")
    return "\n".join(out)


def save_history(rep: dict) -> bool:
    name = REPORT_ASSET.format(rep["workflow"])
    old = _download_json(name) or {}
    slim = {k: v for k, v in rep.items() if k != "details"}
    slim["details"] = (rep.get("details") or "")[:4000]
    runs = [slim] + [r for r in (old.get("runs") or []) if r.get("run_id") != rep.get("run_id")]
    return _upload_json(name, {"workflow": rep["workflow"], "runs": runs[:KEEP_RUNS]})


def finish(workflow: str, steps: dict[str, str] | None = None, *, title: str | None = None, take_snapshot: bool = False,
           extra_parts: list[Part] | None = None, folder: Path | None = None, upload: bool = True,
           settings=None) -> dict:
    folder = folder or report_dir()
    for p in extra_parts or []:
        p.save(folder)
    parts = load_parts(folder) if folder else []
    start_info = job_start(folder)
    s = settings or settings_mod.load()
    now = timeutil.now_ts()
    om = None
    if s.db_path.exists():
        om = snapshot(s, now, upload=upload and take_snapshot)
    used_run, newest = None, None
    for p in parts:   # each Python run measured what it spent; the newest part has the latest totals
        q = p.get("quota") or {}
        if q.get("used_run") is not None:
            used_run = {k: round((used_run or {}).get(k, 0.0) + v, 1) for k, v in q["used_run"].items()}
        if q.get("used_24h") is not None:
            newest = q
    if om is None and newest is not None:
        om = dict(newest)
    if om is None and upload:
        om = _download_json(QUOTA_ASSET)
        if om:
            om["snapshot"] = True
    if om is not None:
        om = dict(om)
        om.pop("used_run", None)
        om.pop("used_run_total", None)
        if used_run is not None:
            om["used_run"] = used_run
            om["used_run_total"] = round(sum(used_run.values()), 1)
    started = (run_started() if upload else None) or start_info.get("t")   # the whole run, by GitHub's own record
    rep = compose(workflow, parts, steps, title=title, started=started, finished=time.time(), openmeteo=om,
                  github=github_rate() if upload else None, github_used=github_calls(folder))
    md = markdown(rep)
    print(md)
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as f:
            f.write(md + "\n")
    if folder:
        (folder / "report.json").write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
    if upload:
        save_history(rep)
    return rep


def collect(out: Path) -> dict:
    """The newest reports of every workflow, for the 判讀與資料 page (data/reports.json)."""
    body = {"generated": _iso(timeutil.now_ts()), "workflows": {}}
    for wf in WORKFLOW_ZH:
        hist = _download_json(REPORT_ASSET.format(wf)) or {}
        if hist.get("runs"):
            body["workflows"][wf] = hist["runs"][:5]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    return body


# ---------------------------------------------------------------- parts of the Python runs

def kind_zh(kind: str) -> str:
    kind = str(kind)
    head, _, model = kind.partition(":")
    if head in ("site_p", "site_f"):
        return f"{MODEL_ZH.get(model, model)} {'剖面' if head == 'site_p' else '地面'}"
    return {"site": "模式預報", "path": "光路雲量", "aq": "空氣品質", "preflight": "事前檢查", "meteoblue": "meteoblue",
            "cwa_town": "氣象署鄉鎮預報", "cwa_wrf": "氣象署 WRF 3 km"}.get(head, "回溯" if head.startswith("hc_") else kind)


def replay_detail(out: dict | None) -> tuple[str, str]:
    """('ok' | 'failed' | 'skipped', text) for a backfill.step result."""
    if not out:
        return "skipped", "這一輪沒有執行"
    if out.get("error"):
        return "failed", out["error"]
    done = [d for d in out.get("days") or [] if d.get("predictions")]
    bad = [d for d in out.get("days") or [] if d.get("error")]
    bits = []
    if done:
        bits.append("補了 " + "、".join(f"{d['date']}（{d.get('spots', '?')} 個地點）" for d in done))
    if bad:
        bits.append("失敗 " + "、".join(f"{d['date']}（{str(d['error'])[:80]}）" for d in bad))
    if out.get("stopped"):
        bits.append(f"暫停：{out['stopped']}")
    pending = out.get("pending")
    bits.append(f"還缺 {pending} 天" if pending else "範圍內沒有缺的日子")
    status = "failed" if bad and not done else ("ok" if done or not pending else "skipped")
    return status, "；".join(bits)


def _fetches(conn, since: int, errors: dict) -> list[tuple[str, str, str]]:
    ok: dict[str, float] = {}
    out = []
    for r in conn.execute("SELECT kind, status, weight, error FROM nwp_run WHERE fetched_at>=? ORDER BY fetch_id",
                          (since,)):
        if str(r["kind"]).startswith(REPLAY_KINDS):
            continue
        if r["status"] == "ok":
            ok[kind_zh(r["kind"])] = ok.get(kind_zh(r["kind"]), 0.0) + float(r["weight"] or 0.0)
        else:
            out.append(("failed", f"下載 {kind_zh(r['kind'])}", f"{str(r['error'] or '')[:160]}；改用上一輪的資料"))
    for kind, err in (errors or {}).items():
        out.append(("failed", f"下載 {kind_zh(kind)}", f"{err}；改用上一輪的資料"))
    if ok:
        out.insert(0, ("ok", "下載資料", "、".join(f"{k}（{_num(w)}）" for k, w in ok.items()) + "；其餘未到更新時間，沿用上一輪"))
    else:
        out.insert(0, ("ok", "下載資料", "這一輪都未到更新時間，沿用上一輪的資料"))
    return out


def runner_part(kind: str, ctx, started: int, error: str | None = None, since: int | None = None) -> Part:
    """The report piece of one runner.run (hourly, nightly, backfill): its steps, what it spent, what is left."""
    s, conn, f = ctx.settings, ctx.conn, getattr(ctx, "facts", {}) or {}
    since = since or started
    p = Part(kind)
    hc = s.models.get("hindcast") or {}
    fmt = {"spots": f.get("spots", len(s.active_sites)), "horizon": s.models.get("horizon_hours", "?"),
           "replay_days": hc.get("days_per_run", 2)}
    for g in GOALS.get(kind, []):
        p.goal(g.format(**fmt))
    details = {
        "windows": f"{f.get('spots', '?')} 個攝影點、{f.get('windows', '?')} 個事件窗" if "windows" in f else "",
        "score": f"{f['predictions']} 筆預報" if "predictions" in f else "",
        "capture_plan": f"{f['capture_entries']} 個鏡頭時段" if "capture_entries" in f else "",
        "obs_labels": f"這一輪新增標註 {ctx.new_labels} 筆" if getattr(ctx, "new_labels", None) is not None else "",
    }
    for name, st in (ctx.steps or {}).items():
        if kind == "backfill" and st.get("ok"):   # backfill_job's own part says what each step achieved
            continue
        head, _, fam = name.partition("_") if name.startswith(("rollback_", "retrain_", "calibration_")) else (name, "", "")
        label = {"rollback": "檢查是否退回機率校準", "retrain": "訓練機率校準", "calibration": "機率校準"}.get(head, STEP_ZH.get(name, name))
        label = f"{label}（{ {'FIRE': '火燒雲', 'SEA': '雲海', 'GLAZE': '琉璃光'}.get(fam, fam) }）" if fam else label
        if name == "replay" and st.get("ok"):
            status, text = replay_detail(f.get("replay"))
            p._add(status, label, text)
        elif name == "ingest" and st.get("ok"):
            for status, target, text in _fetches(conn, started, getattr(ctx, "fetch_errors", {})):
                p._add(status, target, text)
        elif st.get("ok"):
            p.ok(label, details.get(name, ""))
        else:
            p.failed(label, st.get("error") or "")
    if kind == "nightly":
        rs = db.loads(db.get_meta(conn, "replay_status")) or {}
        if rs and int(rs.get("at") or 0) >= since:
            status, text = replay_detail(rs)
            p._add(status, "回溯（每晚）", text)
    if error:
        p.failed("整輪執行", error.strip().splitlines()[-1][:300])
    for n in [n for n in (ctx.notes or []) if "改用上一輪" not in n][:10]:   # fetch fallbacks are results already
        p.event(n)
    calls = calls_since(conn, since)
    p.use("cwa", calls["cwa"])
    p.use("meteoblue", calls["meteoblue"])
    p.quota = openmeteo_status(conn, s, timeutil.now_ts(), since=since)
    return p


# ---------------------------------------------------------------- helpers for workflow steps

def parse_steps(text: str | None) -> dict[str, str]:
    out = {}
    for item in (text or "").split(","):
        name, _, outcome = item.partition("=")
        if name.strip():
            out[name.strip()] = outcome.strip()
    return out


def hourly_parts(env=os.environ) -> list[Part]:
    """The hourly workflow's own jobs: the guard's decision and the Pages deployment."""
    parts = []
    g = Part("guard")
    g.order = 0
    g.goal("判斷這個小時要不要跑預報（同一個小時已有成功或執行中的預報就略過）")
    reason = env.get("GUARD_REASON") or ""
    if env.get("GUARD_SKIP") == "true":
        g.skipped("這個小時的預報", reason or "已有成功或執行中的預報")
        g.skipped_run = True
    elif env.get("GUARD_RESULT") not in (None, "", "success"):
        g.failed("判斷是否要跑", OUTCOME_ZH.get(env.get("GUARD_RESULT"), env.get("GUARD_RESULT")))
    else:
        g.ok("判斷是否要跑", reason or "要跑")
    parts.append(g)
    d = Part("deploy")
    d.order = 100
    deploy = env.get("DEPLOY_RESULT") or ""
    if env.get("GUARD_SKIP") != "true":
        d.goal("把新的預報發布到網頁（GitHub Pages）")
        if deploy == "success":
            d.ok("更新網頁", env.get("PAGE_URL") or "")
        elif deploy in ("failure", "cancelled"):
            d.failed("更新網頁", OUTCOME_ZH.get(deploy, deploy))
        else:
            d.skipped("更新網頁", "預報沒有完成，網頁維持上一版")
    parts.append(d)
    return parts


def junit_part(path: Path, sha: str | None = None) -> Part:
    import xml.etree.ElementTree as ET

    p = Part("test")
    p.goal(f"在程式版本 {sha[:7] if sha else '（本機）'} 跑全部離線測試")
    try:
        root = ET.parse(path).getroot()
    except (OSError, ET.ParseError) as exc:
        p.failed("讀取測試結果", f"{type(exc).__name__}: {exc}")
        return p
    cases = root.iter("testcase")
    n_ok = n_skip = 0
    for c in cases:
        name = f"{(c.get('classname') or '').split('.')[-1]}::{c.get('name')}"
        bad = c.find("failure") if c.find("failure") is not None else c.find("error")
        if bad is not None:
            p.failed(name, (bad.get("message") or bad.text or "").strip().splitlines()[0][:300] if (bad.get("message") or bad.text) else "")
        elif c.find("skipped") is not None:
            n_skip += 1
        else:
            n_ok += 1
    p.ok("測試通過", f"{n_ok} 項")
    if n_skip:
        p.skipped("略過的測試", f"{n_skip} 項")
    return p


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m skyglow.runreport")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("start")
    f = sub.add_parser("finish")
    f.add_argument("--workflow", required=True)
    f.add_argument("--title")
    f.add_argument("--steps", help="name=outcome,... (also read from $STEPS)")
    f.add_argument("--snapshot", action="store_true", help="share the Open-Meteo figures as quota.json")
    f.add_argument("--junit", help="pytest --junitxml file")
    st = sub.add_parser("steps", help="record the outcomes of this job's steps as a part")
    st.add_argument("--name", required=True)
    st.add_argument("--steps", help="name=outcome,... (also read from $STEPS)")
    st.add_argument("--snapshot", action="store_true")
    c = sub.add_parser("collect")
    c.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "start":
            print(json.dumps({"start": start()}))
        elif args.cmd == "steps":
            p = Part(args.name)
            p.steps = parse_steps(args.steps or os.environ.get("STEPS"))
            s = settings_mod.load()
            if args.snapshot:
                p.quota = snapshot(s)
            p.github_used = github_calls(report_dir())
            p.save()
        elif args.cmd == "finish":
            extra = hourly_parts() if args.workflow == "hourly" and "GUARD_SKIP" in os.environ else []
            if args.junit:
                extra.append(junit_part(Path(args.junit), os.environ.get("GITHUB_SHA")))
            finish(args.workflow, parse_steps(args.steps or os.environ.get("STEPS")), title=args.title,
                   take_snapshot=args.snapshot, extra_parts=extra)
        else:
            collect(Path(args.out))
    except Exception as exc:   # a report must never be the reason a workflow fails
        print(f"runreport {args.cmd}: {type(exc).__name__}: {redact.text(str(exc))[:300]}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
