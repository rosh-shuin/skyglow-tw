from __future__ import annotations

from pathlib import Path

import pytest
from recorded import RecordedTransport, write_site_attrs

ROOT = Path(__file__).resolve().parents[1]
# inside the period the recorded Open-Meteo answers cover (2026-11-28 08:00 to 2026-11-30 07:00 Taipei time)
NOW = "2026-11-28T09:17:00+08:00"


class _Offline:
    def get(self, *a, **k):
        raise RuntimeError("no network in tests")

    head = get


@pytest.fixture(autouse=True)
def _report_dir(tmp_path, monkeypatch):
    """Run-report pieces go to the test's own folder, never into the CI job's report or its summary page."""
    monkeypatch.setenv("SKYGLOW_REPORT_DIR", str(tmp_path / "report"))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("SKYGLOW_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("SKYGLOW_ROOT", str(ROOT))
    monkeypatch.setattr("skyglow.ingest.transport.make_transport", RecordedTransport)
    monkeypatch.setenv("SKYGLOW_NOW", NOW)
    monkeypatch.setenv("SKYGLOW_CAMERAS_APPROVED", str(tmp_path / "cameras_approved.json"))
    # the recorded attributes cover only some spots: do not try to recompute the others during a test
    monkeypatch.setattr("skyglow.terrain.RETRY_INCOMPLETE_S", 10 ** 9)
    # the per-minute pacing of Open-Meteo calls waits on a clock of its own here instead of real seconds
    from skyglow.ingest import openmeteo as om

    clock = {"t": 0.0}

    def sleep(s):
        clock["t"] += s
    defaults = om.Budget.__init__.__defaults__
    monkeypatch.setattr(om.Budget.__init__, "__defaults__", (sleep, lambda: clock["t"]) + defaults[2:])
    # the satellite reader (skyglow.nowcast) talks to AWS with its own session: no network in tests
    monkeypatch.setattr("skyglow.nowcast.run.session", lambda: _Offline())
    for var in ("GITHUB_REPOSITORY", "GITHUB_TOKEN", "GH_TOKEN", "SKYGLOW_VIEW_KEY", "CWA_API_KEY", "METEOBLUE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    return tmp_path


@pytest.fixture
def bare_settings(env):
    """Settings with no site attributes yet: no spot is forecast."""
    from skyglow import settings as settings_mod

    return settings_mod.load()


@pytest.fixture
def settings(bare_settings):
    """The north-tip spots carry the attributes computed on the runner (tests/recorded.py); the others have none."""
    from skyglow import settings as settings_mod

    write_site_attrs(bare_settings)
    return settings_mod.load()


@pytest.fixture
def conn(settings):
    from skyglow import db

    c = db.connect(settings.db_path)
    yield c
    c.close()
