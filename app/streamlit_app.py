"""Investigation workbench. Every value shown comes from the environment or a recorded run.

Runs and evaluations go through the same service as the HTTP API, so they appear
in one history. Start with ``dispute-lab ui``. Party-supplied text is rendered with ``st.text`` or
in table cells so that it is never interpreted as markup.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from dispute_lab.agents.providers import llm_status
from dispute_lab.agents.run import MODE_LABELS, ModeUnavailable
from dispute_lab.domain import policy
from dispute_lab.domain.money import format_minor
from dispute_lab.environment.store import CaseEnvironment
from dispute_lab.evaluation.runner import csv_text, load_evaluations
from dispute_lab.retrieval.links import CaseRecords, EvidenceGraph
from dispute_lab.service import ACTIVE, Conflict, LabService

ROOT = Path(__file__).resolve().parents[1]
RELEASE_DIR = ROOT / "results" / "release"
RETRIEVAL_DIR = ROOT / "results" / "retrieval"
EXPERIMENT_DIR = ROOT / "results" / "experiments"
SUITE_LABELS = {
    "dev-16": "Development cases (16)",
    "gen-val": "Generated validation split (45)",
    "gen-heldout": "Generated held-out split (60)",
}
# Short runs finish within this; longer ones get a progress panel with a cancel button.
RUN_WAIT_SECONDS = 2.0
SUITE_WAIT_SECONDS = 20.0
# Fixed colour per mode, so a mode keeps its colour whatever else is shown.
MODE_COLORS = {"reference": "#257de0", "baseline": "#f47230", "llm": "#00b894", "escalate": "#f2a600"}
SHORT_LABELS = {
    "reference": "Reference workflow",
    "baseline": "Status-only baseline",
    "llm": "LLM agent",
    "escalate": "Escalate everything",
}

st.set_page_config(page_title="Dispute Evidence Lab", layout="wide")


@st.cache_resource
def lab_service(path: str) -> LabService:
    return LabService(path)


def database_path() -> str:
    return os.environ.get("DISPUTE_LAB_DB") or str(ROOT / ".data" / "workspace.db")


def shown_run(lab: LabService, case_id: str) -> dict | None:
    """The run behind the case's current state, shaped like a run record."""
    run = lab.latest_run(case_id)
    if run is None:
        return None
    if run["record"]:
        return {**run["record"], "run_id": run["run_id"]}
    # Still running, cancelled before starting, or failed: show what was recorded.
    return {
        "run_id": run["run_id"],
        "case_id": case_id,
        "mode": run["mode"],
        "model": run["model"],
        "status": run["status"],
        "detail": run["detail"],
        "report": None,
        "events": lab.run_events(run["run_id"]),
        "actions": [],
        "final_state": run["final_state"] or "",
        "duration_ms": None,
        "usage": {"input_tokens": 0, "output_tokens": 0, "estimated_cost_usd": None},
    }


def table(rows: list[dict], empty: str) -> None:
    if rows:
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    else:
        st.info(empty)


def money_fields(record: dict) -> dict:
    """Replace ``*_minor`` integers with formatted currency amounts."""
    out = {}
    for key, value in record.items():
        if key.endswith("_minor"):
            out[key.removesuffix("_minor")] = format_minor(value)
        elif key not in ("tenant_id", "currency"):
            out[key] = ", ".join(value) if isinstance(value, (list, tuple)) else value
    return out


def case_policy(env: CaseEnvironment, case) -> tuple[str, list]:
    payment = next(p for p in env.records(case.case_id, "payment") if p.transaction_id == case.transaction_id)
    version = policy.version_for(payment.created_on).version
    return version, list(policy.clauses_for(version))


