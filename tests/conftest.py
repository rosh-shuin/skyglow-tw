from __future__ import annotations

from pathlib import Path

import pytest
from synthetic import SyntheticTransport

ROOT = Path(__file__).resolve().parents[1]
NOW = "2026-11-18T09:17:00+08:00"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SKYGLOW_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SKYGLOW_ROOT", str(ROOT))
    monkeypatch.setattr("skyglow.ingest.transport.make_transport", SyntheticTransport)
    monkeypatch.setenv("SKYGLOW_NOW", NOW)
    monkeypatch.setenv("SKYGLOW_CAMERAS_APPROVED", str(tmp_path / "cameras_approved.json"))
    for var in ("GITHUB_REPOSITORY", "GITHUB_TOKEN", "GH_TOKEN", "SKYGLOW_VIEW_KEY", "CWA_API_KEY", "METEOBLUE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    return tmp_path


@pytest.fixture
def settings(env):
    from skyglow import settings as settings_mod

    return settings_mod.load()


@pytest.fixture
def conn(settings):
    from skyglow import db

    c = db.connect(settings.db_path)
    yield c
    c.close()
