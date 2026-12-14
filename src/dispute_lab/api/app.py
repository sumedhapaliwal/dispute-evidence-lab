"""HTTP API over ``LabService``.

Meant for localhost. A session scopes requests to one synthetic tenant; it is
not authentication. Evaluation endpoints are operator views over the whole
suite and are not tenant-filtered.
"""

import json
import logging
import sqlite3
from collections.abc import Sequence
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, Response
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .. import __version__
from ..agents.base import Budgets
from ..agents.providers import llm_status
from ..agents.run import ModeUnavailable
from ..evaluation.runner import csv_text
from ..service import Conflict, Invalid, LabService, NotFound

log = logging.getLogger(__name__)

Mode = Literal["reference", "baseline", "escalate", "llm"]
_DEFAULTS = Budgets()


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SessionRequest(Body):
    tenant_id: str = Field(max_length=50)


class BudgetRequest(Body):
    """A caller may tighten the default budgets, never loosen them."""

    max_tool_calls: int = Field(_DEFAULTS.max_tool_calls, ge=1, le=_DEFAULTS.max_tool_calls)
    max_seconds: float = Field(_DEFAULTS.max_seconds, gt=0, le=_DEFAULTS.max_seconds)
    max_total_tokens: int = Field(_DEFAULTS.max_total_tokens, ge=1, le=_DEFAULTS.max_total_tokens)
    max_cost_usd: float | None = Field(None, gt=0)


class RunRequest(Body):
    case_id: str = Field(max_length=50)
    mode: Mode = "reference"
    budgets: BudgetRequest | None = None


class EvaluationRequest(Body):
    mode: Mode = "reference"
    suite: Literal["dev-16", "gen-train", "gen-val", "gen-heldout"] = "dev-16"
    verify: bool = False
    retriever: Literal["bm25", "bm25+links"] = "bm25"
    max_suite_cost_usd: float | None = Field(None, gt=0)
    max_suite_tokens: int | None = Field(None, gt=0)


IdempotencyKey = Annotated[str | None, Header(alias="Idempotency-Key", max_length=100)]