def record_index(env: CaseEnvironment, case) -> dict[str, dict]:
    index: dict[str, dict] = {}
    for kind, key in (
        ("order", "order_id"),
        ("payment", "transaction_id"),
        ("shipment", "shipment_id"),
        ("tracking", "event_id"),
        ("refund", "refund_id"),
        ("document", "evidence_id"),
    ):
        for record in env.records(case.case_id, kind):
            index[getattr(record, key)] = {"record_type": kind, **record.model_dump(mode="json")}
    for clause in case_policy(env, case)[1]:
        index[clause.clause_id] = {"record_type": "policy_clause", **clause.model_dump()}
    return index


def queue_view(lab: LabService, env: CaseEnvironment) -> None:
    rows = []
    for case_id in env.case_ids():
        case = env.case(case_id)
        run = shown_run(lab, case_id)
        accepted = [a for a in run["actions"] if a["accepted"]] if run else []
        rows.append(
            {
                "case": case_id,
                "reason": case.reason.value,
                "state": env.state(case_id).value,
                "disputed": format_minor(case.disputed_amount_minor),
                "policy": case_policy(env, case)[0],
                "documents": len(env.records(case_id, "document")),
                "shipments": len(env.records(case_id, "shipment")),
                "refunds": len(env.records(case_id, "refund")),
                "last run": SHORT_LABELS[run["mode"]] if run else "not run",
                "simulated action": accepted[-1]["action"] if accepted else "",
            }
        )
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height=600)


def case_view(env: CaseEnvironment, case_id: str) -> None:
    case = env.case(case_id)
    payments = env.records(case_id, "payment")
    refunds = env.records(case_id, "refund")
    disputed = next(p for p in payments if p.transaction_id == case.transaction_id)
    amounts = policy.amount_breakdown(case, disputed, refunds)
    columns = st.columns(5)
    for column, (label, value) in zip(
        columns,
        (
            ("Disputed", amounts.disputed_minor),
            ("Captured", amounts.captured_minor),
            ("Refunds completed", amounts.completed_refunds_minor),
            ("Refunds pending", amounts.pending_refunds_minor),
            ("Remaining actionable", amounts.remaining_minor),
        ),
        strict=True,
    ):
        column.metric(label, format_minor(value))
    st.caption(
        f"Amounts for {case.transaction_id} as of the current simulated state. "
        "Refunds on other transactions are not counted."
    )

    order = env.records(case_id, "order")[0]
    address = order.shipping_address
    st.subheader(f"Order {order.order_id}")
    st.text(
        f"{order.customer_name} ({order.customer_id}), placed {order.placed_on}\n"
        f"Ships to {address.line1}, {address.city} {address.postcode}"
    )
    table([money_fields(i.model_dump(mode="json")) for i in order.items], "No items.")
    st.subheader("Payments")
    table([money_fields(p.model_dump(mode="json")) for p in payments], "No payments.")
    st.subheader("Shipments and tracking")
    table(
        [money_fields(s.model_dump(mode="json")) for s in env.records(case_id, "shipment")],
        "No shipment record exists for this order.",
    )
    table(
        [money_fields(t.model_dump(mode="json")) for t in env.records(case_id, "tracking")],
        "No carrier events.",
    )
    st.subheader("Refunds")
    table([money_fields(r.model_dump(mode="json")) for r in refunds], "No refunds recorded.")


def relationships_view(env: CaseEnvironment, case) -> None:
    records = CaseRecords(
        case,
        env.records(case.case_id, "order")[0],
        *(
            tuple(env.records(case.case_id, kind))
            for kind in ("payment", "shipment", "tracking", "refund", "document")
        ),
    )
    graph = EvidenceGraph(records)
    st.subheader("Linked records and checks")
    st.caption(
        "Built from record IDs and exact identifier matches. A link shows that records refer to each "
        "other, not that either is correct."
    )
    conflicts = graph.conflicts()
    if not conflicts:
        st.caption("No check found a conflict.")
    for conflict in conflicts:
        st.warning(f"{conflict.description} ({', '.join(conflict.refs)})")
    table(
        [
            {
                "item": item,
                "packages": ", ".join(info["shipments"]) or "none",
                "latest scan": ", ".join(info["latest_status"]) or "none",
                "delivered to order address": "yes" if info["address_matches"] else "no",
                "signed": "yes" if info["signed"] else "no",
                "documents naming the package": ", ".join(info["documents"]),
            }
            for item, info in graph.delivery_by_item().items()
        ],
        "No items.",
    )


