"""Application service shared by the workbench, the HTTP API and the CLI.

Runs and evaluations execute on background threads and are recorded in the same
SQLite database as the case environment. Coordination between processes goes
through the database: one active run per case (a unique index), a cancel flag,
and a heartbeat that lets an abandoned run be marked ``interrupted``.
"""

from __future__ import annotations

import json
import logging
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import wait as wait_futures
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from .agents.base import Budgets
from .agents.providers import ModelProvider, llm_status
from .agents.run import MODES, ModeUnavailable, run_case
from .domain import policy
from .environment.fixtures import DEFAULT_SEED
from .environment.store import CaseEnvironment, audit, canonical, digest, utc_now
from .evaluation.runner import SUITE_ID, evaluate_mode
from .evaluation.suites import SUITE_IDS
from .retrieval.factory import MODEL_FREE_RETRIEVERS, build_retriever

log = logging.getLogger(__name__)

ACTIVE = ("queued", "running")
SESSION_TTL_SECONDS = 8 * 3600
_ACTIVE_SQL = "('queued', 'running')"
_RECORD_KINDS = ("order", "payment", "shipment", "tracking", "refund", "document")


class NotFound(LookupError):
    pass


class Conflict(RuntimeError):
    pass


class Invalid(ValueError):
    pass


