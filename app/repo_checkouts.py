import os
import shutil
import stat
from collections import OrderedDict
from pathlib import Path
from typing import Callable

from app.jobs.models import ReviewJob
from review.agents.tools.tool_definition import ToolContext


DEFAULT_CHECKOUTS_ROOT = "./target_repo"
# A call graph holds every function of a repo; a few stay in memory for the reviews that follow (a retry, a re-push).
MAX_CACHED_CONTEXTS = 3


def checkouts_root() -> str:
    return os.environ.get("CHECKOUTS_ROOT", "").strip() or DEFAULT_CHECKOUTS_ROOT


# Deletes a commit's folder once its call graph leaves the cache; git's object files are read-only on Windows.
def remove_checkout(path: Path) -> None:
    for folder, _, files in os.walk(path):
        for file_name in files:
            os.chmod(os.path.join(folder, file_name), stat.S_IWRITE)
    shutil.rmtree(path, ignore_errors=True)


# The agents' tools for one job: that repo at that commit, and its PostgreSQL code index. The repo comes from the event,
# so one worker reviews any repo it is allowed to.
class RepoCheckouts:

    def __init__(self, root: str, token_for: Callable[[ReviewJob], str | None] = lambda job: None,
                 checkout: Callable[..., str] | None = None) -> None:
        from code_index.checkout import checkout_commit  # heavy imports stay out of module import time

        self._root, self._token_for = root, token_for
        self._checkout = checkout or checkout_commit
        self._contexts: OrderedDict[tuple[str, str], ToolContext] = OrderedDict()
        self._code_indexes: OrderedDict[str, object] = OrderedDict()

    def _code_index(self, repo_full_name: str):
        if repo_full_name in self._code_indexes:
            self._code_indexes.move_to_end(repo_full_name)
            return self._code_indexes[repo_full_name]
        try:
            from code_index.postgres_context import PostgresCodeIndex
            index = PostgresCodeIndex.from_environment(repo_full_name)
        except RuntimeError:
            return None
        self._code_indexes[repo_full_name] = index
        return index

    def tool_context(self, job: ReviewJob) -> ToolContext:
        key = (job.repo_full_name.lower(), job.head_sha)
        if key in self._contexts:
            self._contexts.move_to_end(key)
            return self._contexts[key]
        path = self._checkout(job.repo_full_name, job.head_sha, self._root, self._token_for(job))
        repo_full_name = job.repo_full_name
        context = ToolContext(
            repo_root=Path(path),
            code_index=self._code_index(repo_full_name),
            repo_full_name=repo_full_name,
        )
        self._contexts[key] = context
        if len(self._contexts) > MAX_CACHED_CONTEXTS:
            _, evicted = self._contexts.popitem(last=False)
            remove_checkout(evicted.repo_root)
        return context