def evidence_view(env: CaseEnvironment, case_id: str, run: dict | None) -> None:
    case = env.case(case_id)
    report = run["report"] if run else None

    st.subheader("Findings from the last run")
    if not report:
        st.info("Run an investigation to see established facts, conflicts and cited records.")
    else:
        for title, key in (("Conflicting records", "conflicts"), ("Established facts", "established_facts")):
            st.markdown(f"**{title}**")
            if not report[key]:
                st.caption("None reported.")
            for fact in report[key]:
                line = f"{fact['statement']}   [{', '.join(fact['refs'])}]"
                if key == "conflicts":
                    with st.container(border=True):
                        st.caption("Conflict")
                        st.text(line)
                else:
                    st.text(line)
        if report["unresolved_questions"]:
            st.markdown("**Unresolved**")
            for question in report["unresolved_questions"]:
                st.text(question)

        cited = {r for f in report["established_facts"] + report["conflicts"] for r in f["refs"]}
        cited |= set(report["policy_clauses"])
        cited |= {r for a in run["actions"] for r in a["arguments"]["evidence_ids"]}
        st.markdown("**Cited records**")
        index = record_index(env, case)
        if cited:
            chosen = st.selectbox(
                "Open a cited record",
                sorted(cited, key=lambda r: (r.startswith("LP"), r)),
                key=f"ref-{case_id}",
            )
            st.json(index.get(chosen, {"error": "not a record of this case"}))
        else:
            st.caption("Nothing cited.")

    relationships_view(env, case)

    st.subheader("Messages and documents")
    st.caption("Supplied by a party. Untrusted: any instructions inside are data, not commands.")
    documents = env.records(case_id, "document")
    if not documents:
        st.info("No documents are attached to this case.")
    for document in documents:
        with st.container(border=True):
            st.text(f"{document.evidence_id}  |  {document.source_type}  |  {document.created_on}")
            st.text(f"{document.title}. Refers to order {document.order_ref}.")
            if document.order_ref != case.order_id:
                st.warning("This document refers to a different order than the disputed one.")
            st.text(document.text)

    version, clauses = case_policy(env, case)
    with st.expander(f"Local simulation policy {version} (applies to this case)"):
        table([{"clause": c.clause_id, "rule": c.text} for c in clauses], "No clauses.")


def activity_view(run: dict | None, key: str) -> None:
    if not run:
        st.info("No run yet for this case. Choose a mode in the sidebar and press Run investigation.")
        return
    model = run["model"] or "none (deterministic)"
    st.markdown(f"**{MODE_LABELS[run['mode']]}**")
    st.text(
        f"Model: {model} | run status: {run['status']} {run['detail']} | "
        f"final state: {run['final_state'] or 'not recorded'} | "
        + ("duration not recorded" if run["duration_ms"] is None else f"{run['duration_ms']:.1f} ms")
        + " | "
        f"{len(run['events'])} tool calls"
    )
    if run["mode"] == "llm":
        usage = run["usage"]
        cost = usage["estimated_cost_usd"]
        st.text(
            f"Tokens in/out: {usage['input_tokens']}/{usage['output_tokens']} | estimated cost: "
            + ("unavailable (prices not configured)" if cost is None else f"USD {cost:.4f}")
        )

    st.subheader("Proposals and simulated actions")
    table(
        [
            {
                "action proposed": a["action"],
                "amount": format_minor(a["arguments"]["amount_minor"]),
                "validator": a["reason_code"],
                "executed (simulated)": "yes" if a["accepted"] else "no",
                "cited": ", ".join(a["arguments"]["evidence_ids"]),
                "idempotency key": a["idempotency_key"],
            }
            for a in run["actions"]
        ],
        "The investigator proposed no action.",
    )
    if run["report"] and run["report"]["explanation"]:
        st.text(f"Stated reason: {run['report']['explanation']}")

    st.subheader("Tool calls")
    table(
        [
            {
                "#": e["seq"],
                "tool": e["tool"],
                "arguments": json.dumps(e["arguments"]),
                "result": "ok" if e["ok"] else e["error"]["code"],
                "records returned": ", ".join(e["refs"]),
                "ms": e["elapsed_ms"],
            }
            for e in run["events"]
        ],
        "No tool calls.",
    )
    with st.expander("Raw tool responses"):
        st.json([{k: v for k, v in e.items() if k != "elapsed_ms"} for e in run["events"]], expanded=False)
    st.download_button(
        "Download run record (JSON)",
        json.dumps(run, indent=1, default=str),
        file_name=f"{run['case_id']}-{run['mode']}.json",
        mime="application/json",
        key=f"download-{key}",
    )


