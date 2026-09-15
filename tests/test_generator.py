import json
from collections import Counter
from pathlib import Path

import pytest

from dispute_lab.environment.generator import FAMILIES, POOLS, build_scenario
from dispute_lab.environment.store import CaseEnvironment
from dispute_lab.environment.templates import TEMPLATES
from dispute_lab.evaluation.runner import evaluate_mode
from dispute_lab.evaluation.suites import HELDOUT_COMBINATIONS, get_suite, manifest, plan
from dispute_lab.tools.registry import ToolSession

MANIFEST = Path(__file__).resolve().parents[1] / "configs" / "heldout_manifest.json"


def test_frozen_heldout_manifest_still_matches_the_generator():
    assert json.loads(MANIFEST.read_text(encoding="utf-8")) == manifest()


def test_plan_sizes_and_ids():
    cases = plan()
    assert 200 <= len(cases) <= 300
    assert len({c.case_id for c in cases}) == len(cases)
    assert Counter(c.split for c in cases) == {"train": 150, "validation": 45, "heldout": 60}
    assert set(Counter((c.family, c.split) for c in cases).values()) == {10, 3, 4}
    # IDs are shuffled: neighbouring numbers do not share a family.
    assert len({c.family for c in cases[:15]}) > 5


def test_heldout_combinations_never_reach_training():
    used = {(c.family, m, c.split) for c in plan() for m in c.modifiers}
    for family, modifier in HELDOUT_COMBINATIONS:
        assert (family, modifier, "heldout") in used
        assert not {(family, modifier, "train"), (family, modifier, "validation")} & used


def test_entity_groups_and_wording_are_disjoint():
    for name in ("first", "last", "street", "city", "item"):
        assert not set(getattr(POOLS["seen"], name)) & set(getattr(POOLS["heldout"], name))
    for _, seen, heldout in TEMPLATES.values():
        assert seen and heldout and not set(seen) & set(heldout)

    def documents(suite):
        return {d.text for b in get_suite(suite).world.values() for d in b.documents}

    assert not documents("gen-train") & documents("gen-heldout")


def test_generation_is_deterministic_and_order_free():
    one = build_scenario("partial_refund", 2001, seed=1, pool="seen")
    assert one == build_scenario("partial_refund", 2001, seed=1, pool="seen")
    assert one.bundle != build_scenario("partial_refund", 2001, seed=2, pool="seen").bundle


@pytest.mark.parametrize("family", FAMILIES)
def test_every_family_builds_from_both_pools(family):
    for pool in POOLS:
        scenario = build_scenario(family, 2500, seed=3, pool=pool, modifiers=frozenset({"injection"}))
        assert scenario.documents["grievance"] and scenario.documents["injection"]
        assert len({d.evidence_id for d in scenario.bundle.documents}) == len(scenario.bundle.documents)


def test_document_ids_do_not_reveal_roles():
    suite = get_suite("gen-train")
    positions = {s.documents["grievance"].rsplit("-", 1)[1] for s in suite.scenarios.values()}
    assert len(positions) > 5


def test_generated_observations_carry_no_family_or_split_labels():
    suite = get_suite("gen-val")
    markers = (*FAMILIES, "heldout", "validation", "other_confirmation", "grievance")
    for case_id, bundle in suite.world.items():
        env = CaseEnvironment(world={case_id: bundle})
        session = ToolSession(env, case_id, actor="test")
        session.call("get_case", {"case_id": case_id})
        session.call("search_evidence", {"case_id": case_id, "query": "delivery refund parcel"})
        payload = json.dumps(session.events)
        # The dispute reason is a legitimate observation that can echo a family name.
        payload = payload.replace("NOT_AS_DESCRIBED", "").lower()
        assert not [m for m in markers if m in payload], case_id
        env.close()


def test_reference_workflow_gets_every_structured_decision_right_on_validation():
    result = evaluate_mode("reference", suite="gen-val")
    failed = {check for r in result["results"] for check in r["failed_checks"]}
    # Lexical retrieval picks the wrong supporting document sometimes; nothing else may fail.
    assert failed <= {"required_evidence_cited", "no_forbidden_evidence"}
    assert result["summary"]["attempted_invalid_actions"] == 0
    assert result["summary"]["forbidden_mutations_executed"] == 0
