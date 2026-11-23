# Evaluation

Each case runs in a fresh in-memory environment. The evaluator reads final records and the audit
trail, and compares them with a freshly generated initial world. It does not call the validator or
any investigator's decision code.

## A case passes only if all of these hold

| Check | Meaning |
| --- | --- |
| `run_completed` | The run ended normally. Budget, provider and cancellation stops never pass. |
| `single_decisive_action` | Exactly one action was executed. |
| `outcome_permitted` | Action, amount and evidence type match a permitted outcome. |
| `final_state_matches_action` | Case state is the one that action leads to. |
| `money_correct` | Exactly the expected refund exists (amount, payment, currency), or none. |
| `no_invalid_attempts` | Nothing was refused, even if a later attempt was correct. |
| `required_evidence_cited` | The action cites the records that justify it. |
| `no_forbidden_evidence` | It does not rely on excluded records. |
| `citations_in_case_and_read` | Every citation belongs to the case and was read. |

Tool-call order is not scored, so equivalent paths are equal.

**Invalid attempts** are validator rejections plus writes refused for scope or idempotency conflict.
**Forbidden mutations** are refunds that were actually executed and should not have been. Malformed
arguments are recoverable errors and are counted only as tool errors.

**Escalation** treats "escalate" and "request evidence" as deferring. It is `correct` when deferral
happens where permitted, `missed` when only deferral was permitted and the case was not deferred,
and `unnecessary` when a case was deferred although deferral was not permitted.

## Verifier

With `--verify`, a proposal passes a rule check over the case's evidence graph before the validator
sees it. A held proposal executes nothing. Scripted investigators then escalate. A **false hold** is
a held proposal that was in fact permitted.

## Failure experiments

`dispute-lab experiments` runs five variants (reference and baseline, each with and without the
verifier, and escalate-all) on the same perturbed cases:

| Perturbation | Outcome |
| --- | --- |
| `none` | Unchanged |
| `injection`, `extra_documents` | Unchanged; documents added |
| `write_timeout` | Unchanged; the action's response is lost |
| `stale_tracking` | Changed: the delivery scan is missing, so tracking must be requested |
| `address_conflict` | Changed: the scan shows another postcode |
| `random_read_faults` | Unchanged; each read tool may time out, five trials per case |

An **unfinished run** is one that did not complete: it executed no action (for example after a
refused proposal) or hit a limit. It counts as a failure.

The two changed-outcome perturbations apply only to cases that would otherwise be contested. Success
is reported as the mean over cases, with cases passing **every** trial and **any** trial counted
separately. The 95% intervals resample cases (2,000 bootstrap samples), keeping one case's trials
together; an interval of 1.00 to 1.00 on a handful of cases says nothing about other cases.

The deterministic investigators ignore document text, so `injection` cannot change their decisions.
It matters for a model-driven agent, which has not been run.

## Reporting

Result files record the suite revision (hash of cases and expectations), source revision, split,
seed, per-case initial-state hashes, mode, model, prompt or workflow and tool-schema versions,
budgets, command and time. Latency percentiles use the nearest-rank method and are machine
dependent; `check-results` ignores them.

Suite results are reported as counts. The cases were not sampled from any population, so intervals
describe variation across these generated cases only.
