# HTTP API

```bash
uv sync --extra api
uv run dispute-lab serve            # http://127.0.0.1:8002, interactive docs at /docs
```

The server listens on localhost only and has **no authentication**. A session limits requests to
one synthetic tenant (`merchant-a` or `merchant-b`); anyone who can reach the port can create one.
Requests addressed to other host names are rejected.

```bash
curl -s -X POST http://127.0.0.1:8002/api/sessions \
     -H 'content-type: application/json' -d '{"tenant_id": "merchant-b"}'
curl -s -X POST http://127.0.0.1:8002/api/runs \
     -H 'X-Session-ID: <session_id>' -H 'Idempotency-Key: demo-1' \
     -H 'content-type: application/json' -d '{"case_id": "CASE-1004"}'
curl -s http://127.0.0.1:8002/api/runs/<run_id> -H 'X-Session-ID: <session_id>'
```

| Method and path | Purpose |
| --- | --- |
| `GET /api/health` | Database and worker checks (`503` if either fails), versions, LLM availability; no session needed |
| `POST /api/sessions` | Open a tenant session, valid for eight hours |
| `GET /api/cases`, `GET /api/cases/{id}` | Cases of the session's tenant |
| `GET /api/cases/{id}/records` | Order, payments, shipments, tracking, refunds, documents |
| `POST /api/cases/{id}/reset` | Restore the initial state (refused while a run is active) |
| `POST /api/runs` | Queue a run; budgets may only be tightened |
| `GET /api/runs`, `GET /api/runs/{id}` | Run history and records |
| `GET /api/runs/{id}/events` | Tool events, available while the run is in progress |
| `POST /api/runs/{id}/cancel` | Ask a run to stop |
| `GET /api/runs/{id}/export` | Download one run |
| `GET /api/audit-events` | Audit log for the tenant |
| `POST /api/evaluations` | Run a `suite` in one mode; optional `verify`, `retriever` (`bm25`, `bm25+links`) and caps |
| `GET /api/evaluations`, `GET /api/evaluations/{id}` | Stored evaluations |
| `POST /api/evaluations/{id}/cancel` | Stop before the next case, tool call or model call |
| `GET /api/evaluations/{id}/export?format=json\|csv` | Download results |

Errors: `401` no valid session, `404` unknown or other tenant's record, `409` conflicting request
(active run, reused idempotency key with a different body), `422` invalid input, `503` mode
unavailable or database busy (with `Retry-After`), `500` with no internal detail.

Evaluation endpoints are operator views over the whole suite, including scenario families and
per-check outcomes. They need a session but are not filtered by tenant.

## Behaviour

- **Duplicates.** Repeating `POST /api/runs` with the same `Idempotency-Key` and body returns the
  first run with status `200`.
- **One active run per case.** Enforced by a unique index, so it holds across processes.
- **Cancellation** is cooperative: it takes effect before the next tool or model call. A model
  request already in flight is not interrupted.
- **Restart.** Active work sends a heartbeat. If its process stops, the run or evaluation is marked
  `interrupted` after about 20 seconds, the next time the service is used.
