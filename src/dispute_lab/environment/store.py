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
from .fixtures import DEFAULT_SEED, CaseBundle, build_world

_SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    case_id TEXT NOT NULL, kind TEXT NOT NULL, record_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL, body TEXT NOT NULL,
    PRIMARY KEY (case_id, kind, record_id));
CREATE TABLE IF NOT EXISTS case_state (case_id TEXT PRIMARY KEY, state TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS actions (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT, case_id TEXT NOT NULL, action TEXT NOT NULL,
    actor TEXT NOT NULL, arguments TEXT NOT NULL, accepted INTEGER NOT NULL,
    reason_code TEXT NOT NULL, idempotency_key TEXT);
CREATE TABLE IF NOT EXISTS idempotency (
    case_id TEXT NOT NULL, key TEXT NOT NULL, payload_hash TEXT NOT NULL, result TEXT NOT NULL,
    PRIMARY KEY (case_id, key));
CREATE TABLE IF NOT EXISTS faults (
    case_id TEXT NOT NULL, tool TEXT NOT NULL, kind TEXT NOT NULL, remaining INTEGER NOT NULL);
"""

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


class CaseEnvironment:
    def __init__(self, path: str | Path = ":memory:", seed: int = DEFAULT_SEED) -> None:
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.seed = seed
        self._world = build_world(seed)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False, timeout=10)
        self._db.executescript(_SCHEMA)
        for case_id in self._world:
            if not self._db.execute("SELECT 1 FROM case_state WHERE case_id=?", (case_id,)).fetchone():
                self.reset(case_id)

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

    def case_ids(self) -> list[str]:
        return sorted(self._world)

    def reset(self, case_id: str) -> None:
        bundle: CaseBundle = self._world[case_id]
        rows: list[tuple[str, Record]] = [("case", bundle.case), ("order", bundle.order)]
        rows += [("payment", r) for r in bundle.payments]
        rows += [("shipment", r) for r in bundle.shipments]
        rows += [("tracking", r) for r in bundle.tracking]
        rows += [("refund", r) for r in bundle.refunds]
        rows += [("document", r) for r in bundle.documents]
        with self.transaction() as db:
            for table in ("records", "case_state", "actions", "idempotency", "faults"):
                db.execute(f"DELETE FROM {table} WHERE case_id=?", (case_id,))  # noqa: S608
            for kind, record in rows:
                self.insert(db, case_id, kind, record)
            db.execute("INSERT INTO case_state VALUES (?, ?)", (case_id, CaseState.OPEN.value))
            for fault in bundle.faults:
                db.execute(
                    "INSERT INTO faults VALUES (?, ?, ?, ?)",
                    (case_id, fault.tool, fault.kind, fault.times),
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
