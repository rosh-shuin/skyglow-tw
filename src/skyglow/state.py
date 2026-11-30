"""Keep the data folder between GitHub-hosted runs, in GitHub release assets.

A GitHub-hosted runner starts empty every time. Each job that changes the database runs
`python -m skyglow.state pull` first and `python -m skyglow.state push` last; the workflows share one concurrency
group, so only one job holds the state at a time. Capture jobs never touch the database: they upload bundles to a
second release (the inbox), and the next `pull` ingests and deletes them.

Release assets of a public repository are public. They hold forecasts, labels and image *features*; thumbnails are
stored only encrypted (see crypto.py), and only when a viewing key is configured.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sqlite3
import sys
import tarfile
import tempfile
import time
from pathlib import Path

import requests

from . import db, redact, settings as settings_mod, timeutil
from .ingest import inbox
from .ingest import openmeteo as om

API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"
STATE_TAG = "skyglow-state"
INBOX_TAG = "skyglow-inbox"
EXTRA_FILES = ("cctv_list.xml", "capture_plan.json", "site_attrs.json", "backfill_report.json")


class GitHub:
    def __init__(self, repo: str, token: str, session=None, api: str = API, uploads: str = UPLOADS):
        self.repo, self.api, self.uploads = repo, api, uploads
        self.s = session or requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                               "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "skyglow-tw"})
        if hasattr(self.s, "hooks"):          # counted for the run report (skyglow.runreport)
            from . import runreport

            self.s.hooks.setdefault("response", []).append(lambda r, *a, **k: runreport.count_github_call(r.url))

    @staticmethod
    def _ok(r, codes=(200, 201, 204)):
        if r.status_code not in codes:
            raise RuntimeError(f"GitHub API {r.request.method} {r.url}: HTTP {r.status_code} {r.text[:200]}")
        return r

    def release(self, tag: str, create: bool = True) -> dict | None:
        url = f"{self.api}/repos/{self.repo}/releases/tags/{tag}"
        r = self.s.get(url, timeout=30)
        if r.status_code == 404:
            if not create:
                return None
            r = self.s.post(f"{self.api}/repos/{self.repo}/releases", timeout=30, json={
                "tag_name": tag, "name": tag, "prerelease": True,
                "body": "skyglow-tw data store, written by GitHub Actions. Do not edit or delete."})
            if r.status_code == 422:  # created by a parallel job in the meantime
                r = self.s.get(url, timeout=30)
        return self._ok(r).json()

    def assets(self, rel: dict) -> list[dict]:
        out, page = [], 1
        while True:
            r = self._ok(self.s.get(f"{self.api}/repos/{self.repo}/releases/{rel['id']}/assets",
                                    params={"per_page": 100, "page": page}, timeout=30))
            batch = r.json()
            out += batch
            if len(batch) < 100:
                return out
            page += 1

    def download(self, asset: dict, dest: Path) -> Path:
        r = self._ok(self.s.get(f"{self.api}/repos/{self.repo}/releases/assets/{asset['id']}", stream=True,
                                headers={"Accept": "application/octet-stream"}, timeout=300))
        with dest.open("wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
        return dest

    def delete(self, asset: dict) -> None:
        self._ok(self.s.delete(f"{self.api}/repos/{self.repo}/releases/assets/{asset['id']}", timeout=30), (204, 404))

    def upload(self, rel: dict, name: str, path: Path, replace: bool = True) -> dict:
        if replace:
            for a in self.assets(rel):
                if a["name"] == name:
                    self.delete(a)
        with path.open("rb") as f:
            r = self.s.post(f"{self.uploads}/repos/{self.repo}/releases/{rel['id']}/assets", params={"name": name},
                            data=f, headers={"Content-Type": "application/octet-stream"}, timeout=600)
        return self._ok(r).json()


def client() -> GitHub | None:
    repo, token = os.environ.get("GITHUB_REPOSITORY"), os.environ.get("GITHUB_TOKEN")
    return GitHub(repo, token) if repo and token else None


def payload_paths(conn, now: int, keep_days: float) -> set[str]:
    """Model payloads worth carrying over: the last `keep_days`, plus the newest of every kind and location set."""
    keep = {r["path"] for r in conn.execute(
        "SELECT path FROM nwp_run WHERE status='ok' AND path IS NOT NULL AND fetched_at>=?",
        (now - int(keep_days * 86400),))}
    keep |= {r["path"] for r in conn.execute(
        """SELECT n.path FROM nwp_run n JOIN (SELECT kind, points_hash, MAX(fetched_at) AS t FROM nwp_run
        WHERE status='ok' AND path IS NOT NULL GROUP BY kind, points_hash) m
        ON n.kind=m.kind AND COALESCE(n.points_hash,'')=COALESCE(m.points_hash,'') AND n.fetched_at=m.t
        WHERE n.path IS NOT NULL""")}
    return keep


class SecretLeak(RuntimeError):
    pass


def clean_copy(path: Path, tmp: Path) -> Path:
    """The file itself if it holds no secret value, otherwise a masked copy (gzip files are checked inside)."""
    if not redact.secrets():
        return path
    raw = path.read_bytes()
    gz = raw[:2] == b"\x1f\x8b"
    inner = gzip.decompress(raw) if gz else raw
    if not redact.found(inner):
        return path
    out = Path(tempfile.mkstemp(dir=tmp, suffix=path.suffix)[1])
    cleaned = redact.data(inner)
    out.write_bytes(gzip.compress(cleaned) if gz else cleaned)
    print(f"state: masked a secret in {path.name}", file=sys.stderr)
    return out


def pack(settings, out: Path, now: int) -> dict:
    """The archive is a release asset, readable by anyone when the repository is public: secrets are masked
    in the database copy and in every file, and the upload is refused if one is still found."""
    home = settings.home
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        snap = tmp / "skyglow.sqlite"
        src = sqlite3.connect(str(settings.db_path))
        dst = sqlite3.connect(str(snap))
        try:
            src.backup(dst)
            masked = redact.scrub_sqlite(dst)
            if masked:
                dst.execute("VACUUM")
            keep_days = float((settings.models.get("state") or {}).get("keep_payload_days", 2))
            dst.row_factory = sqlite3.Row
            paths = payload_paths(dst, now, keep_days)
        finally:
            dst.close()
            src.close()
        if redact.found(snap.read_bytes()):
            raise SecretLeak("a secret value is still in the database copy; nothing was uploaded")
        n_files = 0
        with tarfile.open(out, "w:gz") as tar:
            tar.add(snap, arcname="skyglow.sqlite")
            for p in sorted(paths):
                f = om.payload_path(p, home)
                if not Path(p).is_absolute() and f.exists():
                    tar.add(clean_copy(f, tmp), arcname=Path(p).as_posix())
                    n_files += 1
            for name in EXTRA_FILES:
                if (home / name).exists():
                    tar.add(clean_copy(home / name, tmp), arcname=name)
    return {"bytes": out.stat().st_size, "payload_files": n_files, "masked_cells": masked}


def unpack(settings, archive: Path) -> int:
    home = settings.home.resolve()
    n = 0
    with tarfile.open(archive, "r:gz") as tar:
        for m in tar.getmembers():
            target = (home / m.name).resolve()
            if not m.isfile() or home not in target.parents:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tar.extractfile(m)
            if src is not None:
                target.write_bytes(src.read())
                n += 1
    for suffix in ("-wal", "-shm"):
        Path(str(settings.db_path) + suffix).unlink(missing_ok=True)
    return n


def newest(assets: list[dict], prefix: str) -> dict | None:
    cand = [a for a in assets if a["name"].startswith(prefix) and a["name"].endswith(".tar.gz")]
    return max(cand, key=lambda a: (a.get("updated_at") or a.get("created_at") or "", a["name"])) if cand else None


def pull(settings, gh: GitHub, now: int) -> dict:
    rel = gh.release(STATE_TAG)
    out: dict = {"state": None, "inbox": []}
    asset = newest(gh.assets(rel), "state-")
    if asset is not None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = gh.download(asset, Path(tmp) / asset["name"])
            out["state"] = {"asset": asset["name"], "files": unpack(settings, archive)}
    out["inbox"] = pull_inbox(settings, gh, now)
    return out


def pull_inbox(settings, gh: GitHub, now: int) -> list[dict]:
    rel = gh.release(INBOX_TAG)
    done = []
    conn = db.connect(settings.db_path)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            for a in sorted(gh.assets(rel), key=lambda a: a["name"]):
                if not a["name"].endswith(".jsonl.gz"):
                    continue
                path = gh.download(a, Path(tmp) / a["name"])
                stats = inbox.ingest_bundle(conn, path, now)
                gh.delete(a)
                done.append({"asset": a["name"], **stats})
    finally:
        conn.close()
    return done


def push(settings, gh: GitHub, now: int, backup: bool | None = None) -> dict:
    """Upload the state; keep the two newest. A daily backup is made the first time a day (or when asked)."""
    rel = gh.release(STATE_TAG)
    stamp = timeutil.to_utc(now).strftime("%Y%m%dT%H%M%S")
    day_name = f"backup-{timeutil.to_local(now).strftime('%Y%m%d')}.tar.gz"
    if backup is None:
        backup = not any(a["name"] == day_name for a in gh.assets(rel))
    with tempfile.TemporaryDirectory() as tmp:
        archive = Path(tmp) / f"state-{stamp}.tar.gz"
        info = pack(settings, archive, now)
        gh.upload(rel, archive.name, archive)
        if backup:
            gh.upload(rel, day_name, archive)
    assets = gh.assets(rel)
    states = sorted((a for a in assets if a["name"].startswith("state-")), key=lambda a: a["name"])
    for a in states[:-2]:
        gh.delete(a)
    keep = int(settings.scoring["learning"].get("backups_keep", 7))
    backups = sorted((a for a in assets if a["name"].startswith("backup-")), key=lambda a: a["name"])
    for a in backups[:-keep]:
        gh.delete(a)
    return {"asset": f"state-{stamp}.tar.gz", "backup": day_name if backup else None, **info}


def put(gh: GitHub, tag: str, path: Path, name: str, replace: bool = True) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        return gh.upload(gh.release(tag), name, clean_copy(Path(path), Path(tmp)), replace)


def get(gh: GitHub, tag: str, name: str, dest: Path) -> bool:
    rel = gh.release(tag, create=False)
    if rel is None:
        return False
    for a in gh.assets(rel):
        if a["name"] == name:
            gh.download(a, dest)
            return True
    return False


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m skyglow.state")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("pull")
    p = sub.add_parser("push")
    p.add_argument("--backup", action="store_true", default=None, help="also write today's backup (default: once a day)")
    p = sub.add_parser("put")
    p.add_argument("path")
    p.add_argument("--name")
    p.add_argument("--inbox", action="store_true", help="upload to the inbox release under a unique name")
    p = sub.add_parser("get")
    p.add_argument("name")
    p.add_argument("dest")
    args = ap.parse_args(argv)
    gh = client()
    if gh is None:
        print("GITHUB_REPOSITORY / GITHUB_TOKEN not set: state commands only run inside GitHub Actions")
        return 0
    s = settings_mod.load()
    now = timeutil.now_ts()
    if args.cmd == "pull":
        out = pull(s, gh, now)
    elif args.cmd == "push":
        out = push(s, gh, now, args.backup)
    elif args.cmd == "put":
        path = Path(args.path)
        if not path.exists():
            print(f"{path} does not exist; nothing uploaded")
            return 0
        if args.inbox:
            name = f"cap-{timeutil.to_utc(now):%Y%m%dT%H%M%S}-{os.environ.get('GITHUB_RUN_ID', '0')}-{int(time.time() * 1000) % 100000:05d}.jsonl.gz"
            out = put(gh, INBOX_TAG, path, name, replace=False)
        else:
            out = put(gh, STATE_TAG, path, args.name or path.name)
        out = {"uploaded": out.get("name"), "bytes": out.get("size")}
    else:
        out = {"found": get(gh, STATE_TAG, args.name, Path(args.dest))}
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
