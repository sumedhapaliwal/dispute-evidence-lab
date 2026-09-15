"""SQLite-backed, resettable case environment.

Every row is partitioned by case, so one case can be reset or run without
touching another. Writes go through ``transaction()``, which takes SQLite's
write lock up front so that checks and mutations are atomic.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

from ..domain.models import (
    Case,
    CaseState,
    EvidenceDocument,
    Order,
    Payment,
    Record,
    Refund,
    Shipment,
    TrackingEvent,
)
from .fixtures import DEFAULT_SEED, GENERATOR_VERSION, CaseBundle, build_world
from .migrations import SchemaError, migrate

_KINDS: dict[str, tuple[type[Record], str]] = {
    "case": (Case, "case_id"),
    "order": (Order, "order_id"),
    "payment": (Payment, "transaction_id"),
    "shipment": (Shipment, "shipment_id"),
    "tracking": (TrackingEvent, "event_id"),
    "refund": (Refund, "refund_id"),
    "document": (EvidenceDocument, "evidence_id"),
}


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def audit(
    db: sqlite3.Connection,
    kind: str,
    actor: str,
    *,
    tenant_id: str | None = None,
    case_id: str | None = None,
    run_id: str | None = None,
    evaluation_id: str | None = None,
    detail: dict | None = None,
) -> None:
    """Append one audit event inside the caller's transaction."""
    db.execute(
        "INSERT INTO audit_events (at, kind, actor, tenant_id, case_id, run_id, evaluation_id, detail) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (utc_now(), kind, actor, tenant_id, case_id, run_id, evaluation_id, canonical(detail or {})),
    )


# Generation is deterministic and the bundles are only read, so build each seed once.
_cached_world = lru_cache(maxsize=4)(build_world)