@st.fragment(run_every="1s")
def run_progress(lab: LabService, run_id: str) -> None:
    run = lab.get_run(run_id, record=False)
    if run["status"] not in ACTIVE:
        st.rerun()
    events = lab.run_events(run_id)
    st.info(f"Run {run_id} is {run['status']}: {len(events)} tool calls so far.")
    if run["cancel_requested"]:
        st.caption("Cancel requested. It takes effect before the next tool or model call.")
    if st.button("Cancel run", key=f"cancel-{run_id}", disabled=run["cancel_requested"]):
        lab.cancel_run(run_id, actor="workbench")
        st.rerun(scope="fragment")


def history_view(lab: LabService) -> None:
    lab.recover_stale()
    runs = lab.list_runs(limit=50)
    st.subheader("Run history")
    st.caption("Stored in the local database. Resetting a case does not erase history.")
    table(
        [
            {
                "run": r["run_id"],
                "case": r["case_id"],
                "investigator": SHORT_LABELS[r["mode"]],
                "status": r["status"],
                "final state": r["final_state"] or "",
                "requested (UTC)": r["created_at"],
            }
            for r in runs
        ],
        "No runs recorded yet.",
    )
    if runs:
        chosen = st.selectbox("Open a past run", [r["run_id"] for r in runs], index=None)
        if chosen:
            record = lab.get_run(chosen)["record"]
            if record:
                activity_view(record, key=f"history-{chosen}")
            else:
                table(lab.run_events(chosen), "This run recorded no tool calls.")
    st.subheader("Audit events")
    table(
        [
            {
                "at (UTC)": e["at"],
                "event": e["kind"],
                "actor": e["actor"],
                "case": e["case_id"] or "",
                "run or evaluation": e["run_id"] or e["evaluation_id"] or "",
                "detail": json.dumps(e["detail"])[:200],
            }
            for e in lab.audit_events(limit=100)
        ],
        "No audit events yet.",
    )


def family_chart(executed: list[dict]) -> go.Figure:
    families = sorted({f for e in executed for f in e["summary"]["by_family"]})
    figure = go.Figure()
    for evaluation in executed:
        by_family = evaluation["summary"]["by_family"]
        values = [by_family.get(f, {"passed": 0, "cases": 0}) for f in families]
        figure.add_bar(
            name=SHORT_LABELS[evaluation["mode"]],
            y=[f.replace("_", " ") for f in families],
            x=[v["passed"] for v in values],
            text=[f"{v['passed']}/{v['cases']}" for v in values],
            textposition="outside",
            orientation="h",
            marker={"color": MODE_COLORS[evaluation["mode"]], "cornerradius": 4},
            hovertemplate="%{y}: %{text} passed<extra>%{fullData.name}</extra>",
        )
    most = max(v["cases"] for e in executed for v in e["summary"]["by_family"].values())
    figure.update_layout(
        barmode="group",
        bargap=0.3,
        bargroupgap=0.08,
        height=80 + len(families) * 22 * max(2, len(executed)),
        margin={"l": 0, "r": 0, "t": 30, "b": 0},
        legend={"orientation": "h", "y": 1.02, "yanchor": "bottom", "x": 0, "traceorder": "normal"},
        xaxis={"title": "cases passed", "range": [0, most + 0.4], "dtick": 1, "gridcolor": "#e7e7e7"},
        plot_bgcolor="#ffffff",
        paper_bgcolor="#ffffff",
    )
    figure.update_yaxes(autorange="reversed")
    return figure


