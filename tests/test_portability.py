"""Every file must survive being unpacked, committed and checked out on Windows.

`aux.py` once went missing from the GitHub copy: AUX is a reserved device name on Windows, with or without an
extension, so the file was dropped on the way from the zip to the repository and every run failed on import."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESERVED = {"CON", "PRN", "AUX", "NUL", "CLOCK$"} | {f"{p}{i}" for p in ("COM", "LPT") for i in range(10)}
SKIP = {".git", "__pycache__", ".pytest_cache", "var", ".venv", "venv"}


def _paths():
    for p in ROOT.rglob("*"):
        rel = p.relative_to(ROOT)
        if not any(part in SKIP or part.endswith(".egg-info") for part in rel.parts):
            yield rel


def test_no_windows_reserved_or_invalid_names():
    bad = []
    for rel in _paths():
        name = rel.name
        if (name.split(".")[0].upper() in RESERVED or re.search(r'[<>:"\\|?*\x00-\x1f]', name)
                or name.endswith((".", " "))):
            bad.append(rel.as_posix())
    assert not bad, f"rename these, Windows cannot hold them: {bad}"


def test_no_names_that_differ_only_in_case():
    seen: dict[str, str] = {}
    clashes = []
    for rel in _paths():
        key = rel.as_posix().lower()
        if key in seen:
            clashes.append((seen[key], rel.as_posix()))
        seen[key] = rel.as_posix()
    assert not clashes


def test_paths_stay_short():
    longest = max(len(rel.as_posix()) for rel in _paths())
    assert longest < 120  # unpacked under a long Windows folder, 260 characters in total is the classic limit
