# Architecture

```text
investigator (reference | baseline | LLM loop)
        |  tool name + arguments          ^  bounded, structured response
        v                                 |
   ToolSession: fixed tenant and case, argument validation, observed-record set
        |                                 |
        |  reads                          |  writes (proposals)
        v                                 v
   CaseEnvironment (SQLite)  <---  ActionService: validate, execute, audit, idempotency
        ^
        |  reads final records and audit trail only
   evaluator + hidden expectations
```

- The investigator has no SQL, file, shell or network tool.
- The LLM agent and the scripted workflows use the same registry and the same budgets
  (tool calls, wall-clock time; tokens and cost for the model loop).
- Read timeouts are retried with bounded backoff. Writes are never retried blindly: the caller
  queries the action status and, if needed, repeats with the same idempotency key.
- The LLM loop runs tools only when the stop reason is `tool_use`, returns all results of a turn in
  one message, and ends through a `finish_investigation` call whose citations are checked.
- Server-side model fallback is not enabled, so that a run is not silently served by another model.
  A refusal is recorded as its own run status.

The evaluator shares the process with the investigators. The separation is by module boundary and
tool interface, not by sandbox. A model reached over an API only sees tool responses.

## Retrieval and verification

`search_evidence` ranks the case's documents with a pluggable retriever. Model-based retrievers are
built in `retrieval/factory.py`; the ranking, fusion and reranking logic takes plain callables and
is tested without any model. `retrieval/links.py` builds a graph from record IDs and exact
identifier matches, used by relationship-guided retrieval, the evidence view and the verifier.

The service and API offer only the model-free retrievers. Model-based ones run through the CLI.

## Service, storage and concurrency

`LabService` is the single entry point for the workbench and the API. Runs and evaluations execute
on background threads with their own database connections. One SQLite file (write-ahead logging)
holds the case state and, in separate tables that a case reset never touches, run history, tool
events, evaluations, sessions and the audit log. Database triggers reject updates and deletes on the
audit log; this guards against application mistakes, not against someone with access to the file.

Schema changes are ordered migrations tracked with `user_version`. A database written by release
0.1.0 upgrades in place; a newer one, or one holding cases from another seed, is refused.

Coordination between processes goes through the database: a unique index allows one active run per
case, cancellation is a stored flag, and a heartbeat lets abandoned work be marked `interrupted`.

Evaluations always use a fresh in-memory environment per case, so modes are compared from identical
initial states with identical budgets, and interactive runs cannot affect them.

## Tests of the model path

`tests/test_llm_controller.py` uses scripted stand-ins, and `tests/test_provider_sdk.py` drives the
real SDK against a local stub server. Neither calls a model, and neither is evidence of how a model
would perform.
