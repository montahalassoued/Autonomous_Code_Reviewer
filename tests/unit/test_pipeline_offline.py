from types import SimpleNamespace

import pytest

from code_index.code_indexer import build_index
from code_index.postgres_context import InMemoryCodeIndex
from review.pipeline.graph import REVIEW_AGENTS, ReviewAgentsUnavailable, build_graph


AUTH_PATH = "auth/service.py"
AUTH_SOURCE = '''class AuthService:
    def __init__(self, db):
        self.db = db

    def login(self, username, password):
        user = self.db.find(username)
        if user and verify_password(password, user.password_hash):
            return create_session(user)
        return None


def verify_password(password, hashed):
    return bcrypt.checkpw(password.encode(), hashed.encode())


def create_session(user):
    return {"user_id": user.id}
'''

PR_DIFF = """diff --git a/auth/service.py b/auth/service.py
--- a/auth/service.py
+++ b/auth/service.py
@@ -12,2 +12,4 @@
 def verify_password(password, hashed):
+    if not hashed:
+        return False
"""

CLEAN_AGENT_REPLY = "[]"
FINDING_REPLY = (
    '[{"severity": "HIGH", "file_path": "auth/service.py", "line_number": 13, '
    '"title": "Empty hash accepted", "description": "d", "evidence": "e", "suggestion": "s"}]'
)
RECURSION_LIMIT = 15
FAKE_TOKENS_IN, FAKE_TOKENS_OUT = 5_000, 700


# Stand-in for a Groq client: records each request and replies with `content`.
class FakeLLM:

    def __init__(self, role: str, calls: list, content: str | None) -> None:
        self.role, self.calls, self.content = role, calls, content
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    def _create(self, **request) -> SimpleNamespace:
        self.calls.append((self.role, request))
        message = SimpleNamespace(content=self.content, tool_calls=None)
        usage = SimpleNamespace(prompt_tokens=FAKE_TOKENS_IN, completion_tokens=FAKE_TOKENS_OUT)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)


# Fakes every agent's Groq client; returns the recorded (role, request) calls.
def install_fakes(monkeypatch, content: str | None) -> list:
    calls: list = []
    for agent in REVIEW_AGENTS:
        monkeypatch.setattr(
            f"review.agents.{agent}.agent._build_groq_client",
            lambda role=agent: FakeLLM(role, calls, content),
        )
    return calls


# Builds the same initial ReviewState app/worker.py passes to the graph.
def build_state() -> dict:
    return {
        "pr_number": 7,
        "repo_full_name": "test-owner/test-repo",
        "pr_diff": PR_DIFF,
        "changed_files": [],
        "review_context": "",
        "findings": [],
        "failed_agents": [],
        "final_review_markdown": "",
    }


# Compiles the real graph over an offline call graph and runs one review.
def run_review(repo_path: str | None = None, include_context: bool = True) -> dict:
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        target = __import__("pathlib").Path(directory) / AUTH_PATH
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(AUTH_SOURCE, encoding="utf-8")
        code_index = InMemoryCodeIndex(build_index(directory))
        compiled = build_graph(code_index, repo_path, include_context)
    return compiled.invoke(build_state(), config={"recursion_limit": RECURSION_LIMIT})


def roles_of(calls: list) -> list[str]:
    return [role for role, _request in calls]


def test_clean_pr_terminates_and_calls_each_agent_once(monkeypatch):
    calls = install_fakes(monkeypatch, CLEAN_AGENT_REPLY)

    final_state = run_review()
    roles = roles_of(calls)

    assert sorted(roles) == sorted(REVIEW_AGENTS), f"each agent runs exactly once and nothing else calls Groq: {roles}"
    assert final_state["findings"] == []
    assert "No issues found" in final_state["final_review_markdown"], "a clean PR must still produce a review comment"
    print(f"OK - clean PR finished in one pass, LLM calls: {roles}")


def test_the_review_cost_adds_up_over_the_parallel_agents(monkeypatch):
    install_fakes(monkeypatch, CLEAN_AGENT_REPLY)

    final_state = run_review()

    agents = len(REVIEW_AGENTS)
    assert final_state["llm_calls"] == agents
    assert (final_state["tokens_in"], final_state["tokens_out"]) == (agents * FAKE_TOKENS_IN, agents * FAKE_TOKENS_OUT)
    print(f"OK - {agents} agents, one call each: the counters are summed, not overwritten")


