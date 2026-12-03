import logging
import tempfile
from pathlib import Path

from db.postgres import database_url

from code_index.checkout import checkout_commit, remove_checkout
from code_index.code_indexer import build_index
from code_index.index_writer import INDEXER_SCHEMA_VERSION, IndexStats, write_index
from tools.github_tools import get_default_branch_revision


logger = logging.getLogger(__name__)

INDEX_STATE_SQL = "SELECT indexed_sha, schema_version FROM repos WHERE full_name = %s"
UPDATE_DEFAULT_BRANCH_SQL = "UPDATE repos SET default_branch = %s WHERE full_name = %s"
LOCK_INDEX_SQL = "SELECT pg_advisory_lock(hashtextextended(%s, 0))"
UNLOCK_INDEX_SQL = "SELECT pg_advisory_unlock(hashtextextended(%s, 0))"


def _connect():
    import psycopg

    return psycopg.connect(database_url(), autocommit=True)


# Rebuild the main index when its commit or schema version is stale.
def synchronize_main_branch(repo_full_name: str, checkout_root: str, token: str | None = None,
                            ref: str = "", before_sha: str = "", head_sha: str = "") -> IndexStats | None:
    Path(checkout_root).mkdir(parents=True, exist_ok=True)
    with _connect() as connection:
        connection.execute(LOCK_INDEX_SQL, (repo_full_name.lower(),))
        try:
            branch_name, latest_sha = get_default_branch_revision(repo_full_name)
            commit_sha = latest_sha
            is_current_main_push = ref == f"refs/heads/{branch_name}" and head_sha == latest_sha
            if is_current_main_push and before_sha and before_sha != "0" * 40:
                commit_sha = before_sha

            indexed = connection.execute(INDEX_STATE_SQL, (repo_full_name,)).fetchone()
            if indexed == (commit_sha, INDEXER_SCHEMA_VERSION):
                connection.execute(UPDATE_DEFAULT_BRANCH_SQL, (branch_name, repo_full_name))
                return None

            temporary_root = Path(tempfile.mkdtemp(prefix="index-", dir=checkout_root))
            try:
                checkout_path = checkout_commit(repo_full_name, commit_sha, str(temporary_root), token)
                index = build_index(checkout_path)
            finally:
                remove_checkout(temporary_root)

            stats = write_index(connection, repo_full_name, commit_sha, index)
            connection.execute(UPDATE_DEFAULT_BRANCH_SQL, (branch_name, repo_full_name))
            logger.info(
                "Synchronized repository index repo=%s branch=%s sha=%s files=%s symbols=%s edges=%s",
                repo_full_name, branch_name, commit_sha, stats.files, stats.symbols, stats.edges,
            )
            return stats
        finally:
            connection.execute(UNLOCK_INDEX_SQL, (repo_full_name.lower(),))
