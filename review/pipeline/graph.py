import logging
from pathlib import Path
from typing import Callable

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import StateGraph, START, END
from langgraph.runtime import Runtime
from review.agents.agent_runner import AgentFailed, LlmUsage
from review.agents.tools.tool_definition import ToolContext
from review.pipeline.state import ReviewRuntimeContext, ReviewState
from review.agents.security.agent import security_node
from review.agents.logic.agent import logic_node
from review.agents.quality.agent import quality_node
from review.pipeline.synthesizer import synthesizer_node
from review.context.context_builder import build_context


# The review categories: each is a node name, an agent module and the
# `agent` field of its findings. review/pipeline/synthesizer.py renders them in this order.
REVIEW_AGENTS = ["security", "logic", "quality"]

logger = logging.getLogger(__name__)


# Raised when no agent could run, so the job is retried instead of posting an empty review.
class ReviewAgentsUnavailable(RuntimeError):
    pass


# One failing agent costs its category, not the review: it is recorded and the others still post.
def isolate_agent_failure(
    name: str, node: Callable[[ReviewState, ReviewRuntimeContext], dict],
) -> Callable[[ReviewState, Runtime[ReviewRuntimeContext]], dict]:
    def run(state: ReviewState, runtime: Runtime[ReviewRuntimeContext]) -> dict:
        try:
            runtime_context = runtime.context or ReviewRuntimeContext()
            return node(state, runtime_context)
        except Exception as exc:  # an API error, a timeout or a bug in one agent must not lose the others
            logger.exception("Review agent %s failed; the review will be partial", name)
            usage = exc.usage if isinstance(exc, AgentFailed) else LlmUsage()
            return {"findings": [], "failed_agents": [name], "llm_calls": usage.calls,
                    "tokens_in": usage.tokens_in, "tokens_out": usage.tokens_out}
    return run


# Barrier: LangGraph waits here for all parallel agents, so the synthesizer runs once.
def join_agents_node(state: ReviewState) -> dict:
    failed = state.get("failed_agents") or []
    if len(failed) == len(REVIEW_AGENTS):
        raise ReviewAgentsUnavailable(f"every review agent failed: {', '.join(failed)}")
    logger.info("All agents finished: %d findings, failed agents: %s", len(state["findings"]), failed or "none")
    return {}


# The job's runtime context wins over a fixed context used by tests and evaluations.
def with_review_tool_context(
    node: Callable[..., dict], default_context: ToolContext,
) -> Callable[[ReviewState, ReviewRuntimeContext], dict]:
    def run(state: ReviewState, runtime_context: ReviewRuntimeContext) -> dict:
        if runtime_context.tool_context is None:
            runtime_context = ReviewRuntimeContext(
                tool_context=default_context,
                trace_context=runtime_context.trace_context,
                review_deadline=runtime_context.review_deadline,
            )
        return node(state, runtime_context=runtime_context)
    return run


# Select repository context once from the exact reviewed checkout, before agents fan out.
def build_review_context_node(
    default_context: ToolContext, include_context: bool = True,
) -> Callable[[ReviewState, Runtime[ReviewRuntimeContext]], dict]:
    def run(state: ReviewState, runtime: Runtime[ReviewRuntimeContext]) -> dict:
        if not include_context:
            return {"review_context": ""}
        runtime_context = runtime.context or ReviewRuntimeContext()
        tool_context = runtime_context.tool_context or default_context
        if tool_context.code_index is not None:
            result = build_context(tool_context.code_index, state["pr_diff"])
            return {"review_context": result.rendered}
        return {"review_context": ""}
    return run


# Assembles and compiles the StateGraph. The worker passes per-job dependencies through runtime context.
def build_graph(
    code_index=None, repo_path: str | None = None, include_context: bool = True,
    checkpointer: BaseCheckpointSaver | None = None,
):
    graph = StateGraph(ReviewState, context_schema=ReviewRuntimeContext)

    default_context = ToolContext(repo_root=Path(repo_path) if repo_path else None, code_index=code_index)
    graph.add_node("build_context", build_review_context_node(default_context, include_context))
    graph.add_node("security", isolate_agent_failure("security", with_review_tool_context(security_node, default_context)))
    graph.add_node("logic", isolate_agent_failure("logic", with_review_tool_context(logic_node, default_context)))
    graph.add_node("quality", isolate_agent_failure("quality", with_review_tool_context(quality_node, default_context)))
    graph.add_node("join_agents", join_agents_node)
    graph.add_node("synthesizer", synthesizer_node)

    # FAN-OUT: START points to every review agent, so they run in parallel.
    # CONVERGENCE: every domain agent points to the SAME single downstream
    # node (join_agents) via a plain edge. LangGraph automatically waits
    # for all active parallel branches to finish before running a node
    # that they all share as their only target - this is what guarantees
    # join_agents (and therefore synthesizer) runs exactly once per review.
    graph.add_edge(START, "build_context")
    for agent in REVIEW_AGENTS:
        graph.add_edge("build_context", agent)
        graph.add_edge(agent, "join_agents")

    graph.add_edge("join_agents", "synthesizer")
    graph.add_edge("synthesizer", END)

    return graph.compile(checkpointer=checkpointer)
