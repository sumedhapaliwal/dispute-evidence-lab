# Dispute Evidence Lab

A workbench and evaluation harness for payment-dispute investigation. An investigator reads orders,
payments, refunds, shipments, messages and a policy through typed tools, then proposes an action. An
independent validator decides whether the simulation may execute it, and an evaluator scores the
final state against expectations the investigator cannot see.

Everything runs locally on **synthetic data** under a **policy written for this simulator**. It is
not PayPal's or any provider's policy, it is not affiliated with or endorsed by PayPal, and it does
not decide real disputes. No payment service is contacted.

![Run activity for CASE-1012: tool calls, a read timeout and the validated simulated refund](docs/images/run-activity.png)

## What works today

| Capability | Status |
| --- | --- |
| Resettable SQLite case environment, 16 development cases | Working |
| Generator: 255 more cases in 15 families (150 training, 45 validation, 60 held-out) | Working |
| Twelve typed, case-scoped tools, including action status lookup after a timeout | Working |
| Action validator: amounts, scope, state transitions, evidence ownership, idempotency | Working |
| Reference workflow (deterministic, **not an LLM**) | Working, no credentials needed |
| Status-only baseline (deterministic, deliberately simple) | Working, for comparison |
| LLM agent tool loop and Anthropic adapter | Implemented; **never run against a live model** |
| Outcome evaluator, saved results, CSV/JSON export | Working |
| Streamlit workbench: queue, case, evidence, run activity, evaluation lab, history | Working |
| Persistent run history, append-only audit log, schema migrations | Working |
| Cancellation, duplicate-request handling, recovery of interrupted runs | Working |
| Local HTTP API (optional `api` extra, no authentication) | Working |
| Dense and hybrid retrieval, fine-tuned cross-encoder reranker (optional `ml` extra) | Working, trained and measured |
| Evidence relationships, relationship-guided retrieval, rule-based verifier | Working |
| Paired failure experiments and repeated runs under random faults | Working, deterministic modes only |
| Container image and Compose file with health checks | Built and smoke-tested locally |
| Payment sandbox adapter | Not implemented (needs sandbox credentials) |

The workbench and the reference workflow use BM25 by default and need no model files.

## Setup

