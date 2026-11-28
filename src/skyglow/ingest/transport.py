from __future__ import annotations

import time

import requests

from .. import redact

USER_AGENT = "skyglow-tw/0.1 (non-commercial research)"


class TransportError(RuntimeError):
    pass


class HttpTransport:
    def __init__(self, timeout: float = 60.0, retries: int = 3, backoff: float = 5.0, sleeper=time.sleep):
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.timeout = timeout
        self.retries = retries
        self.backoff = backoff
        self.sleep = sleeper

    def get_json(self, url: str, params: dict):
        last: Exception | None = None
        for attempt in range(self.retries):
            try:
                r = self.session.get(url, params=params, timeout=self.timeout)
            except requests.RequestException as exc:
                last = exc
                self.sleep(self.backoff * (attempt + 1))
                continue
            if r.status_code == 200:
                return r.json()
            reason = r.text[:300]
            try:
                body = r.json()
                reason = body.get("reason", reason)
            except ValueError:
                pass
            if r.status_code == 429 or r.status_code >= 500:
                last = TransportError(redact.text(f"HTTP {r.status_code}: {reason}"))
                wait = r.headers.get("Retry-After")
                self.sleep(min(float(wait) if wait and wait.isdigit() else self.backoff * (attempt + 1), 120.0))
                continue
            raise TransportError(redact.text(f"HTTP {r.status_code}: {reason}"))
        raise TransportError(redact.text(str(last)))

    def get_bytes(self, url: str, params: dict | None = None) -> tuple[bytes, str]:
        try:
            r = self.session.get(url, params=params or {}, timeout=self.timeout)
        except requests.RequestException as exc:
            raise TransportError(redact.text(str(exc))) from exc
        if r.status_code != 200:
            raise TransportError(redact.text(f"HTTP {r.status_code}: {r.text[:200]}"))
        return r.content, r.headers.get("Content-Type", "")


def make_transport() -> HttpTransport:
    return HttpTransport()