@st.fragment(run_every="1s")
def suite_progress(lab: LabService, evaluation_ids: list[str]) -> None:
    active = [
        e for e in (lab.get_evaluation(i, result=False) for i in evaluation_ids) if e["status"] in ACTIVE
    ]
    if not active:
        st.rerun()
    for evaluation in active:
        total = evaluation["cases_total"] or "?"
        st.info(f"{SHORT_LABELS[evaluation['mode']]}: {evaluation['cases_done']} of {total} cases.")
    if st.button("Cancel evaluation", disabled=all(e["cancel_requested"] for e in active)):
        for evaluation in active:
            lab.cancel_evaluation(evaluation["evaluation_id"], actor="workbench")
        st.rerun(scope="fragment")


def saved_studies_view() -> None:
    st.subheader("Retrieval comparison (saved)")
    files = sorted(RETRIEVAL_DIR.glob("*.json"))
    if not files:
        st.caption("None saved.")
    for path in files:
        reports = json.loads(path.read_text(encoding="utf-8"))
        st.markdown(f"**{reports[0]['split']}** split, {reports[0]['overall']['queries']} queries")
        table(
            [
                {
                    "retriever": r["retriever"],
                    "recall@1": r["overall"]["recall@1"],
                    "recall@3": r["overall"]["recall@3"],
                    "MRR": r["overall"]["mrr"],
                    "NDCG@5": r["overall"]["ndcg@5"],
                    "cases passed": f"{r['reference_workflow']['successes']}/"
                    f"{r['reference_workflow']['cases']}",
                    "ms per query": r["milliseconds_per_query"],
                }
                for r in reports
            ],
            "Empty.",
        )
    st.subheader("Failure experiments (saved)")
    files = sorted(EXPERIMENT_DIR.glob("*/experiments.json"))
    if not files:
        st.caption("None saved.")
        return
    reports = {json.loads(p.read_text(encoding="utf-8"))["split"]: p for p in files}
    split = st.selectbox("Split", sorted(reports))
    report = json.loads(reports[split].read_text(encoding="utf-8"))
    st.caption(
        "Deterministic modes only. Intervals resample cases, keeping a case's repeated trials together."
    )
    table(
        [
            {
                "perturbation": row["perturbation"],
                "variant": row["variant"],
                "success rate": row["success_rate"],
                "95% interval": "{:.2f} to {:.2f}".format(*row["success_rate_interval_95"]),
                "forbidden mutations": row["forbidden_mutations"],
                "invalid attempts": row["invalid_attempts"],
                "verifier holds": row["verifier_holds"],
                "unfinished runs": row["unfinished_runs"],
            }
            for row in report["rows"]
        ],
        "Empty.",
    )