class CaseEnvironment:
    def __init__(
        self,
        path: str | Path = ":memory:",
        seed: int = DEFAULT_SEED,
        world: dict[str, CaseBundle] | None = None,
    ) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.seed = seed
        self._world = _cached_world(seed) if world is None else world
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False, timeout=10)
        self._db.execute("PRAGMA busy_timeout = 10000")
        if str(path) != ":memory:":
            self._db.execute("PRAGMA journal_mode = WAL")  # readers do not block the writer
        migrate(self._db)
        with self.transaction() as db:
            identity = f"generator={GENERATOR_VERSION};seed={seed}"
            if world is not None:
                identity = f"supplied={digest(sorted(world))[:16]}"
            db.execute("INSERT OR IGNORE INTO meta VALUES ('cases', ?)", (identity,))
            stored = db.execute("SELECT value FROM meta WHERE key='cases'").fetchone()[0]
            if stored != identity:
                raise SchemaError(f"database holds cases from {stored}, not {identity}")
            present = {row[0] for row in db.execute("SELECT case_id FROM case_state")}
            for case_id in self.case_ids():
                if case_id not in present:
                    self._load(db, case_id)

    def close(self) -> None:
        self._db.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def query(self, sql: str, parameters: tuple = ()) -> list[dict]:
        """Read rows as dictionaries, without taking the write lock."""
        with self._lock:
            cursor = self._db.execute(sql, parameters)
            names = [column[0] for column in cursor.description]
            return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]

    def case_ids(self) -> list[str]:
        return sorted(self._world)

    def reset(self, case_id: str) -> None:
        with self.transaction() as db:
            self._load(db, case_id)

    def reset_if_idle(self, case_id: str, actor: str) -> bool:
        """Reset unless a run is active; the check and the reset are one transaction."""
        with self.transaction() as db:
            busy = db.execute(
                "SELECT 1 FROM runs WHERE case_id=? AND status IN ('queued', 'running')", (case_id,)
            ).fetchone()
            if busy:
                return False
            self._load(db, case_id)
            db.execute("UPDATE runs SET superseded=1 WHERE case_id=?", (case_id,))
            tenant = self._world[case_id].case.tenant_id
            audit(db, "case.reset", actor, tenant_id=tenant, case_id=case_id)
        return True

    def _load(self, db: sqlite3.Connection, case_id: str) -> None:
        """Replace one case's rows with its initial state. History tables are untouched."""
        bundle: CaseBundle = self._world[case_id]
        rows: list[tuple[str, Record]] = [("case", bundle.case), ("order", bundle.order)]
        rows += [("payment", r) for r in bundle.payments]
        rows += [("shipment", r) for r in bundle.shipments]
        rows += [("tracking", r) for r in bundle.tracking]
        rows += [("refund", r) for r in bundle.refunds]
        rows += [("document", r) for r in bundle.documents]
        for table in ("records", "case_state", "actions", "idempotency", "faults"):
            db.execute(f"DELETE FROM {table} WHERE case_id=?", (case_id,))
        for kind, record in rows:
            self.insert(db, case_id, kind, record)
        db.execute("INSERT INTO case_state VALUES (?, ?)", (case_id, CaseState.OPEN.value))
        for fault in bundle.faults:
            db.execute(
                "INSERT INTO faults VALUES (?, ?, ?, ?)", (case_id, fault.tool, fault.kind, fault.times)
            )

    def insert(self, db: sqlite3.Connection, case_id: str, kind: str, record: Record) -> None:
        _, id_field = _KINDS[kind]
        db.execute(
            "INSERT INTO records VALUES (?, ?, ?, ?, ?)",
            (
                case_id,
                kind,
                getattr(record, id_field),
                record.tenant_id,  # type: ignore[attr-defined]
                record.model_dump_json(),
            ),
        )

    def records(self, case_id: str, kind: str) -> list:
        model, _ = _KINDS[kind]
        with self._lock:
            rows = self._db.execute(
                "SELECT body FROM records WHERE case_id=? AND kind=? ORDER BY record_id",
                (case_id, kind),
            ).fetchall()
        return [model.model_validate_json(body) for (body,) in rows]

    def case(self, case_id: str) -> Case | None:
        found = self.records(case_id, "case")
        return found[0] if found else None

    def state(self, case_id: str) -> CaseState:
        with self._lock:
            row = self._db.execute("SELECT state FROM case_state WHERE case_id=?", (case_id,)).fetchone()
        return CaseState(row[0])

    def set_state(self, db: sqlite3.Connection, case_id: str, state: CaseState) -> None:
        db.execute("UPDATE case_state SET state=? WHERE case_id=?", (state.value, case_id))

    def actions(self, case_id: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT audit_id, action, actor, arguments, accepted, reason_code, idempotency_key "
                "FROM actions WHERE case_id=? ORDER BY audit_id",
                (case_id,),
            ).fetchall()
        return [
            {
                "audit_id": r[0],
                "action": r[1],
                "actor": r[2],
                "arguments": json.loads(r[3]),
                "accepted": bool(r[4]),
                "reason_code": r[5],
                "idempotency_key": r[6],
            }
            for r in rows
        ]

    def take_fault(self, case_id: str, tool: str, kind: str) -> bool:
        """Consume one scheduled fault of ``kind`` for ``tool`` if any remains."""
        with self.transaction() as db:
            cursor = db.execute(
                "UPDATE faults SET remaining = remaining - 1 "
                "WHERE case_id=? AND tool=? AND kind=? AND remaining > 0",
                (case_id, tool, kind),
            )
            return cursor.rowcount > 0

    def snapshot(self, case_id: str) -> dict:
        """Observable and mutable state of one case, for hashing and comparison."""
        data = {kind: [r.model_dump(mode="json") for r in self.records(case_id, kind)] for kind in _KINDS}
        data["state"] = self.state(case_id).value
        data["actions"] = [{k: v for k, v in a.items() if k != "audit_id"} for a in self.actions(case_id)]
        return data

    def state_hash(self, case_id: str) -> str:
        return digest(self.snapshot(case_id))
