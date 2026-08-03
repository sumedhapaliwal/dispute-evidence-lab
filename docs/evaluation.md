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

## Reporting

Result files record the suite revision (hash of cases and expectations), source revision, split,
seed, per-case initial-state hashes, mode, model, prompt or workflow and tool-schema versions,
budgets, command and time. Latency percentiles use the nearest-rank method and are machine
dependent; `check-results` ignores them.

Counts are reported without confidence intervals: the suite is small, has one trial per case and
was not sampled from any population.