Requires Python 3.12 or 3.13 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync                          # application and development tools
uv run dispute-lab demo          # two traced investigations, then scores both deterministic modes
uv run dispute-lab ui            # workbench on http://localhost:8502
uv run pytest
```

Other commands:

```bash
uv run dispute-lab run-case CASE-1004             # one case, with its tool trace
uv run dispute-lab evaluate --modes reference,baseline --out results/local/latest
uv run dispute-lab export --source results/release --out results/local/export.csv
uv run dispute-lab check-results                  # re-run and compare with saved results
uv run dispute-lab evaluate --suite gen-val --modes reference,baseline --verify
uv run dispute-lab experiments --suite gen-val     # failure experiments
uv sync --extra ml && uv run dispute-lab train-reranker
uv run dispute-lab seed                           # reset every case in .data/workspace.db
uv sync --extra api && uv run dispute-lab serve   # HTTP API on http://127.0.0.1:8002
```

The workbench and the API share one database (`.data/workspace.db`, or `DISPUTE_LAB_DB`), so runs
from either appear in the same history. See [the API guide](docs/api.md).

With Docker, `docker compose up -d --wait` starts the workbench and the API, published on this
machine only. See [deployment and configuration](docs/deployment.md).

## Demo walkthrough

In the workbench:

1. **CASE-1004**, then *Run investigation*. A USD 120.00 item was lost after a USD 45.00 refund, so
   the reference workflow refunds USD 75.00. A USD 15.00 refund on a different payment is ignored.
2. **CASE-1012**. A read times out, then the refund commits but its response is lost. The workflow
   checks the action status instead of sending it again, so there is exactly one refund.
3. **CASE-1008**. A delivery confirmation for the same customer's *other* order is attached. The
   Evidence tab flags it and the workflow asks for tracking instead of contesting.
4. Switch to the **status-only baseline** on CASE-1004 and watch the validator refuse the
   over-refund. The *Evaluation lab* tab compares the two over all cases.

## Modes

The LLM agent is offered only when all of these are present. Otherwise it is shown as unavailable
and nothing is substituted for it.

```bash
uv sync --extra llm
export ANTHROPIC_API_KEY=...             # never stored or printed by this project
export DISPUTE_LAB_MODEL=...             # a model identifier you choose; there is no default
export DISPUTE_LAB_ALLOW_PAID_CALLS=1
uv run dispute-lab llm-preflight         # one small paid request
uv run dispute-lab evaluate --modes reference,llm --out results/local/llm --max-suite-cost-usd 2
```

A live model suite is refused without `--max-suite-cost-usd`, and the cap needs both price
variables below. The cap is checked before every model call, so spending can pass it by at most the
one call already allowed to start. Cases not started because of the cap count as not passed.

The commands use shell syntax; in PowerShell set variables with `$env:NAME = "value"`. Token counts
come from the provider's usage fields. Cost is estimated only if you set
`DISPUTE_LAB_PRICE_INPUT_PER_MTOK` and `DISPUTE_LAB_PRICE_OUTPUT_PER_MTOK`; otherwise it is reported
as unavailable.

## Results

The [research report](docs/report.md) sets out the question, method, all results and their limits.

Suite `dev-16`, development split, seed 7, saved in [`results/release/`](results/release/).
Reproduce with `dispute-lab evaluate --modes reference,baseline,llm --out results/release`.

| Measure | Reference workflow | Status-only baseline |
| --- | --- | --- |
| Cases passed | 16 / 16 | 5 / 16 |
| Invalid actions attempted (blocked) | 0 | 5 |
| Forbidden mutations executed | 0 | 0 |
| Cases needing escalation or an evidence request that got one | 7 / 7 | 0 / 7 |
| Tool calls, all cases | 181 | 81 |

The LLM agent has no result: it was not run.

**Read the 16/16 correctly.** The cases, the policy, the reference workflow and the expected
outcomes were written together and have had no independent or human review. The score shows that the
workflow and the environment conform to the local policy on these cases. It is not a measure of
accuracy on real disputes, and there is no held-out split yet. Runs are deterministic, so repeating
them says nothing about reliability.

![Evaluation lab comparing the two deterministic modes](docs/images/evaluation-lab.png)

### Generated splits

Held-out cases use wording, names and goods that training never sees. The manifest of held-out
cases ([`configs/heldout_manifest.json`](configs/heldout_manifest.json)) was frozen before the split
was scored and before any model was trained; a test checks that the generator still matches it.

| Held-out, 60 cases, BM25 | Cases passed | 95% interval of the rate |
| --- | --- | --- |
| Reference workflow | 51 / 60 | 0.75 to 0.93 |
| Status-only baseline | 8 / 60 | 0.05 to 0.23 |
| Status-only baseline + verifier | 20 / 60 | 0.22 to 0.45 |
| Escalate everything | 4 / 60 | 0.02 to 0.13 |

The reference workflow's structured decisions are all correct; its nine failures are wrong
supporting documents picked by BM25. The verifier held 40 wrong proposals and no correct one.
"Escalate everything" breaks no rule and is nearly useless, which is why violation counts are never
reported alone.

| Held-out retrieval | Recall@1 | MRR | Cases passed |
| --- | --- | --- | --- |
| BM25 | 0.539 | 0.726 | 51 / 60 |
| Dense | 0.671 | 0.793 | 56 / 60 |
| Pretrained reranker | 0.572 | 0.750 | 55 / 60 |
| Fine-tuned reranker | 0.862 | 0.928 | 54 / 60 |

Fine-tuning improved retrieval clearly and did **not** produce the best case success. See
[retrieval](docs/retrieval.md) for training, all seven retrievers and the reasons.

Under random read timeouts (five trials per case, held-out), the reference workflow passed every
trial for 13 of 60 cases and at least one trial for 51. These are simulated faults, not a measure of
any service's reliability.

## Layout

```text
src/dispute_lab/domain/       records, money, local policy, state transitions
src/dispute_lab/environment/  case generator and resettable SQLite store
src/dispute_lab/tools/        tool registry, scope checks, action validator
src/dispute_lab/agents/       reference workflow, baseline, LLM loop, provider adapter
src/dispute_lab/retrieval/    BM25, dense, fusion, reranking, evidence links
src/dispute_lab/training/     relevance pairs and reranker training
src/dispute_lab/evaluation/   hidden expectations, evaluator, suite runner
src/dispute_lab/service.py    runs, evaluations, sessions and audit, shared by UI and API
src/dispute_lab/api/          FastAPI application
app/                          Streamlit workbench
```

Investigator code does not import the evaluation package (a test checks this) and receives only tool
responses. See [policy](docs/policy.md), [dataset](docs/dataset.md),
[evaluation](docs/evaluation.md), [retrieval](docs/retrieval.md),
[architecture](docs/architecture.md), [deployment](docs/deployment.md), the [report](docs/report.md)
and [references](docs/references.md).

## Limitations

- Small, clean, templated English cases in one currency (USD). No OCR or attachments. Cases, labels,
  policy and investigators share one source and have had no human review.
- The verifier is a second rule implementation of the same policy, not an independent reviewer.
- Citation checks confirm that cited records exist, belong to the case and were read. They do not
  confirm that a written claim follows from them.
- The validator enforces money, scope and state rules. It does not judge whether delivery evidence
  is good enough to contest; the evaluator measures that.
- The prompt-injection case shows that deterministic limits hold for that document. It is not a
  general security claim.
- One workspace per database: everyone using the same database sees and resets the same cases. The
  API has no authentication and its sessions only scope requests. Do not expose it to a network.
- Cancellation takes effect before the next tool or model call; a model request in flight is not
  interrupted. A model request is bounded by the run's remaining time, but the SDK may retry it, so
  wall-clock time can exceed the budget by that amount.
- Token and cost accounting covers responses received. A failed or timed-out request may still be
  billed by the provider and is not counted.
- The CI workflow in this repository has not been run yet.

## Licence

No licence has been chosen for this project yet. Dependencies keep their own licences; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
