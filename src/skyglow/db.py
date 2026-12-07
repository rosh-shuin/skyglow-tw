from __future__ import annotations

import json
import sqlite3
from pathlib import Path

SCHEMA_VERSION = 1

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)""",
    """CREATE TABLE IF NOT EXISTS site (
        site_id TEXT PRIMARY KEY, name TEXT NOT NULL, lat REAL, lon REAL, elev_m REAL, site_type TEXT,
        phenomena TEXT, view_az_min REAL, view_az_max REAL, horizon_deg REAL, light_index REAL,
        enabled INTEGER NOT NULL, source TEXT, updated_at INTEGER)""",
    """CREATE TABLE IF NOT EXISTS event_window (
        window_id TEXT PRIMARY KEY, site_id TEXT NOT NULL, phenomenon TEXT NOT NULL, target_key TEXT NOT NULL,
        start_ts INTEGER NOT NULL, end_ts INTEGER NOT NULL, ref_ts INTEGER NOT NULL, sun_az REAL,
        created_at INTEGER NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS ix_window_end ON event_window(end_ts)""",
    """CREATE TABLE IF NOT EXISTS lightpath_point (
        window_id TEXT NOT NULL, dist_km REAL NOT NULL, lat REAL NOT NULL, lon REAL NOT NULL,
        grid_lat REAL NOT NULL, grid_lon REAL NOT NULL, PRIMARY KEY (window_id, dist_km))""",
    """CREATE TABLE IF NOT EXISTS nwp_run (
        fetch_id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, models TEXT NOT NULL,
        init_time INTEGER, fetched_at INTEGER NOT NULL, n_points INTEGER NOT NULL, weight REAL NOT NULL,
        status TEXT NOT NULL, points_hash TEXT, path TEXT, error TEXT)""",
    """CREATE INDEX IF NOT EXISTS ix_nwp_kind ON nwp_run(kind, fetched_at)""",
    """CREATE TABLE IF NOT EXISTS feature_snapshot (
        issue_time INTEGER NOT NULL, window_id TEXT NOT NULL, model TEXT NOT NULL, score REAL,
        components TEXT, features TEXT, data_age_h REAL, PRIMARY KEY (issue_time, window_id, model))""",
    """CREATE TABLE IF NOT EXISTS prediction (
        issue_time INTEGER NOT NULL, window_id TEXT NOT NULL, site_id TEXT NOT NULL, phenomenon TEXT NOT NULL,
        target_key TEXT NOT NULL, lead_h REAL NOT NULL, score REAL NOT NULL, spread REAL NOT NULL,
        n_models INTEGER NOT NULL, p_index REAL NOT NULL, p REAL, p_strong REAL, p_source TEXT NOT NULL,
        peak_ts INTEGER, peak_lo_ts INTEGER, peak_hi_ts INTEGER, light_edge_ts INTEGER,
        confidence TEXT NOT NULL, data_age_h REAL, physics_version TEXT NOT NULL, calib_version TEXT NOT NULL,
        origin TEXT NOT NULL DEFAULT 'live', PRIMARY KEY (issue_time, window_id))""",
    """CREATE INDEX IF NOT EXISTS ix_pred_window ON prediction(window_id)""",
    """CREATE TABLE IF NOT EXISTS label (
        window_id TEXT NOT NULL, source TEXT NOT NULL, site_id TEXT NOT NULL, phenomenon TEXT NOT NULL,
        target_key TEXT NOT NULL, occurred INTEGER NOT NULL, grade INTEGER, peak_ts INTEGER,
        quality REAL NOT NULL, positive_only INTEGER NOT NULL DEFAULT 0, annotator TEXT, note TEXT,
        created_at INTEGER NOT NULL, PRIMARY KEY (window_id, source))""",
    """CREATE TABLE IF NOT EXISTS frame (
        frame_id INTEGER PRIMARY KEY AUTOINCREMENT, camera_id TEXT NOT NULL, window_id TEXT, ts INTEGER NOT NULL,
        path TEXT NOT NULL, colorfulness REAL, warm_ratio REAL, mean_v REAL, ok INTEGER NOT NULL, error TEXT,
        features TEXT, phenomenon TEXT)""",
    """CREATE INDEX IF NOT EXISTS ix_frame_window ON frame(window_id, ts)""",
    """CREATE TABLE IF NOT EXISTS thumb (
        window_id TEXT NOT NULL, camera_id TEXT NOT NULL, slot TEXT NOT NULL, ts INTEGER NOT NULL, mean_v REAL,
        data BLOB NOT NULL, created_at INTEGER NOT NULL, PRIMARY KEY (window_id, camera_id, slot))""",
    """CREATE TABLE IF NOT EXISTS station (
        station_id TEXT PRIMARY KEY, name TEXT, lat REAL, lon REAL, elev_m REAL, county TEXT, town TEXT,
        source TEXT, updated_at INTEGER NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS obs (
        station_id TEXT NOT NULL, ts INTEGER NOT NULL, source TEXT NOT NULL, data TEXT NOT NULL,
        PRIMARY KEY (station_id, ts, source))""",
    """CREATE TABLE IF NOT EXISTS aux_feature (
        issue_time INTEGER NOT NULL, window_id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (issue_time, window_id))""",
    """CREATE TABLE IF NOT EXISTS model_registry (
        model_version TEXT PRIMARY KEY, family TEXT NOT NULL, kind TEXT NOT NULL, params TEXT NOT NULL,
        metrics TEXT, train_from INTEGER, train_to INTEGER, n_train INTEGER, n_pos INTEGER,
        status TEXT NOT NULL, parent TEXT, created_at INTEGER NOT NULL, promoted_at INTEGER, retired_at INTEGER)""",
    """CREATE TABLE IF NOT EXISTS metric_rollup (
        date TEXT NOT NULL, phenomenon TEXT NOT NULL, model_version TEXT NOT NULL, lead_bucket TEXT NOT NULL,
        n INTEGER NOT NULL, n_windows INTEGER NOT NULL, n_pos INTEGER NOT NULL, brier REAL, brier_clim REAL,
        bss REAL, logloss REAL, auc REAL, pr_auc REAL, ece REAL, peak_err_med_min REAL, hit_precision REAL,
        hit_recall REAL, reliability TEXT, extra TEXT, computed_at INTEGER NOT NULL,
        PRIMARY KEY (date, phenomenon, model_version, lead_bucket))""",
    """CREATE TABLE IF NOT EXISTS run_log (
        run_id TEXT PRIMARY KEY, kind TEXT NOT NULL, trigger TEXT, started_at INTEGER NOT NULL,
        finished_at INTEGER, status TEXT NOT NULL, steps TEXT, error TEXT, git_sha TEXT)""",
    # short-range cloud-sea model (skyglow.nowcast): satellite state per spot and hour, model forecasts as published,
    # and the probabilities issued each run
    """CREATE TABLE IF NOT EXISTS nowcast_sat (
        site_id TEXT NOT NULL, ts INTEGER NOT NULL, scan_ts INTEGER, n INTEGER, f_cloud REAL, f_below REAL,
        f_level REAL, f_high REAL, f_unk REAL, gap_m REAL, r_below REAL, r_level REAL, r_high REAL, r_unk REAL,
        state INTEGER, PRIMARY KEY (site_id, ts))""",
    """CREATE TABLE IF NOT EXISTS nowcast_sat_hour (
        ts INTEGER PRIMARY KEY, status TEXT NOT NULL, n_sites INTEGER, bytes INTEGER, seconds REAL, at INTEGER)""",
    """CREATE TABLE IF NOT EXISTS nowcast_nwp (
        model TEXT NOT NULL, init_ts INTEGER NOT NULL, site_id TEXT NOT NULL, t0 INTEGER NOT NULL, data TEXT NOT NULL,
        origin TEXT NOT NULL, PRIMARY KEY (model, init_ts, site_id))""",
    """CREATE TABLE IF NOT EXISTS nowcast_pred (
        issue_time INTEGER NOT NULL, site_id TEXT NOT NULL, target_ts INTEGER NOT NULL, lead_h INTEGER NOT NULL,
        p REAL NOT NULL, model_version TEXT NOT NULL, basis TEXT NOT NULL DEFAULT 'model', p_clim REAL,
        PRIMARY KEY (issue_time, site_id, target_ts))""",
    """CREATE INDEX IF NOT EXISTS ix_nowcast_pred_target ON nowcast_pred(target_ts)""",
)


MIGRATIONS = (
    ("prediction", "origin", "TEXT NOT NULL DEFAULT 'live'"),
    ("metric_rollup", "extra", "TEXT"),
    ("frame", "features", "TEXT"),
    ("frame", "phenomenon", "TEXT"),
    ("nowcast_pred", "basis", "TEXT NOT NULL DEFAULT 'model'"),   # 'model', or 'clim' where the model has not beaten it
    ("nowcast_pred", "p_clim", "REAL"),          # climatology's probability; each page shows p or p_clim by its own check
)


def columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def connect(path: Path | str) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path), timeout=60)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    for stmt in SCHEMA:
        conn.execute(stmt)
    for table, col, decl in MIGRATIONS:
        if col not in columns(conn, table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema_version', ?)", (str(SCHEMA_VERSION),))
    conn.commit()
    return conn


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def loads(text):
    return None if text is None else json.loads(text)


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return default if row is None else row[0]


def set_meta(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, str(value)))


def sync_sites(conn: sqlite3.Connection, sites, now: int) -> None:
    """The site table mirrors config/spots.csv plus the data-derived attributes. Rows of spots no longer listed stay
    (enabled = 0) because their windows, forecasts and labels remain part of the verification record."""
    current = {s.id for s in sites}
    for s in sites:
        conn.execute(
            """INSERT OR REPLACE INTO site(site_id, name, lat, lon, elev_m, site_type, phenomena, view_az_min,
            view_az_max, horizon_deg, light_index, enabled, source, updated_at) VALUES (?,?,?,?,?,?,?,NULL,NULL,?,?,?,?,?)""",
            (s.id, s.name, s.lat, s.lon, s.elev_m, s.type, ",".join(s.phenomena),
             None if not s.horizon else max(s.horizon), s.light_index, int(s.active), "config/spots.csv", now),
        )
    for (sid,) in conn.execute("SELECT site_id FROM site WHERE enabled=1").fetchall():
        if sid not in current:
            conn.execute("UPDATE site SET enabled=0, updated_at=? WHERE site_id=?", (now, sid))
