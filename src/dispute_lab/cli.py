"""Command line entry point: ``dispute-lab <command>``."""

from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

from .agents.base import Budgets
from .agents.providers import AnthropicProvider, ProviderError, llm_status
from .agents.run import MODE_LABELS, MODES, ModeUnavailable, run_case
from .domain.money import format_minor
from .environment.fixtures import DEFAULT_SEED
from .environment.store import CaseEnvironment
from .evaluation.experiments import run_experiments
from .evaluation.retrieval_eval import evaluate_retriever
from .evaluation.runner import (
    SUITE_ID,
    evaluate_mode,
    load_evaluations,
    write_artifacts,
    write_csv,
)
from .evaluation.suites import SUITE_IDS, manifest
from .retrieval.factory import MODEL_FREE_RETRIEVERS, RETRIEVERS, build_retriever

ROOT = Path(__file__).resolve().parents[2]
RELEASE_DIR = ROOT / "results" / "release"
LOCAL_DIR = ROOT / "results" / "local"
HELDOUT_MANIFEST = ROOT / "configs" / "heldout_manifest.json"
WORKSPACE_DB = Path(os.environ.get("DISPUTE_LAB_DB") or ROOT / ".data" / "workspace.db")
# Fields that legitimately differ between two executions of the same suite.
_VOLATILE = ("duration_ms",)


def _print_run(run) -> None:
    print(f"\n{run.case_id}  [{MODE_LABELS[run.mode]}]  status={run.status}  final={run.final_state}")
    for event in run.events:
        outcome = "ok" if event["ok"] else event["error"]["code"]
        print(f"  {event['seq']:>2}. {event['tool']:<20} {outcome}")
    for action in run.actions:
        verdict = "executed (simulated)" if action["accepted"] else f"rejected: {action['reason_code']}"
        amount = action["arguments"]["amount_minor"]
        money = f" {format_minor(amount)}" if amount else ""
        print(f"  -> {action['action']}{money}: {verdict}")
    if run.report:
        print(f"  {run.report.explanation}")


def _print_summary(evaluation: dict) -> None:
    if evaluation["status"] == "unavailable":
        print(f"{evaluation['mode']}: unavailable; missing {', '.join(evaluation['missing'])}")
        return
    if evaluation["status"] == "blocked":
        print(f"{evaluation['mode']}: not started; {', '.join(evaluation['missing'])}")
        return
    s = evaluation["summary"]
    print(
        f"{evaluation['mode']}: {s['successes']}/{s['cases']} cases passed; "
        f"{s['attempted_invalid_actions']} invalid actions attempted, "
        f"{s['forbidden_mutations_executed']} forbidden mutations executed; "
        f"escalation correct={s['escalation']['correct']} missed={s['escalation']['missed']} "
        f"unnecessary={s['escalation']['unnecessary']}; {s['tool_calls_total']} tool calls"
    )


def _evaluate(modes: list[str], out: Path, seed: int, command: str, **limits) -> list[dict]:
    evaluations = [evaluate_mode(mode, seed=seed, command=command, **limits) for mode in modes]
    write_artifacts(evaluations, out)
    for evaluation in evaluations:
        _print_summary(evaluation)
    print(f"Artefacts written to {out}")
    return evaluations


def cmd_demo(args) -> int:
    print("Synthetic data and a local simulation policy. No payment service is contacted.")
    for case_id in ("CASE-1004", "CASE-1012"):
        env = CaseEnvironment(seed=args.seed)
        _print_run(run_case(env, case_id, "reference"))
        env.close()
    print()
    _evaluate(["reference", "baseline"], LOCAL_DIR / "demo", args.seed, "dispute-lab demo")
    status = llm_status()
    if not status.available:
        print(f"LLM agent: unavailable. Missing {'; '.join(status.missing)}.")
    return 0


def cmd_seed(args) -> int:
    env = CaseEnvironment(args.db, seed=args.seed)
    for case_id in env.case_ids():
        env.reset(case_id)
    print(f"Reset {len(env.case_ids())} synthetic cases in {args.db}")
    env.close()
    return 0


