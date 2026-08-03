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

## Tests of the model path

`tests/test_llm_controller.py` uses scripted stand-ins, and `tests/test_provider_sdk.py` drives the
real SDK against a local stub server. Neither calls a model, and neither is evidence of how a model
would perform.
