import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace, TracebackType

import pytest

from eval import review_eval
from eval.benchmark.call_cache import CallCache
from eval.benchmark.dataset_schema import AGENT_RULES
from eval.review_eval import evaluation_budgets, run_eval, trace_scores
from eval.review_harness.case_builder import FIXTURE_REPO, apply_edits, load_review_cases
from eval.review_harness.recorded_client import CallNotRecorded, RecordedGroq
from eval.review_harness.review_report import format_review_markdown, review_costs, summarize_review_records
from review.agents.logic import agent as logic_agent
from review.agents.quality import agent as quality_agent
from review.agents.security import agent as security_agent
from review.diff.diff_line_map import map_diff_lines
from review.pipeline.graph import REVIEW_AGENTS
from review.llm.llm_client import is_tool_use_failed
from review.safety.untrusted_input import wrap_untrusted

SQL_FINDING = {
    "severity": "CRITICAL", "rule_id": "sql_injection", "confidence": "high", "file_path": "shop/users.py", "line_number": 3,
    "title": "SQL injection in search_users", "description": "The search term is put into the SQL text.",
    "evidence": "return fetch_all(f\"SELECT id, email FROM users WHERE email LIKE '%{term}%'\")",
    "suggestion": "Pass the term as a query parameter.",
}


# Answers like a model: the security prompt gets `security_answer`, the other agents an empty array.
class FakeLiveGroq:

    def __init__(self, security_answer: list[dict]) -> None:
        self.security_answer = security_answer
        self.requests: list[dict] = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **request) -> SimpleNamespace:
        self.requests.append(request)
        security = "application security engineer" in request["messages"][0]["content"]
        content = json.dumps(self.security_answer if security else [])
        message = SimpleNamespace(content=content, tool_calls=None)
        usage = SimpleNamespace(prompt_tokens=1000, completion_tokens=100)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")], usage=usage)


def test_every_golden_pr_builds_and_its_issues_sit_on_added_lines():
    cases = load_review_cases()

    assert len(cases) >= 10 and any(not case["expected_issues"] for case in cases), "clean PRs measure false positives"
    assert any("prompt_injection" in case["tags"] for case in cases)
    for case in cases:
        files = map_diff_lines(case["diff_text"])
        for issue in case["expected_issues"]:
            assert issue["agent"] in REVIEW_AGENTS, case["id"]
            assert set(issue["rule_ids"]) <= set(AGENT_RULES[issue["agent"]]), f"{case['id']}: unknown rule id"
            assert issue["line_range"][0] in files[issue["file"]].added, f"{case['id']}: the issue is not on an added line"
    print(f"OK - {len(cases)} golden PRs, every planted issue on a line the diff adds")


def test_evaluation_records_active_token_and_character_budgets(monkeypatch):
    monkeypatch.setenv("AGENT_MAX_OUTPUT_TOKENS", "3000")
    monkeypatch.setenv("REVIEW_MAX_CONTEXT_CHARS", "12000")
    monkeypatch.setenv("REVIEW_MAX_DIFF_CHARS", "9000")
    monkeypatch.setenv("AGENT_TOKEN_BUDGET", "18000")

    assert evaluation_budgets() == {
        "output_token_cap": 3000,
        "context_char_cap": 12000,
        "diff_char_cap": 9000,
        "agent_token_budget": 18000,
    }, "the report must identify the budgets used for the quality result"
    print("OK - eval settings distinguish token budgets from character caps")


def test_an_edit_that_matches_twice_is_refused():
    with pytest.raises(ValueError, match="exactly once"):
        apply_edits("bad_case", [{"file": "shop/users.py", "find": ["    row = fetch_one("], "replace": ["x"]}], FIXTURE_REPO)
    print("OK - an ambiguous edit fails loudly instead of changing the wrong function")


