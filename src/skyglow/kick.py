"""Start the hourly workflow when an hour has gone by without one.

GitHub's schedule is best effort: on 2026-11-28/29 it fired twice in about 20 hours for this repository. A capture
job runs for an hour or more around sunrise, sunset and through glaze nights, so while one is running it checks at
five past every hour whether the hourly workflow ran; if not, it starts it. The hourly workflow's guard still decides
whether a forecast is needed, so an extra start costs only the guard.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = "https://api.github.com"
WORKFLOW = "hourly.yml"


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class HourlyKick:
    def __init__(self, repo: str, token: str, ref: str = "main", offset_s: int = 300, clock=time.time,
                 opener=urllib.request.urlopen, log=print):
        self.repo, self.token, self.ref, self.offset = repo, token, ref, int(offset_s)
        self.opener, self.log = opener, log
        now = int(clock())
        # the job was started by an hourly run, so the current hour is covered: first check at hh:05 of the next hour
        self.next_at = now - now % 3600 + 3600 + self.offset
        self.started: list[str] = []

    @classmethod
    def from_env(cls, **kw):
        repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
        if not repo or not token:
            return None
        return cls(repo, token, os.environ.get("SKYGLOW_KICK_REF", "main"), **kw)

    def _call(self, method: str, path: str, body: dict | None = None):
        from . import runreport

        runreport.count_github_call(f"{API}{path}")
        req = urllib.request.Request(f"{API}{path}", method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.token}",
                                              "Accept": "application/vnd.github+json",
                                              "X-GitHub-Api-Version": "2022-11-28",
                                              "Content-Type": "application/json",
                                              "User-Agent": "skyglow-tw-capture"})
        with self.opener(req, timeout=20) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else None)

    def hour_covered(self, hour_start: int) -> bool:
        """A run of this hour that is queued, running or succeeded (the guard inside it sorts out the rest)."""
        _, body = self._call("GET", f"/repos/{self.repo}/actions/workflows/{WORKFLOW}/runs"
                                    f"?created=%3E%3D{_iso(hour_start)}&per_page=30")
        runs = (body or {}).get("workflow_runs", [])
        return any(r.get("status") != "completed" or r.get("conclusion") == "success" for r in runs)

    def __call__(self, now: int) -> None:
        if now < self.next_at:
            return
        hour = now - now % 3600
        self.next_at = hour + 3600 + self.offset
        try:
            if self.hour_covered(hour):
                return
            status, _ = self._call("POST", f"/repos/{self.repo}/actions/workflows/{WORKFLOW}/dispatches",
                                   {"ref": self.ref})
            self.started.append(_iso(now))
            self.log(f"kick: no hourly run since {_iso(hour)}; started one (HTTP {status})")
        except (urllib.error.URLError, OSError, ValueError) as exc:  # never stop the capture for this
            self.log(f"kick: check failed ({type(exc).__name__}: {exc})")
