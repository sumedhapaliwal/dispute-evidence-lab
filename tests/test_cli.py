import csv

from dispute_lab import cli
from dispute_lab.evaluation.expectations import EXPECTATIONS


def test_evaluate_export_and_check_round_trip(tmp_path, capsys):
    out = tmp_path / "results"
    assert cli.main(["evaluate", "--out", str(out)]) == 0
    assert {p.name for p in out.iterdir()} == {"reference.json", "baseline.json", "summary.csv"}
    assert cli.main(["export", "--source", str(out), "--out", str(tmp_path / "e.csv")]) == 0
    with (tmp_path / "e.csv").open(encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert len(rows) == 2 * len(EXPECTATIONS)
    assert cli.main(["check-results", "--source", str(out)]) == 0
    assert "DIFFERS" not in capsys.readouterr().out


def test_run_case_and_seed(tmp_path, capsys):
    database = str(tmp_path / "w.db")
    assert cli.main(["seed", "--db", database]) == 0
    assert cli.main(["run-case", "CASE-1004", "--db", database]) == 0
    assert "USD 75.00" in capsys.readouterr().out
    assert cli.main(["run-case", "CASE-0"]) == 2
