"""The figures quoted in the README and report must match the saved artefacts."""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def load(name):
    return json.loads(read(name))


def cells(line):
    return [c.strip().strip("*") for c in line.strip().strip("|").split("|")]


@pytest.mark.parametrize("document", ["docs/retrieval.md", "docs/report.md"])
def test_heldout_retrieval_table_matches_results(document):
    reports = {r["retriever"]: r for r in load("results/retrieval/gen-heldout.json")}
    text = read(document)
    for name, report in reports.items():
        row = next(line for line in text.splitlines() if line.startswith(f"| {name} |"))
        values = cells(row)
        overall = report["overall"]
        expected = [overall[k] for k in ("recall@1", "recall@3", "mrr", "ndcg@5")]
        assert [float(v) for v in values[1:5]] == [round(x, 3) for x in expected], (document, name)
        assert int(values[5].split()[0]) == report["reference_workflow"]["successes"], (document, name)


def test_report_experiment_table_matches_results():
    rows = {
        r["variant"]: r
        for r in load("results/experiments/gen-heldout/experiments.json")["rows"]
        if r["perturbation"] == "none"
    }
    for variant, row in rows.items():
        line = next(x for x in read("docs/report.md").splitlines() if x.startswith(f"| {variant} |"))
        _, rate, interval, invalid, holds = cells(line)
        assert float(rate) == row["success_rate"]
        assert [float(x) for x in re.findall(r"\d\.\d+", interval)] == [
            round(x, 2) for x in row["success_rate_interval_95"]
        ]
        assert (int(invalid), int(holds)) == (row["invalid_attempts"], row["verifier_holds"])


def test_readme_development_results_match_release_files():
    text = read("README.md")
    reference = load("results/release/reference.json")["summary"]
    baseline = load("results/release/baseline.json")["summary"]
    passed = f"| Cases passed | {reference['successes']} / 16 | {baseline['successes']} / 16 |"
    calls = f"| Tool calls, all cases | {reference['tool_calls_total']} | {baseline['tool_calls_total']} |"
    assert passed in text and calls in text
