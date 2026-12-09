import argparse
import json
import os
import sys
import time
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import Callable

from dotenv import load_dotenv

from eval.benchmark.call_cache import CallCache
from eval.llm_benchmark import provenance
from eval.review_harness.eval_gate import compare_to_baseline, format_gate_report, write_baseline
from eval.review_harness.case_builder import FIXTURE_REPO, REVIEW_CASES, load_review_cases
from eval.review_harness.postgres_index_fixture import PostgresIndexFixture
from eval.review_harness.recorded_client import RecordedGroq
from eval.review_harness.review_report import format_review_markdown, summarize_review_records
from eval.review_harness.review_scoring import failed_review, score_review
from review.agents.agent_runner import (
    agent_model,
    agent_max_output_tokens,
    agent_token_budget,
    build_groq_client,
    fallback_agent_model,
)
from review.agents.logic import agent as logic_agent
from review.agents.quality import agent as quality_agent
from review.agents.security import agent as security_agent
from review.context.context_builder import max_context_chars
from review.diff.diff_budget import fit_diff, max_diff_chars
from review.observability.review_tracing import (
    ReviewTrace,
    flush_tracing,
    is_tracing_configured,
    record_trace_scores,
    review_trace,
    tracing_client,
)
from review.pipeline.graph import REVIEW_AGENTS, ReviewAgentsUnavailable, build_graph
from review.pipeline.state import ReviewRuntimeContext, initial_state
from tools.github_tools import changed_files_in_diff


EVAL_DIR = Path(__file__).parent
DEFAULT_RESULTS_DIR = EVAL_DIR / "results"
DEFAULT_CACHE_PATH = EVAL_DIR / "cache" / "review_eval_calls.jsonl"
FIXTURE_REPO_NAME = "eval/review-fixture"


# The agents look their client up at call time, so the eval swaps in the recording one without touching review/.
def use_client(client: RecordedGroq) -> None:
    for module in (security_agent, logic_agent, quality_agent):
        module._build_groq_client = lambda: client


def trace_scores(records: list[dict]) -> dict[str, float]:
    scores = {}
    for record in records:
        agent = record["agent"]
        score = record.get("score")
        if score is not None:
            scores[f"review_eval_{agent}_quality"] = float(score)

        required = record.get("required", 0)
        if required:
            scores[f"review_eval_{agent}_case_recall"] = record.get("tp", 0) / required
            scores[f"review_eval_{agent}_case_strict_recall"] = record.get("tp_strict", 0) / required

        true_positives = record.get("tp", 0)
        false_alarms = record.get("noise", 0) + record.get("duplicates", 0) + record.get("forbidden", 0)
        if true_positives + false_alarms:
            scores[f"review_eval_{agent}_case_precision"] = true_positives / (true_positives + false_alarms)
        elif record.get("clean"):
            scores[f"review_eval_{agent}_case_precision"] = 1.0

        if "clean_strict_pass" in record:
            scores[f"review_eval_{agent}_clean_strict_pass"] = float(record["clean_strict_pass"])
    return scores


def run_case(compiled_graph, case: dict, run: int, label: str, trace: ReviewTrace | None = None) -> list[dict]:
    diff, over_budget = fit_diff(case["diff_text"], max_diff_chars())
    state = initial_state(0, FIXTURE_REPO_NAME, diff, changed_files_in_diff(diff), over_budget)
    runtime_context = ReviewRuntimeContext(trace_context=trace.context if trace else None)
    started = time.monotonic()
    try:
        final_state = compiled_graph.invoke(state, context=runtime_context)
    except ReviewAgentsUnavailable as exc:
        records = failed_review(case, run, label, str(exc))
        if trace:
            trace.record_outcome({"failed_agents": list(REVIEW_AGENTS)}, "evaluation_error")
            record_trace_scores(trace.context["trace_id"], trace_scores(records))
        return records

    records = score_review(case, final_state, run, label, time.monotonic() - started)
    if trace:
        trace.record_outcome(final_state, "evaluated")
        record_trace_scores(trace.context["trace_id"], trace_scores(records))
    return records


# Every case through the production graph, run after run; a spent daily quota stops it with what is done saved.
# live_client=None replays recorded calls only (--offline).
def run_eval(cases: list[dict], runs: int, label: str, cache: CallCache,
             live_client: Callable[[], object] | None, include_context: bool = True,
             langfuse_enabled: bool = False) -> tuple[list[dict], dict]:
    with PostgresIndexFixture() as index_fixture:
        code_index = index_fixture.index_repository(FIXTURE_REPO)
        return _run_eval_with_index(cases, runs, label, cache, live_client, include_context, code_index,
                                    langfuse_enabled)