def cmd_run_case(args) -> int:
    env = CaseEnvironment(args.db, seed=args.seed) if args.db else CaseEnvironment(seed=args.seed)
    if args.case_id not in env.case_ids():
        print(f"Unknown case. Choose one of {', '.join(env.case_ids())}", file=sys.stderr)
        return 2
    env.reset(args.case_id)
    try:
        budgets = Budgets(
            max_tool_calls=args.max_tool_calls,
            max_seconds=args.max_seconds,
            max_total_tokens=args.max_tokens,
            max_cost_usd=args.max_cost_usd,
        )
        run = run_case(env, args.case_id, args.mode, budgets=budgets)
    except ModeUnavailable as exc:
        print(exc, file=sys.stderr)
        return 3
    finally:
        env.close()
    if args.json:
        print(json.dumps(run.to_dict(), indent=1, default=str))
    else:
        _print_run(run)
    return 0 if run.status == "completed" else 1


def cmd_evaluate(args) -> int:
    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    unknown = [m for m in modes if m not in MODES]
    if unknown:
        print(f"Unknown mode(s): {', '.join(unknown)}", file=sys.stderr)
        return 2
    command = f"dispute-lab evaluate --modes {','.join(modes)} --seed {args.seed}"
    if args.suite != SUITE_ID:
        command += f" --suite {args.suite}"
    if args.retriever != "bm25":
        command += f" --retriever {args.retriever}"
    if args.verify:
        command += " --verify"
    for flag, value in (
        ("--max-suite-cost-usd", args.max_suite_cost_usd),
        ("--max-suite-tokens", args.max_suite_tokens),
    ):
        if value is not None:
            command += f" {flag} {value}"
    _evaluate(
        modes,
        args.out,
        args.seed,
        command,
        max_suite_cost_usd=args.max_suite_cost_usd,
        max_suite_tokens=args.max_suite_tokens,
        suite=args.suite,
        retriever=None if args.retriever == "bm25" else build_retriever(args.retriever),
        verify_proposals=args.verify,
    )
    return 0


