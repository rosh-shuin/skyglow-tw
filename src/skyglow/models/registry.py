from __future__ import annotations

from .. import db

FAMILIES = ("FIRE", "SEA", "GLAZE")
PHYSICS = "PHYSICS"


def champion(conn, family: str):
    return conn.execute(
        "SELECT * FROM model_registry WHERE family=? AND status='champion' ORDER BY promoted_at DESC, created_at DESC LIMIT 1",
        (family,),
    ).fetchone()


def get(conn, version: str):
    return conn.execute("SELECT * FROM model_registry WHERE model_version=?", (version,)).fetchone()


def register(conn, version: str, family: str, kind: str, params: dict, now: int, status: str = "challenger",
             metrics: dict | None = None, parent: str | None = None, train: dict | None = None) -> None:
    train = train or {}
    conn.execute(
        """INSERT OR REPLACE INTO model_registry(model_version, family, kind, params, metrics, train_from, train_to,
        n_train, n_pos, status, parent, created_at, promoted_at, retired_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)""",
        (version, family, kind, db.dumps(params), None if metrics is None else db.dumps(metrics), train.get("from"),
         train.get("to"), train.get("n"), train.get("pos"), status, parent, now, now if status == "champion" else None),
    )


def promote(conn, family: str, version: str, now: int) -> None:
    conn.execute(
        "UPDATE model_registry SET status='retired', retired_at=? WHERE family=? AND status='champion' AND model_version<>?",
        (now, family, version),
    )
    conn.execute("UPDATE model_registry SET status='champion', promoted_at=?, retired_at=NULL WHERE model_version=?",
                 (now, version))


def retire_challengers(conn, family: str, now: int) -> None:
    conn.execute("UPDATE model_registry SET status='retired', retired_at=? WHERE family=? AND status='challenger'",
                 (now, family))


def ensure_defaults(conn, settings, now: int) -> None:
    if champion(conn, PHYSICS) is None:
        params = {"peak_offset_deg": float(settings.scoring["fire"]["peak_offset_deg"]),
                  "model_weights": {m["id"]: float(m.get("weight", 1.0)) for m in settings.models["models"]}}
        register(conn, "physics-0", PHYSICS, "physics", params, now, status="champion")
    for fam in FAMILIES:
        if champion(conn, fam) is None:
            register(conn, f"{fam.lower()}-index-0", fam, "index", {}, now, status="champion")
    conn.commit()


def physics_params(conn) -> dict:
    row = champion(conn, PHYSICS)
    return db.loads(row["params"]) if row else {}


def family_of(settings) -> dict[str, str]:
    out = {}
    for fam, phens in settings.scoring["calibration"]["families"].items():
        for p in phens:
            out[p] = fam
    return out
