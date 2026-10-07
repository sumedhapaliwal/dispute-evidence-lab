import pytest

from dispute_lab.environment.fixtures import build_world
from dispute_lab.evaluation.suites import get_suite
from dispute_lab.retrieval.lexical import Bm25Retriever
from dispute_lab.retrieval.links import CaseRecords, EvidenceGraph, LinkedRetriever, bind


def graph(case_id, world=None):
    return EvidenceGraph(CaseRecords.from_bundle((world or build_world())[case_id]))


def test_which_package_holds_each_item_and_did_it_reach_the_address():
    answer = graph("CASE-1003").delivery_by_item()
    first, second = answer["ITM-1003-1"], answer["ITM-1003-2"]
    assert first["shipments"] == ["SHP-1003-1"] and first["delivered"] and first["address_matches"]
    assert second["shipments"] == ["SHP-1003-2"] and not second["delivered"]
    assert not graph("CASE-1002").delivery_by_item()["ITM-1002-1"]["address_matches"]


def test_conflicts_are_reported_only_where_a_check_finds_one():
    assert [c.kind for c in graph("CASE-1002").conflicts()] == ["delivery_address"]
    assert [c.kind for c in graph("CASE-1008").conflicts()] == ["other_order_document"]
    assert [c.kind for c in graph("CASE-1005").conflicts()] == ["refund_outcome_unknown"]
    assert graph("CASE-1001").conflicts() == []


def test_mentions_carry_the_matched_span():
    world = get_suite("gen-val").world
    spans = 0
    for case_id, bundle in world.items():
        texts = {d.evidence_id: d.text for d in bundle.documents}
        numbers = {s.shipment_id: s.tracking_number for s in bundle.shipments}
        for link in graph(case_id, world).links:
            if link.relation == "mentions" and link.target in numbers:
                start, end = link.span
                assert texts[link.source][start:end] == numbers[link.target]
                spans += 1
    assert spans > 20


def test_links_stay_inside_the_case():
    world = build_world()
    for case_id, bundle in world.items():
        number = case_id.removeprefix("CASE-")
        for link in graph(case_id).links:
            if link.relation != "filed_under_other_order":
                assert number in link.source and number in link.target


def test_linked_retrieval_demotes_other_order_documents():
    records = CaseRecords.from_bundle(build_world()["CASE-1008"])
    documents = [(d.evidence_id, f"{d.title} {d.text}") for d in records.documents]
    ranked = bind(LinkedRetriever(Bm25Retriever()), records).rank("delivery confirmation", documents)
    assert ranked[-1][0] == "DOC-1008-2"
    with pytest.raises(ValueError):
        LinkedRetriever(Bm25Retriever()).rank("x", documents)
