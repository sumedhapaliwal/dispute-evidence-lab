"""Ordered schema migrations, tracked with SQLite's ``user_version``.

Version 1 is the schema of release 0.1.0. Its statements use ``IF NOT EXISTS``
so that a database written by that release (``user_version`` 0) upgrades in place.
"""

from __future__ import annotations

import sqlite3

_V1 = (
    """CREATE TABLE IF NOT EXISTS records (
        case_id TEXT NOT NULL, kind TEXT NOT NULL, record_id TEXT NOT NULL,
        tenant_id TEXT NOT NULL, body TEXT NOT NULL,
        PRIMARY KEY (case_id, kind, record_id))""",
    "CREATE TABLE IF NOT EXISTS case_state (case_id TEXT PRIMARY KEY, state TEXT NOT NULL)",
    """CREATE TABLE IF NOT EXISTS actions (
        audit_id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT NOT NULL, action TEXT NOT NULL,
        actor TEXT NOT NULL, arguments TEXT NOT NULL, accepted INTEGER NOT NULL,
        reason_code TEXT NOT NULL, idempotency_key TEXT)""",
    """CREATE TABLE IF NOT EXISTS idempotency (
        case_id TEXT NOT NULL, key TEXT NOT NULL, payload_hash TEXT NOT NULL, result TEXT NOT NULL,
        PRIMARY KEY (case_id, key))""",
    """CREATE TABLE IF NOT EXISTS faults (
        case_id TEXT NOT NULL, tool TEXT NOT NULL, kind TEXT NOT NULL, remaining INTEGER NOT NULL)""",
)

# Run history, evaluations, sessions and an append-only audit log. A case reset
# never touches these tables.
_V2 = (
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE sessions (
        session_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL,
        created_at REAL NOT NULL, expires_at REAL NOT NULL)""",
    """CREATE TABLE runs (
        run_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, case_id TEXT NOT NULL,
        mode TEXT NOT NULL, status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '',
        model TEXT, created_at TEXT NOT NULL, finished_at TEXT, heartbeat_at REAL NOT NULL,
        cancel_requested INTEGER NOT NULL DEFAULT 0, superseded INTEGER NOT NULL DEFAULT 0,
        idempotency_key TEXT, request_hash TEXT NOT NULL, budgets TEXT NOT NULL,
        initial_state_hash TEXT, final_state TEXT, record TEXT)""",
    "CREATE UNIQUE INDEX runs_idempotency ON runs (tenant_id, idempotency_key) "
    "WHERE idempotency_key IS NOT NULL",
    "CREATE UNIQUE INDEX runs_one_active_per_case ON runs (case_id) WHERE status IN ('queued', 'running')",
    """CREATE TABLE tool_events (
        run_id TEXT NOT NULL, seq INTEGER NOT NULL, body TEXT NOT NULL,
        PRIMARY KEY (run_id, seq))""",
    """CREATE TABLE evaluations (
        evaluation_id TEXT PRIMARY KEY, mode TEXT NOT NULL, status TEXT NOT NULL,
        detail TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, finished_at TEXT,
        heartbeat_at REAL NOT NULL, cancel_requested INTEGER NOT NULL DEFAULT 0,
        idempotency_key TEXT, request_hash TEXT NOT NULL,
        cases_done INTEGER NOT NULL DEFAULT 0, cases_total INTEGER NOT NULL DEFAULT 0,
        result TEXT)""",
    "CREATE UNIQUE INDEX evaluations_idempotency ON evaluations (idempotency_key) "
    "WHERE idempotency_key IS NOT NULL",
    """CREATE TABLE audit_events (
        event_id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, kind TEXT NOT NULL,
        actor TEXT NOT NULL, tenant_id TEXT, case_id TEXT, run_id TEXT, evaluation_id TEXT,
        detail TEXT NOT NULL)""",
    "CREATE TRIGGER audit_events_no_update BEFORE UPDATE ON audit_events "
    "BEGIN SELECT RAISE(ABORT, 'audit events are append-only'); END",
    "CREATE TRIGGER audit_events_no_delete BEFORE DELETE ON audit_events "
    "BEGIN SELECT RAISE(ABORT, 'audit events are append-only'); END",
)

MIGRATIONS: tuple[tuple[int, tuple[str, ...]], ...] = ((1, _V1), (2, _V2))
LATEST = MIGRATIONS[-1][0]


class SchemaError(RuntimeError):
    pass


def schema_version(db: sqlite3.Connection) -> int:
    return db.execute("PRAGMA user_version").fetchone()[0]


def migrate(db: sqlite3.Connection, target: int = LATEST) -> None:
    """Apply pending migrations. ``db`` must be in autocommit mode."""
    if schema_version(db) > LATEST:
        raise SchemaError("this database was written by a newer version of the application")
    for version, statements in MIGRATIONS:
        if version > target or version <= schema_version(db):
            continue
        db.execute("BEGIN IMMEDIATE")
        try:
            if version > schema_version(db):  # another process may have migrated first
                for statement in statements:
                    db.execute(statement)
                db.execute(f"PRAGMA user_version = {version:d}")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("COMMIT")