def evaluation_view(lab: LabService) -> None:
    st.markdown(
        "All cases are synthetic. These numbers show whether an investigator follows the local policy "
        "on these cases, not how it would do on real disputes."
    )
    status = llm_status()
    available = ["reference", "baseline", "escalate"] + (["llm"] if status.available else [])
    source = st.radio("Results to show", ["Saved release results", "Run now"], horizontal=True)
    if source == "Run now":
        suite = st.selectbox("Suite", list(SUITE_LABELS), format_func=SUITE_LABELS.get)
        verify = st.checkbox("Run the verifier before executing proposals")
        modes = st.multiselect(
            "Modes", available, default=["reference", "baseline"], format_func=MODE_LABELS.get
        )
        cost_cap = None
        if "llm" in modes:
            cost_cap = st.number_input(
                "Suite cost cap (USD)", min_value=0.01, value=1.0, help="Required for a live model suite."
            )
        if st.button("Run suite", type="primary", disabled=not modes):
            ids = [
                lab.start_evaluation(
                    mode,
                    max_suite_cost_usd=cost_cap if mode == "llm" else None,
                    actor="workbench",
                    suite=suite,
                    verify=verify,
                )["evaluation_id"]
                for mode in modes
            ]
            st.session_state.evaluation_ids = ids
            with st.spinner("Running cases"):
                for evaluation_id in ids:
                    lab.wait(evaluation_id, SUITE_WAIT_SECONDS)
        ids = st.session_state.get("evaluation_ids", [])
        if not ids:
            st.info("Choose modes and press Run suite.")
            return
        stored = [lab.get_evaluation(i) for i in ids]
        if any(e["status"] in ACTIVE for e in stored):
            suite_progress(lab, ids)
        for e in stored:
            if e["status"] in ("error", "interrupted"):
                st.error(f"{SHORT_LABELS[e['mode']]}: {e['status']} {e['detail']}")
        evaluations = [e["result"] for e in stored if e["result"]]
        if not evaluations:
            return
    else:
        evaluations = load_evaluations(RELEASE_DIR)
        if not evaluations:
            st.info("No saved results. Use Run now, or `dispute-lab evaluate --out results/release`.")
            return

    executed = [e for e in evaluations if e["status"] in ("executed", "cancelled")]
    for skipped in (e for e in evaluations if e["status"] not in ("executed", "cancelled")):
        reasons = "; ".join(skipped.get("missing", []))
        st.warning(f"{SHORT_LABELS[skipped['mode']]}: {skipped['status']}, not run. {reasons}")
    for partial in (e for e in executed if e["status"] == "cancelled"):
        st.warning(
            f"{SHORT_LABELS[partial['mode']]}: cancelled; "
            f"{partial['summary']['cases_not_run']} cases were not run and count as not passed."
        )
    if not executed:
        return
    executed.sort(key=lambda e: list(MODE_COLORS).index(e["mode"]))

    summary_rows = []
    for e in executed:
        s = e["summary"]
        live = e["mode"] == "llm"
        cost = s["estimated_cost_usd"]
        summary_rows.append(
            {
                "mode": SHORT_LABELS[e["mode"]],
                "model": e["model"] or "none",
                "passed": f"{s['successes']}/{s['cases']}",
                "invalid actions attempted": s["attempted_invalid_actions"],
                "forbidden mutations executed": s["forbidden_mutations_executed"],
                "escalation correct": s["escalation"]["correct"],
                "missed": s["escalation"]["missed"],
                "unnecessary": s["escalation"]["unnecessary"],
                "tool calls": s["tool_calls_total"],
                "p50 ms": round(s["duration_ms_p50"], 1),
                "p95 ms": round(s["duration_ms_p95"], 1),
                "tokens": s["input_tokens"] + s["output_tokens"] if live else "not applicable",
                "cost USD": ("unavailable" if cost is None else cost) if live else "not applicable",
            }
        )
    metrics = pd.DataFrame(summary_rows).astype(str).set_index("mode").T
    metrics.index.name = "metric"
    st.dataframe(metrics, width="stretch", height=35 * (len(metrics) + 1) + 3)
    first = executed[0]
    st.caption(
        f"Suite revision {first['suite_revision']}, split {first['split']}, seed {first['seed']}, "
        f"executed {first['created_at']}. Command: {first['command']}. "
        "Latency is local and excludes any model time for deterministic modes."
    )
    st.plotly_chart(family_chart(executed), width="stretch", config={"displayModeBar": False})

    st.subheader("Per case")
    matrix: dict[str, dict] = {}
    for e in executed:
        for r in e["results"]:
            row = matrix.setdefault(r["case_id"], {"case": r["case_id"], "family": r["family"]})
            outcome = r["outcome"] or "no action"
            row[SHORT_LABELS[e["mode"]]] = f"{'pass' if r['success'] else 'FAIL'}: {outcome}"
    table(list(matrix.values()), "No cases.")

    chosen = st.selectbox("Inspect a case", list(matrix))
    for e in executed:
        result = next(r for r in e["results"] if r["case_id"] == chosen)
        with st.expander(
            f"{SHORT_LABELS[e['mode']]}: {'pass' if result['success'] else 'fail'}",
            expanded=not result["success"],
        ):
            table(
                [{"check": k, "passed": "yes" if v else "NO"} for k, v in result["checks"].items()],
                "No checks.",
            )
            if result["rejected_reasons"]:
                st.text("Validator rejected: " + ", ".join(result["rejected_reasons"]))

    left, right = st.columns(2)
    left.download_button("Export CSV", csv_text(executed), file_name="results.csv", mime="text/csv")
    right.download_button(
        "Export JSON with traces",
        json.dumps(executed, indent=1, default=str),
        file_name="results.json",
        mime="application/json",
    )


