from contextlib import contextmanager
from typing import TYPE_CHECKING, Iterator

from langgraph.checkpoint.base import BaseCheckpointSaver

if TYPE_CHECKING:
    from langgraph.checkpoint.postgres import PostgresSaver


# Every agent model, and the fallback, must route to a configured provider, or every review would fail on its first call.
def check_agent_model_providers() -> None:
    from review.agents.agent_runner import agent_model, fallback_agent_model
    from review.pipeline.graph import REVIEW_AGENTS
    from review.llm.llm_client import provider_config_problems

    models = [agent_model(agent) for agent in REVIEW_AGENTS] + [fallback_agent_model()]
    problems = provider_config_problems(models)
    if problems:
        raise RuntimeError(" ".join(problems))


# Opens the PostgreSQL checkpointer for the worker lifetime and prepares its package-managed tables.
@contextmanager
def postgres_checkpointer() -> Iterator["PostgresSaver"]:
    from db.postgres import database_url
    from langgraph.checkpoint.postgres import PostgresSaver

    with PostgresSaver.from_conn_string(database_url()) as checkpointer:
        checkpointer.setup()
        yield checkpointer


# Compiles the review graph once; each job brings its own repo (app/repo_checkouts.py), so no repo is cloned here.
def build_review_graph(checkpointer: BaseCheckpointSaver | None = None):
    from review.pipeline.graph import build_graph

    check_agent_model_providers()
    return build_graph(checkpointer=checkpointer)