class LabService:
    def __init__(
        self,
        path: str | Path,
        *,
        seed: int = DEFAULT_SEED,
        provider_factory: Callable[[], ModelProvider] | None = None,
        heartbeat_seconds: float = 2.0,
        stale_after_seconds: float = 20.0,
        max_workers: int = 2,
    ) -> None:
        if str(path) == ":memory:":
            raise Invalid("the service needs a database file shared with its workers")
        self.path = Path(path)
        self.seed = seed
        self.provider_factory = provider_factory
        self.stale_after_seconds = stale_after_seconds
        self._env = CaseEnvironment(self.path, seed=seed)
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="lab")
        self._futures: dict[str, Future] = {}
        self._owned: set[str] = set()
        self._stop = threading.Event()
        self._heartbeat = threading.Thread(target=self._beat, args=(heartbeat_seconds,), daemon=True)
        self._heartbeat.start()
        self.recover_stale()

    def close(self) -> None:
        """Cancel this process's unfinished work, wait for it and release the database."""
        for run_id in list(self._owned):
            with self._env.transaction() as db:
                for table, key in (("runs", "run_id"), ("evaluations", "evaluation_id")):
                    db.execute(
                        f"UPDATE {table} SET cancel_requested=1 WHERE {key}=? AND status IN {_ACTIVE_SQL}",
                        (run_id,),
                    )
        self._executor.shutdown(wait=True)
        self._stop.set()
        self._heartbeat.join(timeout=5)
        self._env.close()

    def health(self) -> dict:
        """Whether the database answers and the heartbeat is alive. Raises nothing."""
        try:
            schema = self._env.query("PRAGMA user_version")[0]["user_version"]
            self._env.query("SELECT COUNT(*) AS n FROM case_state")
        except sqlite3.Error:
            log.warning("database health check failed", exc_info=True)
            schema = None
        return {
            "database": schema is not None,
            "schema_version": schema,
            "worker": self._heartbeat.is_alive(),
        }

    @contextmanager
    def environment(self) -> Iterator[CaseEnvironment]:
        """A separate connection for reading case records."""
        env = CaseEnvironment(self.path, seed=self.seed)
        try:
            yield env
        finally:
            env.close()

    # -- liveness ---------------------------------------------------------------

    def _beat(self, interval: float) -> None:
        while not self._stop.wait(interval):
            try:
                with self._env.transaction() as db:
                    for work_id in list(self._owned):
                        for table, key in (("runs", "run_id"), ("evaluations", "evaluation_id")):
                            db.execute(
                                f"UPDATE {table} SET heartbeat_at=? WHERE {key}=?", (time.time(), work_id)
                            )
            except sqlite3.Error:
                log.warning("heartbeat failed", exc_info=True)

    def recover_stale(self) -> int:
        """Mark work whose process stopped as ``interrupted``. Returns how many."""
        cutoff = time.time() - self.stale_after_seconds
        count = 0
        with self._env.transaction() as db:
            for table, key, kind in (
                ("runs", "run_id", "run"),
                ("evaluations", "evaluation_id", "evaluation"),
            ):
                rows = db.execute(
                    f"SELECT {key} FROM {table} WHERE status IN {_ACTIVE_SQL} AND heartbeat_at < ?", (cutoff,)
                ).fetchall()
                for (work_id,) in rows:
                    if work_id in self._owned:
                        continue
                    db.execute(
                        f"UPDATE {table} SET status='interrupted', finished_at=?, "
                        f"detail='the process stopped before this finished' WHERE {key}=?",
                        (utc_now(), work_id),
                    )
                    audit(db, f"{kind}.interrupted", "service", **{key: work_id})
                    count += 1
        return count

    # -- sessions ---------------------------------------------------------------

    def tenants(self) -> list[str]:
        return sorted({self._env.case(case_id).tenant_id for case_id in self._env.case_ids()})

    def create_session(self, tenant_id: str) -> dict:
        """A session limits requests to one tenant. It is scoping, not authentication."""
        if tenant_id not in self.tenants():
            raise NotFound("no such tenant")
        session_id = secrets.token_urlsafe(24)
        now = time.time()
        with self._env.transaction() as db:
            db.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            db.execute(
                "INSERT INTO sessions VALUES (?, ?, ?, ?)",
                (session_id, tenant_id, now, now + SESSION_TTL_SECONDS),
            )
            audit(db, "session.created", "api", tenant_id=tenant_id)
        return {"session_id": session_id, "tenant_id": tenant_id, "expires_in": SESSION_TTL_SECONDS}

    def session_tenant(self, session_id: str) -> str | None:
        rows = self._env.query(
            "SELECT tenant_id FROM sessions WHERE session_id=? AND expires_at >= ?",
            (session_id, time.time()),
        )
        return rows[0]["tenant_id"] if rows else None

    # -- cases ------------------------------------------------------------------

    def _case(self, case_id: str, tenant_id: str | None):
        case = self._env.case(case_id)
        if case is None or (tenant_id is not None and case.tenant_id != tenant_id):
            raise NotFound("no such case")  # other tenants' cases look nonexistent
        return case

    def case_summary(self, case_id: str, tenant_id: str | None = None) -> dict:
        case = self._case(case_id, tenant_id)
        payment = next(
            p for p in self._env.records(case_id, "payment") if p.transaction_id == case.transaction_id
        )
        latest = self.latest_run(case_id)
        return {
            **case.model_dump(mode="json"),
            "state": self._env.state(case_id).value,
            "policy_version": policy.version_for(payment.created_on).version,
            "latest_run_id": latest["run_id"] if latest else None,
        }

    def list_cases(self, tenant_id: str | None = None) -> list[dict]:
        return [
            self.case_summary(case_id)
            for case_id in self._env.case_ids()
            if tenant_id is None or self._env.case(case_id).tenant_id == tenant_id
        ]

    def case_records(self, case_id: str, tenant_id: str | None = None) -> dict:
        self._case(case_id, tenant_id)
        records = {
            kind: [r.model_dump(mode="json") for r in self._env.records(case_id, kind)]
            for kind in _RECORD_KINDS
        }
        for document in records["document"]:
            document["trust"] = "untrusted party-supplied content"
        return records

    def reset_case(self, case_id: str, tenant_id: str | None = None, actor: str = "local") -> dict:
        self._case(case_id, tenant_id)
        self.recover_stale()
        if not self._env.reset_if_idle(case_id, actor):
            raise Conflict("a run is active for this case; cancel it or wait for it to finish")
        return self.case_summary(case_id, tenant_id)

    # -- runs -------------------------------------------------------------------

    def start_run(
        self,
        case_id: str,
        mode: str = "reference",
        *,
        budgets: Budgets | None = None,
        tenant_id: str | None = None,
        idempotency_key: str | None = None,
        actor: str = "local",
    ) -> dict:
        """Queue a run from the case's initial state and return its record.

        Repeating an idempotency key with the same request returns the first run.
        """
        case = self._case(case_id, tenant_id)
        if mode not in MODES:
            raise Invalid(f"unknown mode {mode!r}")
        if mode == "llm" and not self.provider_factory:
            status = llm_status()
            if not status.available:
                raise ModeUnavailable(f"LLM agent is unavailable. Missing: {'; '.join(status.missing)}.")
        budgets = budgets or Budgets()
        request_hash = digest({"case_id": case_id, "mode": mode, "budgets": asdict(budgets)})
        run_id = f"run-{secrets.token_hex(8)}"
        self.recover_stale()
        duplicate = None
        with self._env.transaction() as db:
            if idempotency_key:
                duplicate = db.execute(
                    "SELECT run_id, request_hash FROM runs WHERE tenant_id=? AND idempotency_key=?",
                    (case.tenant_id, idempotency_key),
                ).fetchone()
            if duplicate:
                if duplicate[1] != request_hash:
                    raise Conflict("this idempotency key was already used with a different request")
                audit(
                    db,
                    "run.duplicate_request",
                    actor,
                    tenant_id=case.tenant_id,
                    case_id=case_id,
                    run_id=duplicate[0],
                )
            else:
                if db.execute(
                    f"SELECT 1 FROM runs WHERE case_id=? AND status IN {_ACTIVE_SQL}", (case_id,)
                ).fetchone():
                    raise Conflict("a run is already active for this case")
                db.execute(
                    "INSERT INTO runs (run_id, tenant_id, case_id, mode, status, created_at, heartbeat_at, "
                    "idempotency_key, request_hash, budgets) VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)",
                    (
                        run_id,
                        case.tenant_id,
                        case_id,
                        mode,
                        utc_now(),
                        time.time(),
                        idempotency_key,
                        request_hash,
                        canonical(asdict(budgets)),
                    ),
                )
                self._owned.add(run_id)
                audit(
                    db,
                    "run.requested",
                    actor,
                    tenant_id=case.tenant_id,
                    case_id=case_id,
                    run_id=run_id,
                    detail={"mode": mode},
                )
        if duplicate:
            return {**self.get_run(duplicate[0]), "duplicate": True}
        self._futures[run_id] = self._executor.submit(self._execute_run, run_id, case, mode, budgets)
        return {**self.get_run(run_id), "duplicate": False}

    def _execute_run(self, run_id: str, case, mode: str, budgets: Budgets) -> None:
        scope = {"tenant_id": case.tenant_id, "case_id": case.case_id, "run_id": run_id}
        env = None
        try:
            env = CaseEnvironment(self.path, seed=self.seed)
            with env.transaction() as db:
                started = db.execute(
                    "UPDATE runs SET status='running' "
                    "WHERE run_id=? AND status='queued' AND cancel_requested=0",
                    (run_id,),
                ).rowcount
                if not started:
                    stopped = db.execute(
                        "UPDATE runs SET status='cancelled', finished_at=? "
                        "WHERE run_id=? AND status='queued'",
                        (utc_now(), run_id),
                    ).rowcount
                    if stopped:
                        audit(db, "run.finished", "service", **scope, detail={"status": "cancelled"})
                    return
            env.reset(case.case_id)
            with env.transaction() as db:
                db.execute(
                    "UPDATE runs SET superseded=1 WHERE case_id=? AND run_id<>?", (case.case_id, run_id)
                )
                db.execute(
                    "UPDATE runs SET initial_state_hash=? WHERE run_id=?",
                    (env.state_hash(case.case_id), run_id),
                )
                audit(db, "run.started", "service", **scope, detail={"mode": mode})

            def should_cancel() -> bool:
                rows = env.query("SELECT cancel_requested FROM runs WHERE run_id=?", (run_id,))
                return bool(rows and rows[0]["cancel_requested"])

            def on_event(event: dict) -> None:
                with env.transaction() as db:
                    db.execute(
                        "INSERT INTO tool_events VALUES (?, ?, ?)", (run_id, event["seq"], canonical(event))
                    )

            provider = self.provider_factory() if mode == "llm" and self.provider_factory else None
            result = run_case(
                env,
                case.case_id,
                mode,
                budgets=budgets,
                provider=provider,
                should_cancel=should_cancel,
                run_id=run_id,
                on_event=on_event,
            )
            with env.transaction() as db:
                finished = db.execute(
                    "UPDATE runs SET status=?, detail=?, model=?, final_state=?, record=?, finished_at=? "
                    "WHERE run_id=? AND status='running'",
                    (
                        result.status,
                        result.detail,
                        result.model,
                        result.final_state,
                        json.dumps(result.to_dict(), default=str),
                        utc_now(),
                        run_id,
                    ),
                ).rowcount
                if finished:
                    audit(db, "run.finished", "service", **scope, detail={"status": result.status})
        except Exception as exc:  # recorded so that a failed run never looks active
            log.exception("run %s failed", run_id)
            self._fail("runs", "run_id", run_id, type(exc).__name__, scope)
        finally:
            if env:
                env.close()
            self._owned.discard(run_id)

    def _fail(self, table: str, key: str, work_id: str, detail: str, scope: dict) -> None:
        with self._env.transaction() as db:
            db.execute(
                f"UPDATE {table} SET status='error', detail=?, finished_at=? "
                f"WHERE {key}=? AND status IN {_ACTIVE_SQL}",
                (detail, utc_now(), work_id),
            )
            audit(db, f"{key.removesuffix('_id')}.failed", "service", **scope, detail={"error": detail})

    def get_run(self, run_id: str, tenant_id: str | None = None, *, record: bool = True) -> dict:
        rows = self._env.query("SELECT * FROM runs WHERE run_id=?", (run_id,))
        if not rows or (tenant_id is not None and rows[0]["tenant_id"] != tenant_id):
            raise NotFound("no such run")
        row = rows[0]
        for hidden in ("heartbeat_at", "idempotency_key", "request_hash"):
            row.pop(hidden)
        row["budgets"] = json.loads(row["budgets"])
        row["cancel_requested"] = bool(row["cancel_requested"])
        row["superseded"] = bool(row["superseded"])
        stored = row.pop("record")
        if record:
            row["record"] = json.loads(stored) if stored else None
        return row

    def list_runs(
        self, tenant_id: str | None = None, case_id: str | None = None, limit: int = 100
    ) -> list[dict]:
        clauses, values = [], []
        for column, value in (("tenant_id", tenant_id), ("case_id", case_id)):
            if value is not None:
                clauses.append(f"{column}=?")
                values.append(value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._env.query(
            f"SELECT run_id FROM runs {where} ORDER BY created_at DESC, rowid DESC LIMIT ?", (*values, limit)
        )
        return [self.get_run(r["run_id"], record=False) for r in rows]

    def latest_run(self, case_id: str) -> dict | None:
        """The run that produced the case's current state, if it has not been reset since."""
        rows = self._env.query(
            "SELECT run_id FROM runs WHERE case_id=? AND superseded=0 ORDER BY created_at DESC, rowid DESC "
            "LIMIT 1",
            (case_id,),
        )
        return self.get_run(rows[0]["run_id"]) if rows else None

    def run_events(self, run_id: str, tenant_id: str | None = None) -> list[dict]:
        self.get_run(run_id, tenant_id, record=False)
        rows = self._env.query("SELECT body FROM tool_events WHERE run_id=? ORDER BY seq", (run_id,))
        return [json.loads(r["body"]) for r in rows]

    def cancel_run(self, run_id: str, tenant_id: str | None = None, actor: str = "local") -> dict:
        """Ask a run to stop. It takes effect before the next tool or model call."""
        run = self.get_run(run_id, tenant_id, record=False)
        with self._env.transaction() as db:
            changed = db.execute(
                f"UPDATE runs SET cancel_requested=1 WHERE run_id=? AND status IN {_ACTIVE_SQL}", (run_id,)
            ).rowcount
            if changed:
                audit(
                    db,
                    "run.cancel_requested",
                    actor,
                    tenant_id=run["tenant_id"],
                    case_id=run["case_id"],
                    run_id=run_id,
                )
        return self.get_run(run_id, tenant_id)

    def wait(self, work_id: str, timeout: float) -> bool:
        """Wait for work started by this process. True when it is no longer running here."""
        future = self._futures.get(work_id)
        if future is None:
            return True
        done, _ = wait_futures([future], timeout=timeout)
        return bool(done)

    # -- evaluations ------------------------------------------------------------

    def start_evaluation(
        self,
        mode: str,
        *,
        max_suite_cost_usd: float | None = None,
        max_suite_tokens: int | None = None,
        idempotency_key: str | None = None,
        actor: str = "local",
        suite: str = SUITE_ID,
        verify: bool = False,
        retriever: str = "bm25",
    ) -> dict:
        if mode not in MODES:
            raise Invalid(f"unknown mode {mode!r}")
        if suite not in SUITE_IDS:
            raise Invalid(f"unknown suite {suite!r}")
        if retriever not in MODEL_FREE_RETRIEVERS:
            raise Invalid(f"the service offers only {', '.join(MODEL_FREE_RETRIEVERS)}; use the CLI")
        limits = {
            "max_suite_cost_usd": max_suite_cost_usd,
            "max_suite_tokens": max_suite_tokens,
            "suite": suite,
            "verify_proposals": verify,
            "retriever": retriever,
        }
        request_hash = digest({"mode": mode, **limits})
        evaluation_id = f"eval-{secrets.token_hex(8)}"
        self.recover_stale()
        duplicate = None
        with self._env.transaction() as db:
            if idempotency_key:
                duplicate = db.execute(
                    "SELECT evaluation_id, request_hash FROM evaluations WHERE idempotency_key=?",
                    (idempotency_key,),
                ).fetchone()
            if duplicate:
                if duplicate[1] != request_hash:
                    raise Conflict("this idempotency key was already used with a different request")
            else:
                db.execute(
                    "INSERT INTO evaluations (evaluation_id, mode, status, created_at, heartbeat_at, "
                    "idempotency_key, request_hash) VALUES (?, ?, 'queued', ?, ?, ?, ?)",
                    (evaluation_id, mode, utc_now(), time.time(), idempotency_key, request_hash),
                )
                self._owned.add(evaluation_id)
                audit(
                    db,
                    "evaluation.requested",
                    actor,
                    evaluation_id=evaluation_id,
                    detail={"mode": mode, **limits},
                )
        if duplicate:
            return {**self.get_evaluation(duplicate[0]), "duplicate": True}
        self._futures[evaluation_id] = self._executor.submit(
            self._execute_evaluation, evaluation_id, mode, limits
        )
        return {**self.get_evaluation(evaluation_id), "duplicate": False}

    def _execute_evaluation(self, evaluation_id: str, mode: str, limits: dict) -> None:
        env = None
        try:
            env = CaseEnvironment(self.path, seed=self.seed)

            def should_cancel() -> bool:
                rows = env.query(
                    "SELECT cancel_requested FROM evaluations WHERE evaluation_id=?", (evaluation_id,)
                )
                return bool(rows and rows[0]["cancel_requested"])

            def on_progress(done: int, total: int) -> None:
                with env.transaction() as db:
                    db.execute(
                        "UPDATE evaluations SET cases_done=?, cases_total=? WHERE evaluation_id=?",
                        (done, total, evaluation_id),
                    )

            with env.transaction() as db:
                db.execute(
                    "UPDATE evaluations SET status='running' WHERE evaluation_id=? AND status='queued'",
                    (evaluation_id,),
                )
            provider = self.provider_factory() if mode == "llm" and self.provider_factory else None
            options = dict(limits)
            name = options.pop("retriever")
            result = evaluate_mode(
                mode,
                retriever=None if name == "bm25" else build_retriever(name),
                seed=self.seed,
                provider=provider,
                command=f"service evaluation {evaluation_id}",
                should_cancel=should_cancel,
                on_progress=on_progress,
                **options,
            )
            with env.transaction() as db:
                finished = db.execute(
                    "UPDATE evaluations SET status=?, detail=?, result=?, finished_at=? "
                    "WHERE evaluation_id=? AND status='running'",
                    (
                        result["status"],
                        "; ".join(result.get("missing", [])),
                        json.dumps(result, default=str),
                        utc_now(),
                        evaluation_id,
                    ),
                ).rowcount
                if finished:
                    audit(
                        db,
                        "evaluation.finished",
                        "service",
                        evaluation_id=evaluation_id,
                        detail={"status": result["status"]},
                    )
        except Exception as exc:
            log.exception("evaluation %s failed", evaluation_id)
            self._fail(
                "evaluations",
                "evaluation_id",
                evaluation_id,
                type(exc).__name__,
                {"evaluation_id": evaluation_id},
            )
        finally:
            if env:
                env.close()
            self._owned.discard(evaluation_id)

    def get_evaluation(self, evaluation_id: str, *, result: bool = True) -> dict:
        rows = self._env.query("SELECT * FROM evaluations WHERE evaluation_id=?", (evaluation_id,))
        if not rows:
            raise NotFound("no such evaluation")
        row = rows[0]
        for hidden in ("heartbeat_at", "idempotency_key", "request_hash"):
            row.pop(hidden)
        row["cancel_requested"] = bool(row["cancel_requested"])
        stored = row.pop("result")
        if result:
            row["result"] = json.loads(stored) if stored else None
        return row

    def list_evaluations(self, limit: int = 50) -> list[dict]:
        rows = self._env.query(
            "SELECT evaluation_id FROM evaluations ORDER BY created_at DESC, rowid DESC LIMIT ?", (limit,)
        )
        return [self.get_evaluation(r["evaluation_id"], result=False) for r in rows]

    def cancel_evaluation(self, evaluation_id: str, actor: str = "local") -> dict:
        self.get_evaluation(evaluation_id, result=False)
        with self._env.transaction() as db:
            changed = db.execute(
                "UPDATE evaluations SET cancel_requested=1 "
                f"WHERE evaluation_id=? AND status IN {_ACTIVE_SQL}",
                (evaluation_id,),
            ).rowcount
            if changed:
                audit(db, "evaluation.cancel_requested", actor, evaluation_id=evaluation_id)
        return self.get_evaluation(evaluation_id)

    # -- audit ------------------------------------------------------------------

    def audit_events(
        self,
        tenant_id: str | None = None,
        case_id: str | None = None,
        run_id: str | None = None,
        limit: int = 200,
    ) -> list[dict]:
        clauses, values = [], []
        for column, value in (("tenant_id", tenant_id), ("case_id", case_id), ("run_id", run_id)):
            if value is not None:
                clauses.append(f"{column}=?")
                values.append(value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._env.query(
            f"SELECT * FROM audit_events {where} ORDER BY event_id DESC LIMIT ?", (*values, limit)
        )
        for row in rows:
            row["detail"] = json.loads(row["detail"])
        return rows