def create_app(
    service: LabService,
    *,
    allowed_hosts: Sequence[str] = ("localhost", "127.0.0.1"),
    close_service: bool = True,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        if close_service:
            service.close()

    app = FastAPI(
        title="Dispute Evidence Lab API",
        version=__version__,
        description="Synthetic data and simulated actions only.",
        lifespan=lifespan,
    )
    # Rejects requests addressed to other host names, which blocks DNS rebinding.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(allowed_hosts))

    for error, status in ((NotFound, 404), (Conflict, 409), (Invalid, 422), (ModeUnavailable, 503)):

        def handler(request: Request, exc: Exception, status: int = status) -> JSONResponse:
            return JSONResponse({"detail": str(exc)}, status_code=status)

        app.add_exception_handler(error, handler)

    @app.exception_handler(sqlite3.OperationalError)
    def database_busy(request: Request, exc: sqlite3.OperationalError) -> JSONResponse:
        # Usually a lock held longer than the busy timeout. Internal text stays in the log.
        log.warning("database error on %s", request.url.path, exc_info=exc)
        return JSONResponse(
            {"detail": "the database is busy or unavailable; retry"},
            status_code=503,
            headers={"Retry-After": "2"},
        )

    @app.exception_handler(Exception)
    def unexpected(request: Request, exc: Exception) -> JSONResponse:
        log.error("unhandled error on %s", request.url.path, exc_info=exc)
        return JSONResponse({"detail": "internal error"}, status_code=500)

    def tenant(session_id: Annotated[str | None, Header(alias="X-Session-ID")] = None) -> str:
        found = service.session_tenant(session_id) if session_id else None
        if not found:
            raise HTTPException(401, "send X-Session-ID from POST /api/sessions")
        return found

    Tenant = Annotated[str, Depends(tenant)]

    @app.get("/api/health")
    def health(response: Response) -> dict:
        status = llm_status()
        checks = service.health()
        healthy = checks["database"] and checks["worker"]
        if not healthy:
            response.status_code = 503
        return {
            "status": "ok" if healthy else "unavailable",
            "version": __version__,
            "checks": {"database": checks["database"], "worker": checks["worker"]},
            "schema_version": checks["schema_version"],
            "data": "synthetic",
            "llm": {"available": status.available, "model": status.model, "missing": status.missing},
        }

    @app.post("/api/sessions", status_code=201)
    def create_session(body: SessionRequest) -> dict:
        return service.create_session(body.tenant_id)

    # -- cases ------------------------------------------------------------------

    @app.get("/api/cases")
    def cases(scope: Tenant) -> list[dict]:
        return service.list_cases(scope)

    @app.get("/api/cases/{case_id}")
    def case(case_id: str, scope: Tenant) -> dict:
        return service.case_summary(case_id, scope)

    @app.get("/api/cases/{case_id}/records")
    def records(case_id: str, scope: Tenant) -> dict:
        return service.case_records(case_id, scope)

    @app.post("/api/cases/{case_id}/reset")
    def reset(case_id: str, scope: Tenant) -> dict:
        return service.reset_case(case_id, scope, actor="api")

    # -- runs -------------------------------------------------------------------

    @app.post("/api/runs", status_code=202)
    def start_run(
        body: RunRequest, scope: Tenant, response: Response, idempotency_key: IdempotencyKey = None
    ) -> dict:
        budgets = Budgets(**body.budgets.model_dump()) if body.budgets else None
        run = service.start_run(
            body.case_id,
            body.mode,
            budgets=budgets,
            tenant_id=scope,
            idempotency_key=idempotency_key,
            actor="api",
        )
        if run["duplicate"]:
            response.status_code = 200
        return run

    @app.get("/api/runs")
    def runs(scope: Tenant, case_id: str | None = None, limit: int = Query(100, ge=1, le=500)) -> list[dict]:
        return service.list_runs(scope, case_id, limit)

    @app.get("/api/runs/{run_id}")
    def run(run_id: str, scope: Tenant) -> dict:
        return service.get_run(run_id, scope)

    @app.get("/api/runs/{run_id}/events")
    def events(run_id: str, scope: Tenant) -> list[dict]:
        return service.run_events(run_id, scope)

    @app.post("/api/runs/{run_id}/cancel")
    def cancel_run(run_id: str, scope: Tenant) -> dict:
        return service.cancel_run(run_id, scope, actor="api")

    @app.get("/api/runs/{run_id}/export")
    def export_run(run_id: str, scope: Tenant) -> Response:
        document = {**service.get_run(run_id, scope), "tool_events": service.run_events(run_id, scope)}
        return _attachment(json.dumps(document, indent=1), f"{run_id}.json", "application/json")

    @app.get("/api/audit-events")
    def audit_events(
        scope: Tenant,
        case_id: str | None = None,
        run_id: str | None = None,
        limit: int = Query(200, ge=1, le=1000),
    ) -> list[dict]:
        return service.audit_events(scope, case_id, run_id, limit)

    # -- evaluations ------------------------------------------------------------

    @app.post("/api/evaluations", status_code=202, dependencies=[Depends(tenant)])
    def start_evaluation(
        body: EvaluationRequest, response: Response, idempotency_key: IdempotencyKey = None
    ) -> dict:
        evaluation = service.start_evaluation(
            body.mode,
            max_suite_cost_usd=body.max_suite_cost_usd,
            max_suite_tokens=body.max_suite_tokens,
            idempotency_key=idempotency_key,
            actor="api",
            suite=body.suite,
            verify=body.verify,
            retriever=body.retriever,
        )
        if evaluation["duplicate"]:
            response.status_code = 200
        return evaluation

    @app.get("/api/evaluations", dependencies=[Depends(tenant)])
    def evaluations(limit: int = Query(50, ge=1, le=200)) -> list[dict]:
        return service.list_evaluations(limit)

    @app.get("/api/evaluations/{evaluation_id}", dependencies=[Depends(tenant)])
    def evaluation(evaluation_id: str) -> dict:
        return service.get_evaluation(evaluation_id)

    @app.post("/api/evaluations/{evaluation_id}/cancel", dependencies=[Depends(tenant)])
    def cancel_evaluation(evaluation_id: str) -> dict:
        return service.cancel_evaluation(evaluation_id, actor="api")

    @app.get("/api/evaluations/{evaluation_id}/export", dependencies=[Depends(tenant)])
    def export_evaluation(evaluation_id: str, format: Literal["json", "csv"] = "json") -> Response:
        result = service.get_evaluation(evaluation_id)["result"]
        if result is None:
            raise Conflict("this evaluation has no result yet")
        if format == "csv":
            return _attachment(csv_text([result]), f"{evaluation_id}.csv", "text/csv")
        return _attachment(json.dumps(result, indent=1), f"{evaluation_id}.json", "application/json")

    return app


def _attachment(content: str, filename: str, media_type: str) -> Response:
    return Response(
        content, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{filename}"'}
    )
