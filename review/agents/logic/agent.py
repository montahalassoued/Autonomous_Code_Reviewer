from pathlib import Path

from review.agents.agent_runner import AgentSpec, build_groq_client as _build_groq_client, run_agent
from review.agents.logic.rules import LOGIC_RULES
from review.agents.logic.tools.toolset import LOGIC_TOOLS
from review.agents.prompt_assembler import assemble_prompt
from review.pipeline.state import ReviewRuntimeContext, ReviewState


AGENT_DIR = Path(__file__).parent

LOGIC_AGENT = AgentSpec(
    name="logic",
    prompt_template=assemble_prompt(AGENT_DIR, LOGIC_RULES),
    rule_ids=frozenset(LOGIC_RULES),
    tools=LOGIC_TOOLS,
)


# LangGraph node for the logic agent.
def logic_node(state: ReviewState, runtime_context: ReviewRuntimeContext | None = None) -> dict:
    # Looked up at call time, so tests can monkeypatch it with a fake client.
    runtime_context = runtime_context or ReviewRuntimeContext()
    return run_agent(
        LOGIC_AGENT, state, _build_groq_client(), runtime_context.tool_context,
        trace_context=runtime_context.trace_context, review_deadline=runtime_context.review_deadline,
    )