def test_the_graph_delivers_structural_context_to_each_agent(monkeypatch):
    calls = install_fakes(monkeypatch, CLEAN_AGENT_REPLY)

    run_review()

    assert len(calls) == len(REVIEW_AGENTS)
    for role, request in calls:
        prompt = request["messages"][0]["content"]
        assert "Changed symbol: verify_password" in prompt
        assert role in REVIEW_AGENTS


def test_pr_with_findings_reaches_the_synthesizer(monkeypatch):
    install_fakes(monkeypatch, FINDING_REPLY)

    final_state = run_review()

    assert len(final_state["findings"]) == len(REVIEW_AGENTS), "one finding per agent, merged"
    assert "Empty hash accepted" in final_state["final_review_markdown"]
    print("OK - findings from all review agents merged and rendered once")


def test_agent_prompts_carry_the_diff_and_prepared_context(monkeypatch):
    calls = install_fakes(monkeypatch, CLEAN_AGENT_REPLY)

    run_review()

    for role, request in calls:
        prompt = request["messages"][0]["content"]
        assert "+    if not hashed:" in prompt, f"{role} did not get the diff"
        assert "Changed symbol: verify_password" in prompt, f"{role} did not get structural context"
    print("OK - every agent prompt has the diff and prepared structural context")


def test_no_context_control_delivers_the_diff_without_prepared_context(monkeypatch):
    calls = install_fakes(monkeypatch, CLEAN_AGENT_REPLY)

    run_review(include_context=False)

    for role, request in calls:
        prompt = request["messages"][0]["content"]
        assert "+    if not hashed:" in prompt, f"{role} did not get the diff"
        assert "Changed symbol: verify_password" not in prompt, f"{role} received prepared context"
    print("OK - no-context control preserves the diff and removes prepared context")


def test_agents_get_their_tools_through_the_graph(monkeypatch, tmp_path):
    calls = install_fakes(monkeypatch, CLEAN_AGENT_REPLY)

    run_review(repo_path=str(tmp_path))

    offered = {role: {tool["function"]["name"] for tool in request.get("tools", [])} for role, request in calls}
    assert "find_callers" in offered["logic"], "graph tools need the call graph passed to build_graph"
    assert "read_file" in offered["security"], "repo tools need the checkout passed to build_graph"
    print("OK - build_graph hands the checkout and the call graph to the agents' tools")


def test_no_answer_from_every_agent_retries_the_job_instead_of_posting_no_issues(monkeypatch):
    install_fakes(monkeypatch, None)

    with pytest.raises(ReviewAgentsUnavailable):
        run_review()
    print("OK - None content from every agent is never posted as a clean review")


def test_one_failing_agent_gives_a_partial_review(monkeypatch):
    install_fakes(monkeypatch, FINDING_REPLY)

    def groq_down():
        raise RuntimeError("Groq 503")

    monkeypatch.setattr("review.agents.logic.agent._build_groq_client", groq_down)

    final_state = run_review()

    assert final_state["failed_agents"] == ["logic"]
    assert len(final_state["findings"]) == len(REVIEW_AGENTS) - 1, "security and quality still report"
    assert "Partial review" in final_state["final_review_markdown"] and "Logic" in final_state["final_review_markdown"]
    print("OK - a failing agent costs its category, not the review")


def test_a_failed_agent_still_counts_the_calls_it_spent():
    from review.agents.agent_runner import AgentFailed, LlmUsage
    from review.pipeline.graph import isolate_agent_failure

    def fails_after_two_calls(state):
        raise AgentFailed("logic", LlmUsage(calls=2, tokens_in=9000, tokens_out=300)) from RuntimeError("Groq 503")

    update = isolate_agent_failure("logic", fails_after_two_calls)({})

    assert update["failed_agents"] == ["logic"]
    assert (update["llm_calls"], update["tokens_in"], update["tokens_out"]) == (2, 9000, 300)
    print("OK - a partial review's cost includes the quota the failed agent used")


def test_every_agent_failing_raises_so_the_job_is_retried(monkeypatch):
    def groq_down():
        raise RuntimeError("Groq 503")

    for agent in REVIEW_AGENTS:
        monkeypatch.setattr(f"review.agents.{agent}.agent._build_groq_client", groq_down)

    with pytest.raises(ReviewAgentsUnavailable):
        run_review()
    print("OK - an outage is retried instead of posting an empty review")


if __name__ == "__main__":
    print("Run under pytest: this module relies on monkeypatch fixtures.")
