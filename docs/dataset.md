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

All 16 cases are a **development** set. There is no validation or held-out split yet, and results
must not be read as generalisation.