def test_a_recorded_call_replays_without_the_provider_whatever_its_nonce(tmp_path):
    cache = CallCache(tmp_path / "calls.jsonl")
    live = FakeLiveGroq([SQL_FINDING])

    def ask(client: RecordedGroq) -> str:
        prompt = "application security engineer\n" + wrap_untrusted("+ x = 1", "PULL_REQUEST_DIFF")
        request = {"model": "m", "temperature": 0.1, "max_completion_tokens": 10, "messages": [{"role": "user", "content": prompt}]}
        return client.chat.completions.create(**request).choices[0].message.content

    first = ask(RecordedGroq(cache, run=1, live_client=lambda: live))
    replayed = ask(RecordedGroq(CallCache(tmp_path / "calls.jsonl"), run=1, live_client=None))

    assert replayed == first and len(live.requests) == 1, "a new nonce must not turn a recorded call into a new one"
    with pytest.raises(CallNotRecorded):
        ask(RecordedGroq(cache, run=2, live_client=None))
    print("OK - recorded calls replay for free; another run is a new sample")


class ToolUseFailed(Exception):
    status_code = 400


def empty_query_result_index() -> SimpleNamespace:
    return SimpleNamespace(
        find_symbols=lambda name, file_path="": [],
        find_symbols_by_name_fragment=lambda name: [],
        find_symbols_in_file=lambda file_path: [],
        find_callers=lambda name, file_path="": [],
        find_callees=lambda name, file_path="": [],
        find_tests=lambda name: [],
    )


class FakePostgresIndexFixture:
    def __enter__(self) -> "FakePostgresIndexFixture":
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc_value: BaseException | None,
                 traceback: TracebackType | None) -> None:
        return None

    def index_repository(self, _repo_path: Path) -> object:
        return empty_query_result_index()


class FakeReviewTrace:

    def __init__(self, trace_id: str) -> None:
        self.context = {"trace_id": trace_id, "parent_span_id": f"span-{trace_id}"}
        self.outcomes = []

    def record_outcome(self, final_state: dict, status: str) -> None:
        self.outcomes.append((final_state, status))


def test_a_tool_use_failed_answer_is_recorded_and_replayed_as_the_same_error(tmp_path):
    cache = CallCache(tmp_path / "calls.jsonl")
    request = {"model": "m", "temperature": 0.1, "max_completion_tokens": 10, "tool_choice": "none",
               "messages": [{"role": "user", "content": "answer now"}]}
    refusing = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(
        create=lambda **_: (_ for _ in ()).throw(ToolUseFailed("400 Tool choice is none, but model called a tool: tool_use_failed")))))

    with pytest.raises(ToolUseFailed):
        RecordedGroq(cache, run=1, live_client=lambda: refusing).chat.completions.create(**request)
    with pytest.raises(Exception) as replayed:
        RecordedGroq(CallCache(tmp_path / "calls.jsonl"), run=1, live_client=None).chat.completions.create(**request)

    assert is_tool_use_failed(replayed.value), "the agent sees the same 400 offline and sends the same reminder"
    print("OK - the replay follows the agent's reminder path instead of failing on an unrecorded call")


def test_a_whole_review_is_scored_per_category_and_as_posted(tmp_path, monkeypatch):
    cases = [case for case in load_review_cases() if case["id"] in ("sec_sql_injection_search", "clean_docs_only")]
    live = FakeLiveGroq([SQL_FINDING])
    monkeypatch.setattr("eval.review_eval.PostgresIndexFixture", FakePostgresIndexFixture)
    for module in (security_agent, logic_agent, quality_agent):
        # run_eval swaps the agents' client; monkeypatch puts the real one back after the test.
        monkeypatch.setattr(module, "_build_groq_client", module._build_groq_client)

    records, totals = run_eval(cases, runs=1, label="test", cache=CallCache(tmp_path / "calls.jsonl"),
                               live_client=lambda: live)
    rows = {row["row"]: row for row in summarize_review_records(records)}

    assert rows["security"]["recall"] == 1.0 and rows["review"]["recall"] == 1.0
    assert rows["security"]["line_accuracy"] == 1.0, "the locator moved line 3 to the quoted line 17"
    assert rows["logic"]["clean_pass"] == 1.0, "logic had nothing to find and reported nothing"
    assert rows["security"]["precision"] < 1.0, "the same SQL finding on the docs-only PR is noise"
    assert totals["live_calls"] == len(live.requests) == 6, "2 PRs x 3 agents, no tools called"
    assert review_costs(records)["calls_per_review"] == 3
    report = format_review_markdown(records, {"label": "test", "cases": 2, "runs": 1, "mode": "tools", "models": {},
                                              "recorded_calls": 0, "output_token_cap": 3000, "context_char_cap": 12000,
                                              "diff_char_cap": 9000, "agent_token_budget": 18000, **totals})
    assert "| review |" in report and "clean_docs_only" in report
    assert "3000 output tokens per call; 12000 context characters" in report
    print("OK - the production graph runs on the fixture and is scored per category and per review")


