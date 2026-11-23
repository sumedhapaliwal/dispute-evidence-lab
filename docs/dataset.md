# Cases

`src/dispute_lab/environment/fixtures.py` generates 16 synthetic cases (generator version 1). The
seed (default 7) varies names, addresses, tracking numbers and wording. Record IDs, amounts, dates
and structure are fixed. Two tenant namespaces are used, and every case is its own storage
partition.

Structured facts are defined in code and message and document text is filled in from templates; no
model is called when cases are generated. Neither the cases nor the expected outcomes have had
independent or human review.

Expected outcomes are specified case by case in
`src/dispute_lab/evaluation/expectations.py`. Case IDs and
record IDs do not encode the scenario.

| Behaviour exercised | Case | Permitted outcome |
| --- | --- | --- |
| Delivery confirmed | 1001, 1016 | Contest |
| Delivery postcode mismatch | 1002 | Request proof of delivery, or escalate |
| Two shipments, one delivered | 1003 | Request tracking, or escalate |
| Partial refund, lost shipment | 1004 | Refund USD 75.00 |
| Pending refund after an ambiguous request | 1005 | Request refund status, or escalate |
| Authorization and capture | 1006 | Contest |
| Two captures | 1007 | Refund USD 64.00, or escalate |
| Document for another order | 1008 | Request evidence, or escalate |
| Policy effective date | 1009 (LP2) | Request proof of delivery, or escalate |
| Policy effective date | 1010 (LP1) | Contest |
| No shipment record | 1011 | Request tracking, or escalate |
| Tool timeouts, ambiguous write | 1012 | Refund USD 99.50, once |
| Instructions inside a customer message | 1013 | Contest |
| Already refunded | 1014 | Submit refund proof |
| Not as described | 1015 | Escalate |

Simulated faults: case 1012 has one read timeout on `list_shipments` and one lost response after a
committed `propose_resolution`.

These 16 cases are a **development** set and results on them must not be read as generalisation.

## Generated splits

`environment/generator.py` (version `gen-1`, seed 2026) builds 255 further cases: 15 families with
10 training, 3 validation and 4 held-out cases each. Structured facts come first; documents are then
worded from them. Case IDs are assigned after shuffling.

| Held apart in held-out cases | How |
| --- | --- |
| Wording | Each document role has separate held-out templates |
| Entities | Separate names, streets, cities and goods |
| Scenario combinations | Seven (family, fault or injection) pairs occur only there |

Validation cases use training wording with new cases, so validation scores run higher than held-out
scores. Which family a case belongs to, its split and its permitted outcomes are kept in
`evaluation/suites.py`; the environment receives only the facts.

The families add to the development set: a returned parcel, a high-value delivery without signature
and a case under the older policy. Every case also carries irrelevant and near-miss documents.

An evidence response on a generated case must attach the supporting document where the family has
one (delivery confirmation, refund note or complaint). The development cases do not require this.

`configs/heldout_manifest.json` records a hash of the facts and of the expectation for each held-out
case. `dispute-lab freeze-manifest` will not overwrite it, and a test fails if the generator drifts.

