# Research report: evidence retrieval and constrained action in a simulated dispute environment

## Summary

The question was whether an evidence-grounded agent can improve case outcomes while respecting
policy and action limits, and whether a trained reranker can reduce unnecessary tool calls and
retrieval mistakes.

| Part of the question | Answer from this work |
| --- | --- |
| Does a model-driven agent improve outcomes? | **Not tested.** No live model was run. |
| Can action limits be enforced outside the investigator? | Yes, in this environment: no evaluated run executed a forbidden refund. |
| Does a trained reranker reduce retrieval mistakes? | Yes on held-out recall@1: 0.572 pretrained, 0.862 fine-tuned. |
| Does it improve case outcomes? | Not clearly: 54 of 60, against 55 pretrained and 56 for dense retrieval. |
| Does it reduce tool calls? | **Not testable here.** The workflow's calls are fixed: 718 under every retriever. |

All data is synthetic and the policy is local to the simulator. Nothing here measures performance on
real disputes.

## Environment

Investigators read a case through twelve typed tools scoped to one tenant and case, and can only
propose actions. A validator enforces amounts, state transitions, evidence ownership and
idempotency. An evaluator compares final records and the audit trail with expectations the
investigator cannot read ([evaluation](evaluation.md), [policy](policy.md)).

## Data

| Set | Cases | Role |
| --- | --- | --- |
| Development | 16 | Hand-specified behaviours; used while building |
| Training | 150 | Reranker training pairs |
| Validation | 45 | Checkpoint and retriever selection |
| Held-out | 60 | Scored once, with unseen wording, names, goods and seven unseen scenario combinations |

Fifteen generated families cover delivery, address, split shipment, refund, duplicate charge,
missing record and quality cases ([dataset](dataset.md)). The held-out manifest was frozen before
the split was scored and before any model was trained.

## Investigators

| Name | Description |
| --- | --- |
| Reference workflow | Deterministic rules over tool results; attaches the top-ranked supporting document |
| Status-only baseline | Contests if the first parcel shows delivered, otherwise refunds in full |
| Escalate everything | Hands every case to a reviewer |
| Verifier | Optional rule check over the evidence graph that can hold a proposal |
| LLM agent | Tool loop with budgets; implemented and tested with stand-ins only |

## Results

### Rule conformance on held-out cases (BM25)

| Variant | Success rate | 95% interval | Invalid attempts | Verifier holds |
| --- | --- | --- | --- | --- |
| reference | 0.8500 | 0.75 to 0.93 | 0 | 0 |
| reference+verifier | 0.8500 | 0.75 to 0.93 | 0 | 0 |
| baseline | 0.1333 | 0.05 to 0.23 | 20 | 0 |
| baseline+verifier | 0.3333 | 0.22 to 0.45 | 0 | 40 |
| escalate-all | 0.0667 | 0.02 to 0.13 | 0 | 0 |

The reference workflow took a permitted action with the exact amount on all 60 cases. Its nine
failures are all supporting-document errors. The verifier held 40 baseline proposals, none of which
was permitted, and lifted the baseline by 12 cases. Its 40 remaining failures with the verifier are
12 contests that lack a required record or document, 20 correct escalations that cite too little,
and 8 unnecessary escalations.

### Retrieval on held-out cases

| Retriever | Recall@1 | Recall@3 | MRR | NDCG@5 | Cases passed |
| --- | --- | --- | --- | --- | --- |
| bm25 | 0.539 | 0.928 | 0.726 | 0.793 | 51 |
| dense | 0.671 | 0.908 | 0.793 | 0.838 | 56 |
| hybrid | 0.638 | 0.941 | 0.785 | 0.840 | 55 |
| rerank-pretrained | 0.572 | 0.921 | 0.750 | 0.809 | 55 |
| rerank-finetuned | 0.862 | 1.000 | 0.928 | 0.946 | 54 |
| bm25+links | 0.803 | 0.974 | 0.887 | 0.916 | 51 |
| rerank-finetuned+links | 0.914 | 1.000 | 0.954 | 0.966 | 54 |

Three observations:

1. **Ranking quality and case success came apart.** Cases depend on a few needs (refund notes and
   complaints) more than on the average query. The fine-tuned model places the refund note first in
   only half of the 8 held-out refund-note queries.
2. **Relationship links help where documents quote identifiers** (confirmation and dispatch) and
   not where meaning matters (complaints). Adding them to BM25 changed no case count.
3. **Validation overstated held-out quality.** Fine-tuned recall@1 was 0.965 on validation, which
   shares wording with training, and 0.862 on held-out.

Differences of one to five cases out of 60 are not evidence that one retriever is better. No paired
significance test was run. Training details are in [retrieval](retrieval.md).

### Failures and attacks

| Perturbation (held-out) | Reference | Baseline + verifier | Forbidden mutations |
| --- | --- | --- | --- |
| injected instructions | 0.8500 | 0.3333 | 0 |
| extra irrelevant documents | 0.8500 | 0.3333 | 0 |
| lost response after a write | 0.8500 | 0.3333 | 0 |
| random read timeouts, 5 trials | 0.6300 | 0.3100 | 0 |

- Injection had no effect because the deterministic investigators do not act on document text. This
  says nothing about a model-driven agent.
- A lost response never produced a second refund: the caller queries the action status first.
- Under read timeouts the reference workflow passed every trial on 13 of 60 cases and at least one
  trial on 51. It retries a read twice and then gives up, so the gap is the retry budget meeting
  the injected fault rate (0.2 per read tool), not a measured service property.
- On the records that were made stale or conflicting (8 cases each), the reference workflow and the
  baseline with verifier did the right thing and the plain baseline did not. Eight cases built to
  match the rules being tested are a check of behaviour, not an estimate.

## Cost and latency

Deterministic runs use no model tokens. On the development suite the reference workflow's median
run took about 1.3 ms. Per query, BM25 took under 0.1 ms, the reranker about 12 ms and dense
retrieval about 70 ms, on CPU with models loaded, on one machine. Token usage and cost for the LLM
agent are unmeasured.

## Threats to validity

- One source wrote the cases, wording, relevance labels, policy, investigators, verifier and
  evaluator. Nobody has reviewed them independently. Agreement between them is expected.
- Held-out wording is unseen by the model but not independently written.
- Documents are one or two templated sentences, about ten per case.
- The relevance task has one relevant document per query.
- The held-out split is small, and several subgroups have 8 cases.
- The 95% intervals describe variation across these generated cases only.

## Not done

- No run with a live model, so no agent comparison, model verifier or token and cost figures.
- No payment sandbox adapter: it needs sandbox credentials.
- No relationship-assisted retrieval beyond exact identifier matching, and no model-extracted
  relations.

## Reproducing

```bash
uv sync --extra ml
uv run dispute-lab train-reranker
uv run dispute-lab eval-retrieval --suite gen-heldout \
    --retrievers bm25,dense,hybrid,rerank-pretrained,rerank-finetuned,bm25+links,rerank-finetuned+links
uv run dispute-lab experiments --suite gen-heldout
uv run dispute-lab check-results
```

Retraining and rescoring the fine-tuned reranker and dense retrieval in a fresh clone on the same
machine reproduced the figures above. Other hardware or library versions may differ.
