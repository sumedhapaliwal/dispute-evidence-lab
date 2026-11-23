# Evidence retrieval and reranking

## Task

Each generated case carries about ten documents. A query states one information need, built only
from facts the investigator can see (parcel number, order, postcode, item, payment), and has exactly
one relevant document. The others are hard negatives from the same case: a delivery confirmation
for the same customer's other order, another parcel's dispatch note, a refund on another payment,
and unrelated messages that reuse the query's words.

| Need | Relevant document |
| --- | --- |
| `confirmation` | Carrier confirmation for this shipment |
| `dispatch` | Merchant note about sending this shipment |
| `grievance` | The customer's actual complaint |
| `refund_note` | Note about the refund on the disputed payment |

Candidates are all documents of the case, so tenant and case are filtered before ranking. Relevance
labels come from the generator and have had no human review.

## Retrievers

| Name | How it ranks |
| --- | --- |
| `bm25` | Okapi BM25 |
| `dense` | Cosine similarity, `sentence-transformers/all-MiniLM-L6-v2` |
| `hybrid` | Reciprocal rank fusion (k = 60) of `bm25` and `dense` |
| `rerank-pretrained` | Cross-encoder over the top 10 BM25 candidates |
| `rerank-finetuned` | The same, with the fine-tuned checkpoint |
| `...+links` | Any of the above, then documents naming the queried parcel or payment first and documents filed under another order last |

Both rerankers get the same candidates under the same budget of 10. With about ten documents per
case that is nearly all of them.

## Training

| Setting | Value |
| --- | --- |
| Base checkpoint | `cross-encoder/ms-marco-TinyBERT-L2-v2` (Apache-2.0), revision `81d1926f67cb` |
| Why this checkpoint | About 18 MB; it trains in seconds on a CPU with little free memory |
| Objective | Binary cross-entropy per (query, document) pair, positive weight 4 |
| Data | 1,900 pairs from the 150 training cases: each positive with 4 negatives from its case |
| Schedule | 4 epochs, batch 16, learning rate 5e-5, 10% warm-up, maximum length 96, seed 0 |
| Run | 476 optimisation steps, 29.5 s on 2 CPU threads |
| Checkpoint | Epoch 2, lowest validation loss (0.335, **0.114**, 0.220, 0.177 by epoch) |

Pointwise relevance fits the labels: one relevant document per query and known negatives. Losses,
configuration, data hashes and library versions are in
[`results/reranker/training_record.json`](../results/reranker/training_record.json). Weights are
not committed; training reproduces them into `artifacts/`.

```bash
uv sync --extra ml
uv run dispute-lab train-reranker                      # configs/reranker.json
uv run dispute-lab train-reranker --config configs/reranker_smoke.json --out artifacts/smoke
uv run dispute-lab eval-retrieval --suite gen-val --retrievers bm25,rerank-finetuned
```

The first run downloads the two checkpoints into `.data/models`.

## Results

The set of retrievers and the checkpoint were fixed on the validation split; the held-out split was
then scored once. Nothing was changed afterwards.

**Held-out: 60 cases, 152 queries, unseen wording, names and goods**

| Retriever | Recall@1 | Recall@3 | MRR | NDCG@5 | Cases passed |
| --- | --- | --- | --- | --- | --- |
| bm25 | 0.539 | 0.928 | 0.726 | 0.793 | 51 / 60 |
| dense | 0.671 | 0.908 | 0.793 | 0.838 | **56 / 60** |
| hybrid | 0.638 | 0.941 | 0.785 | 0.840 | 55 / 60 |
| rerank-pretrained | 0.572 | 0.921 | 0.750 | 0.809 | 55 / 60 |
| rerank-finetuned | 0.862 | **1.000** | 0.928 | 0.946 | 54 / 60 |
| bm25+links | 0.803 | 0.974 | 0.887 | 0.916 | 51 / 60 |
| rerank-finetuned+links | **0.914** | **1.000** | **0.954** | **0.966** | 54 / 60 |

**Validation: 45 cases, 114 queries, training wording**

| Retriever | Recall@1 | MRR | Cases passed |
| --- | --- | --- | --- |
| bm25 | 0.544 | 0.719 | 39 / 45 |
| dense | 0.579 | 0.729 | 41 / 45 |
| hybrid | 0.570 | 0.739 | 44 / 45 |
| rerank-pretrained | 0.658 | 0.794 | 43 / 45 |
| rerank-finetuned | 0.965 | 0.983 | 45 / 45 |
| bm25+links | 0.798 | 0.877 | 40 / 45 |
| rerank-finetuned+links | 1.000 | 1.000 | 45 / 45 |

"Cases passed" is the reference workflow using that retriever to choose the supporting document it
attaches. All tool decisions are otherwise identical, and no run executed a forbidden mutation.

## What the numbers do and do not show

- Fine-tuning raised held-out recall@1 from 0.572 to 0.862, but **it did not give the best case
  success**: `dense` passed two more cases. Held-out recall@1 by need shows why. The fine-tuned
  model is weak on refund notes (0.50 against 1.00 for `dense`) and strong on complaints (0.85
  against 0.50). Refund notes affect more case outcomes than their 8 queries suggest.
- Gaps of a few cases out of 60 are too small to rank the retrievers on case success.
- The drop from 0.965 to 0.862 between validation and held-out is the cost of unseen wording.
- `+links` relies on documents quoting parcel numbers exactly, which these templates often do. It
  helps confirmations and dispatch notes and does little for complaints.
- The documents are short templates, written by the same source as the labels, including the
  held-out ones. None of this measures retrieval on real dispute correspondence.
- Latency is measured on one machine with the model already loaded.
