"""Keep API keys out of everything that is stored or published.

In the cloud setup the website and the state archive (a release asset of a public repository) can be read by
anyone, and the error text of requests/urllib3 quotes the request URL, query string included
("Max retries exceeded with url: /api/...?Authorization=..."). GitHub masks secrets in job logs only.
"""
from __future__ import annotations

import os
import re
from urllib.parse import quote

SECRET_ENVS = ("CWA_API_KEY", "METEOBLUE_API_KEY", "SKYGLOW_VIEW_KEY", "GITHUB_TOKEN", "GH_TOKEN")
MASK = "***"
_PARAM = re.compile(r"(?i)\b(apikey|api_key|authorization|access_token|token|sig|signature)=([^&\s'\"<>)]+)")


def secrets() -> list[str]:
    """Current secret values (and their URL-encoded form), longest first."""
    out: set[str] = set()
    for name in SECRET_ENVS:
        value = os.environ.get(name) or ""
        if len(value) >= 6:
            out.update({value, quote(value, safe="")})
    return sorted(out, key=len, reverse=True)


def text(value):
    """For error messages and notes: mask known secrets and anything that looks like a key in a query string."""
    if value is None:
        return None
    s = _PARAM.sub(lambda m: f"{m.group(1)}={MASK}", str(value))
    for secret in secrets():
        s = s.replace(secret, MASK)
    return s


def data(raw: bytes) -> bytes:
    for secret in secrets():
        raw = raw.replace(secret.encode(), MASK.encode())
    return raw


def found(raw: bytes) -> bool:
    return any(secret.encode() in raw for secret in secrets())


def scrub_sqlite(conn) -> int:
    """Mask secrets in every text value of a database copy; returns the number of changed cells."""
    values = secrets()
    if not values:
        return 0
    changed = 0
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    for table in tables:
        for col in conn.execute(f'PRAGMA table_info("{table}")').fetchall():
            name = col[1]
            for secret in values:
                cur = conn.execute(
                    f'UPDATE "{table}" SET "{name}" = REPLACE("{name}", ?, ?) '
                    f'WHERE typeof("{name}") = \'text\' AND instr("{name}", ?) > 0', (secret, MASK, secret))
                changed += cur.rowcount
    conn.commit()
    return changed