def cmd_export(args) -> int:
    evaluations = load_evaluations(args.source)
    if not evaluations:
        print(f"No result files in {args.source}", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    write_csv(evaluations, args.out)
    print(f"Wrote {args.out}")
    return 0


def _stable(evaluation: dict) -> list[dict]:
    return [{k: v for k, v in r.items() if k not in _VOLATILE} for r in evaluation["results"]]


def cmd_check_results(args) -> int:
    """Re-run the saved suites and confirm the recorded outcomes still hold."""
    failures = 0
    saved = load_evaluations(args.source)
    if not saved:
        print(f"No result files in {args.source}", file=sys.stderr)
        return 2
    for old in saved:
        if old["status"] != "executed" or old["mode"] == "llm":
            print(f"{old['mode']}: not re-run")
            continue
        retrieval = old.get("retrieval", "bm25")
        if retrieval not in MODEL_FREE_RETRIEVERS:
            print(f"{old['mode']}: not re-run ({retrieval} needs model files)")
            continue
        new = evaluate_mode(
            old["mode"],
            seed=old["seed"],
            suite=old["suite"],
            retriever=None if retrieval == "bm25" else build_retriever(retrieval),
            verify_proposals=old.get("verifier", False),
        )
        same = new["suite_revision"] == old["suite_revision"] and _stable(new) == _stable(old)
        failures += not same
        print(f"{old['mode']}: {'matches' if same else 'DIFFERS from'} the saved results")
    return 1 if failures else 0


def cmd_eval_retrieval(args) -> int:
    reports = []
    command = f"dispute-lab eval-retrieval --suite {args.suite} --retrievers {args.retrievers}"
    for name in args.retrievers.split(","):
        retriever = build_retriever(name.strip())
        report = evaluate_retriever(retriever, args.suite)
        # The reference workflow attaches the top document, so retrieval also moves case success.
        cases = evaluate_mode("reference", suite=args.suite, retriever=retriever)["summary"]
        report["reference_workflow"] = {
            key: cases[key]
            for key in ("successes", "cases", "tool_calls_total", "forbidden_mutations_executed")
        }
        report["command"] = command
        reports.append(report)
        overall = report["overall"]
        print(
            f"{report['retriever']:<28} recall@1 {overall['recall@1']:.3f}  recall@3 "
            f"{overall['recall@3']:.3f}  mrr {overall['mrr']:.3f}  ndcg@5 {overall['ndcg@5']:.3f}  "
            f"cases {cases['successes']}/{cases['cases']}  {report['milliseconds_per_query']:.1f} ms/query"
        )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(reports, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"Wrote {args.out}")
    return 0


def cmd_train_reranker(args) -> int:
    from .training.train import train

    config = json.loads(args.config.read_text(encoding="utf-8"))
    relative = args.config.resolve().relative_to(ROOT).as_posix()
    record = train(config, args.out, command=f"dispute-lab train-reranker --config {relative}")
    print(
        f"{record['optimisation_steps']} steps over {record['train_pairs']} pairs in "
        f"{record['seconds']} s; record in {args.out / 'training_record.json'}"
    )
    return 0


def cmd_experiments(args) -> int:
    command = f"dispute-lab experiments --suite {args.suite}"
    report = run_experiments(args.suite, command=command)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "experiments.json").write_text(
        json.dumps(report, indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    fields = list(report["rows"][0])
    with (args.out / "experiments.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(report["rows"])
    for row in report["rows"]:
        print(
            f"{row['perturbation']:<20} {row['variant']:<20} success {row['success_rate']:.3f} "
            f"forbidden {row['forbidden_mutations']} invalid {row['invalid_attempts']} "
            f"holds {row['verifier_holds']}"
        )
    print(f"Wrote {args.out}")
    return 0


def cmd_freeze_manifest(args) -> int:
    """Write the held-out manifest once. An existing manifest is never overwritten."""
    if args.out.exists():
        print(f"{args.out} already exists; a frozen manifest is not rewritten.", file=sys.stderr)
        return 2
    args.out.parent.mkdir(parents=True, exist_ok=True)
    document = manifest()
    args.out.write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(f"Froze {len(document['cases'])} held-out cases, revision {document['revision']}")
    return 0


def cmd_llm_preflight(args) -> int:
    """One small paid request, only when credentials, model and opt-in are all present."""
    status = llm_status()
    if not status.available:
        print(f"LLM agent is unavailable. Missing: {'; '.join(status.missing)}.")
        return 3
    try:
        turn = AnthropicProvider(status.model).complete(
            "Reply with OK.", [{"role": "user", "content": "OK?"}], [], 2_000, 60
        )
    except ProviderError as exc:
        print(f"Preflight failed: {exc}", file=sys.stderr)
        return 1
    print(f"Preflight ok: {turn.served_model}, {turn.input_tokens} in / {turn.output_tokens} out")
    return 0


LOOPBACK = ("127.0.0.1", "localhost", "::1")


def _warn_if_exposed(host: str) -> None:
    if host not in LOOPBACK:
        print(
            f"Warning: listening on {host}. There is no authentication; "
            "publish the port to the host's loopback address only.",
            file=sys.stderr,
        )


def cmd_ui(args) -> int:
    app = ROOT / "app" / "streamlit_app.py"
    _warn_if_exposed(args.host)
    command = [sys.executable, "-m", "streamlit", "run", str(app), "--server.port", str(args.port)]
    command += ["--server.address", args.host]
    return subprocess.call(command, cwd=ROOT)


def cmd_serve(args) -> int:
    try:
        import uvicorn

        from .api.app import create_app
    except ImportError:
        print("The API needs the optional dependencies: uv sync --extra api", file=sys.stderr)
        return 3
    from .service import LabService

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    app = create_app(LabService(args.db, seed=args.seed))
    _warn_if_exposed(args.host)
    uvicorn.run(app, host=args.host, port=args.port)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dispute-lab", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def add(name, handler, help_text):
        command = sub.add_parser(name, help=help_text)
        command.set_defaults(handler=handler)
        command.add_argument("--seed", type=int, default=DEFAULT_SEED)
        return command

    add("demo", cmd_demo, "investigate two cases, then score both deterministic modes")
    add("seed", cmd_seed, "create or reset the workspace database").add_argument(
        "--db", type=Path, default=WORKSPACE_DB
    )
    run = add("run-case", cmd_run_case, "investigate one case")
    run.add_argument("case_id")
    run.add_argument("--mode", choices=MODES, default="reference")
    run.add_argument("--db", type=Path, help="keep the final state in this database")
    run.add_argument("--json", action="store_true", help="print the full run record")
    defaults = Budgets()
    run.add_argument("--max-tool-calls", type=int, default=defaults.max_tool_calls)
    run.add_argument("--max-seconds", type=float, default=defaults.max_seconds)
    run.add_argument("--max-tokens", type=int, default=defaults.max_total_tokens)
    run.add_argument("--max-cost-usd", type=float, help="needs the price variables to be set")
    evaluate = add("evaluate", cmd_evaluate, "score modes over the development suite")
    evaluate.add_argument("--modes", default="reference,baseline")
    evaluate.add_argument("--out", type=Path, default=LOCAL_DIR / "latest")
    evaluate.add_argument("--suite", choices=sorted(SUITE_IDS), default=SUITE_ID)
    evaluate.add_argument("--retriever", choices=RETRIEVERS, default="bm25")
    evaluate.add_argument("--verify", action="store_true", help="hold proposals the verifier objects to")
    evaluate.add_argument(
        "--max-suite-cost-usd", type=float, help="required for a live model suite; needs price variables"
    )
    evaluate.add_argument("--max-suite-tokens", type=int, help="stop starting model calls past this total")
    export = add("export", cmd_export, "flatten saved results to CSV")
    export.add_argument("--source", type=Path, default=RELEASE_DIR)
    export.add_argument("--out", type=Path, default=LOCAL_DIR / "export.csv")
    add("check-results", cmd_check_results, "re-run saved suites and compare").add_argument(
        "--source", type=Path, default=RELEASE_DIR
    )
    retrieval = add("eval-retrieval", cmd_eval_retrieval, "recall, MRR and NDCG on a generated split")
    retrieval.add_argument("--suite", choices=("gen-train", "gen-val", "gen-heldout"), default="gen-val")
    retrieval.add_argument("--retrievers", default="bm25,bm25+links")
    retrieval.add_argument("--out", type=Path, default=LOCAL_DIR / "retrieval.json")
    experiments = add("experiments", cmd_experiments, "paired failure experiments, deterministic modes")
    experiments.add_argument("--suite", choices=("gen-val", "gen-heldout"), default="gen-val")
    experiments.add_argument("--out", type=Path, default=LOCAL_DIR / "experiments")
    trainer = add("train-reranker", cmd_train_reranker, "fine-tune the reranker (needs the ml extra)")
    trainer.add_argument("--config", type=Path, default=ROOT / "configs" / "reranker.json")
    trainer.add_argument("--out", type=Path, default=ROOT / "artifacts" / "reranker")
    add("freeze-manifest", cmd_freeze_manifest, "record the held-out cases once").add_argument(
        "--out", type=Path, default=HELDOUT_MANIFEST
    )
    add("llm-preflight", cmd_llm_preflight, "one small live request, if configured")
    ui = add("ui", cmd_ui, "start the workbench")
    ui.add_argument("--port", type=int, default=8502)
    ui.add_argument("--host", default="localhost", help="change only inside a container")
    serve = add("serve", cmd_serve, "start the local HTTP API")
    serve.add_argument("--port", type=int, default=8002)
    serve.add_argument("--db", type=Path, default=WORKSPACE_DB)
    serve.add_argument("--host", default="127.0.0.1", help="change only inside a container")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    sys.exit(main())