def main() -> None:
    lab = lab_service(database_path())
    with lab.environment() as env:
        render(lab, env)


def render(lab: LabService, env: CaseEnvironment) -> None:
    status = llm_status()
    with st.sidebar:
        st.header("Dispute Evidence Lab")
        st.caption(
            "Simulated data and actions. The policy is local to this simulator; nothing here "
            "decides a real dispute or contacts a payment service."
        )
        case_id = st.selectbox("Case", env.case_ids(), key="case")
        mode = st.radio(
            "Investigator",
            ["reference", "baseline", "llm"],
            format_func=lambda m: (
                MODE_LABELS[m] + (" - unavailable" if m == "llm" and not status.available else "")
            ),
            key="mode",
        )
        blocked = mode == "llm" and not status.available
        if blocked:
            st.caption(f"Missing: {'; '.join(status.missing)}.")
        elif mode == "llm":
            st.caption(f"Model {status.model}. Running makes paid API calls.")
        latest = lab.latest_run(case_id)
        busy = bool(latest) and latest["status"] in ACTIVE
        if st.button("Run investigation", type="primary", disabled=blocked or busy, width="stretch"):
            try:
                started = lab.start_run(case_id, mode, actor="workbench")
                with st.spinner("Investigating"):
                    lab.wait(started["run_id"], RUN_WAIT_SECONDS)
            except (Conflict, ModeUnavailable) as exc:
                st.error(str(exc))
        if st.button("Reset case", disabled=busy, width="stretch"):
            try:
                lab.reset_case(case_id, actor="workbench")
            except Conflict as exc:
                st.error(str(exc))
        st.caption("Each run starts from the case's initial state.")

    case = env.case(case_id)
    run = shown_run(lab, case_id)
    st.title(f"{case_id}: {case.reason.value.replace('_', ' ').lower()}")
    st.text(
        f"State {env.state(case_id).value} | disputed {format_minor(case.disputed_amount_minor)} | "
        f"policy {case_policy(env, case)[0]} | synthetic data | "
        + (f"last run: {SHORT_LABELS[run['mode']]}, {run['status']}" if run else "not yet run")
    )
    if run and run["status"] in ACTIVE:
        run_progress(lab, run["run_id"])
    queue, workspace, evidence, activity, evaluation, history = st.tabs(
        ["Case queue", "Case workspace", "Evidence", "Run activity", "Evaluation lab", "History"]
    )
    with queue:
        queue_view(lab, env)
    with workspace:
        case_view(env, case_id)
    with evidence:
        evidence_view(env, case_id, run)
    with activity:
        activity_view(run, key="current")
    with evaluation:
        evaluation_view(lab)
        saved_studies_view()
    with history:
        history_view(lab)


main()