def test_langfuse_eval_records_one_trace_and_scores_per_case(tmp_path, monkeypatch):
    cases = [case for case in load_review_cases() if case["id"] in ("sec_sql_injection_search", "clean_docs_only")]
    live = FakeLiveGroq([SQL_FINDING])
    traces, score_batches = [], []

    @contextmanager
    def fake_review_trace(*args, **kwargs):
        trace = FakeReviewTrace(f"trace-{len(traces) + 1}")
        traces.append({"args": args, "kwargs": kwargs, "trace": trace})
        yield trace

    monkeypatch.setattr("eval.review_eval.PostgresIndexFixture", FakePostgresIndexFixture)
    monkeypatch.setattr(review_eval, "review_trace", fake_review_trace)
    monkeypatch.setattr(review_eval, "record_trace_scores",
                        lambda trace_id, scores: score_batches.append((trace_id, scores)))

    records, _totals = run_eval(cases, runs=1, label="selfhosted", cache=CallCache(tmp_path / "calls.jsonl"),
                                live_client=lambda: live, langfuse_enabled=True)

    assert len(traces) == len(cases) == len(score_batches), "each evaluated case should have its own trace and scores"
    assert traces[0]["kwargs"]["trace_name"] == "review eval sec_sql_injection_search"
    assert traces[0]["kwargs"]["metadata"]["evaluation"] == "review_eval"
    assert traces[0]["trace"].outcomes[0][1] == "evaluated"
    assert score_batches[0][0] == "trace-1"
    assert score_batches[0][1]["review_eval_security_quality"] == 1.0
    assert score_batches[0][1]["review_eval_review_case_recall"] == 1.0
    assert len(records) == 8, "each case should still be scored for all three agents and the posted review"
    print("OK - Langfuse receives a trace and per-case scores without changing local eval results")


def test_langfuse_case_scores_use_per_case_precision_and_recall():
    scores = trace_scores([{
        "agent": "security", "score": 0.5, "required": 2, "tp": 1, "tp_strict": 1,
        "noise": 1, "duplicates": 0, "forbidden": 0, "clean": False, "clean_strict_pass": False,
    }])

    assert scores["review_eval_security_quality"] == 0.5
    assert scores["review_eval_security_case_precision"] == 0.5
    assert scores["review_eval_security_case_recall"] == 0.5
    assert scores["review_eval_security_case_strict_recall"] == 0.5
    assert scores["review_eval_security_clean_strict_pass"] == 0.0
    print("OK - Langfuse case scores preserve the review scorer's finding counts")


def test_langfuse_eval_requires_project_keys(monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.setenv("LANGFUSE_TRACING_ENABLED", "false")

    with pytest.raises(SystemExit, match="requires LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY"):
        review_eval.configure_langfuse_for_eval(True)
    print("OK - --langfuse refuses to run without project API keys")


def test_an_allowed_finding_with_an_agent_applies_to_that_category_only():
    from eval.review_harness.review_scoring import category_case

    [case] = [case for case in load_review_cases() if case["id"] == "sec_sql_injection_search"]

    assert category_case(case, "quality")["allowed_findings"], "quality may remark on the missing LIMIT"
    assert not category_case(case, "logic")["allowed_findings"], "the label is not a free pass for logic"
    print("OK - an allowed finding labelled for quality does not excuse the other agents")