def _run_eval_with_index(cases: list[dict], runs: int, label: str, cache: CallCache,
                         live_client: Callable[[], object] | None, include_context: bool,
                         code_index: object, langfuse_enabled: bool = False) -> tuple[list[dict], dict]:
    compiled_graph = build_graph(code_index, str(FIXTURE_REPO), include_context)
    modules = (security_agent, logic_agent, quality_agent)
    original_builders = {module: module._build_groq_client for module in modules}
    try:
        records, totals, stopped = [], {"recorded_calls": 0, "live_calls": 0}, None
        for run in range(1, runs + 1):
            client = RecordedGroq(cache, run, live_client)
            use_client(client)
            for case in cases:
                print(f"run {run}/{runs} {case['id']}...", flush=True)
                missing_before = client.missing_calls
                trace_context_manager = (
                    review_trace(
                        FIXTURE_REPO_NAME,
                        run,
                        None,
                        f"review-eval:{label}:{run}:{case['id']}",
                        trace_name=f"review eval {case['id']}",
                        session_id=f"review-eval:{label}:run-{run}",
                        trace_input={"case_id": case["id"], "run": run, "label": label},
                        metadata={"evaluation": "review_eval", "case_id": case["id"], "run": run, "label": label},
                    )
                    if langfuse_enabled else nullcontext(None)
                )
                with trace_context_manager as trace:
                    case_records = run_case(compiled_graph, case, run, label, trace)
                # An unrecorded call in --offline mode means the requests changed: the case cannot be replayed, not a regression.
                stale = client.missing_calls > missing_before
                records += [{**record, "stale": stale} for record in case_records]
                if client.exhausted_models:
                    stopped = f"daily quota spent for {', '.join(sorted(client.exhausted_models))} at run {run}, case {case['id']}"
                    break
            totals["recorded_calls"] += client.recorded_calls
            totals["live_calls"] += client.live_calls
            if stopped:
                break
        return records, {**totals, "stopped": stopped}
    finally:
        for module, builder in original_builders.items():
            module._build_groq_client = builder


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run whole reviews (agents with tools + synthesizer) on the golden PRs.")
    parser.add_argument("--label", default="tools", help="name of this configuration in the report")
    parser.add_argument("--mode", choices=["tools"], default="tools", help="tools: the diff plus the agents' tools (today's production)")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--only", help="comma-separated case ids")
    parser.add_argument("--offline", action="store_true", help="replay recorded calls only; an unrecorded call fails its agent")
    parser.add_argument("--langfuse", action="store_true", help="send each case trace and its scores to Langfuse")
    parser.add_argument("--no-context", action="store_true", help="run the complete review pipeline without prepared repository context")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE_PATH)
    parser.add_argument("--results-dir", type=Path, default=DEFAULT_RESULTS_DIR)
    parser.add_argument("--baseline", type=Path, help="compare with this baseline; exit 1 if any case got worse (the CI gate)")
    parser.add_argument("--write-baseline", type=Path, help="save this run's outcomes as the new baseline")
    return parser.parse_args()


def evaluation_budgets() -> dict[str, int]:
    return {
        "output_token_cap": agent_max_output_tokens(),
        "context_char_cap": max_context_chars(),
        "diff_char_cap": max_diff_chars(),
        "agent_token_budget": agent_token_budget(),
    }


def configure_langfuse_for_eval(enabled: bool) -> None:
    if not enabled:
        return
    os.environ["LANGFUSE_TRACING_ENABLED"] = "true"
    if not is_tracing_configured():
        raise SystemExit("--langfuse requires LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY in .env")
    if tracing_client() is None:
        raise SystemExit("Langfuse client could not start; check the SDK installation and LANGFUSE_BASE_URL")


def main() -> None:
    load_dotenv()
    arguments = _parse_args()
    configure_langfuse_for_eval(arguments.langfuse)
    cases = load_review_cases()
    if arguments.only:
        wanted = set(arguments.only.split(","))
        cases = [case for case in cases if case["id"] in wanted]
    try:
        records, totals = run_eval(cases, arguments.runs, arguments.label, CallCache(arguments.cache),
                                   None if arguments.offline else build_groq_client,
                                   include_context=not arguments.no_context,
                                   langfuse_enabled=arguments.langfuse)
    finally:
        if arguments.langfuse:
            flush_tracing()

    settings = {
        "label": arguments.label, "mode": arguments.mode, "runs": arguments.runs, "cases": len(cases),
        "context": "none" if arguments.no_context else "structural",
        "models": {agent: agent_model(agent) for agent in REVIEW_AGENTS}, "fallback_model": fallback_agent_model(),
        **evaluation_budgets(), **totals, **provenance(REVIEW_CASES),
    }
    arguments.results_dir.mkdir(parents=True, exist_ok=True)
    stem = arguments.results_dir / f"review_eval_{datetime.now():%Y%m%d_%H%M%S}"
    summary = summarize_review_records(records)
    stem.with_suffix(".json").write_text(json.dumps({"settings": settings, "summary": summary, "records": records}, indent=2),
                                         encoding="utf-8")
    markdown = format_review_markdown(records, settings)
    stem.with_suffix(".md").write_text(markdown, encoding="utf-8")
    print(markdown)
    print(f"Saved {stem}.json and .md")
    if arguments.write_baseline:
        write_baseline(arguments.write_baseline, records, settings)
        print(f"Baseline written to {arguments.write_baseline}")
    if arguments.baseline:
        sys.exit(run_gate(json.loads(arguments.baseline.read_text(encoding="utf-8")), records))


# Prints the gate report; 1 on a regression, or when no gated case could be replayed (a gate that checks nothing must not pass).
def run_gate(baseline: dict, records: list[dict]) -> int:
    result = compare_to_baseline(baseline, records)
    print(format_gate_report(result))
    compared = len(baseline["outcomes"]) - len(result["stale"])
    if not compared:
        print("No baseline case could be replayed: re-record the calls with a live run.")
    return 1 if result["regressions"] or not compared else 0


if __name__ == "__main__":
    main()
