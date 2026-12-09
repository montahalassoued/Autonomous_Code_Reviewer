import logging
import tempfile
from pathlib import Path

import git

from db.postgres import database_url

from code_index.checkout import changed_paths, checkout_commit, remove_checkout
from code_index.code_indexer import ParsedModule, build_incremental_index, build_index, deserialize_parsed_module
from code_index.index_writer import (
    INDEXER_SCHEMA_VERSION,
    IndexStats,
    write_incremental_index,
    write_index,
)
from tools.github_tools import get_default_branch_revision


logger = logging.getLogger(__name__)

INDEX_STATE_SQL = "SELECT indexed_sha, schema_version FROM repos WHERE full_name = %s"
CACHED_MODULES_SQL = """
SELECT files.parsed_module FROM files
JOIN repos ON repos.id = files.repo_id
WHERE repos.full_name = %s AND files.language = 'python'
  AND files.parse_error IS NULL
ORDER BY files.path
"""
UPDATE_DEFAULT_BRANCH_SQL = "UPDATE repos SET default_branch = %s WHERE full_name = %s"
LOCK_INDEX_SQL = "SELECT pg_advisory_lock(hashtextextended(%s, 0))"
UNLOCK_INDEX_SQL = "SELECT pg_advisory_unlock(hashtextextended(%s, 0))"


def _connect():
    import psycopg

    return psycopg.connect(database_url(), autocommit=True)


def _cached_modules(connection, repo_full_name: str) -> list[ParsedModule] | None:
    rows = connection.execute(CACHED_MODULES_SQL, (repo_full_name,)).fetchall()
    if any(data is None for (data,) in rows):
        return None
    try:
        return [deserialize_parsed_module(data) for (data,) in rows]
    except (KeyError, TypeError, ValueError) as error:
        logger.warning(
            "Cached parser metadata invalid repo=%s error=%s; rebuilding fully",
            repo_full_name, error,
        )
        return None


# Synchronize the main index, parsing only changed files when cached metadata is available.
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
                cached_modules = (
                    _cached_modules(connection, repo_full_name)
                    if indexed and indexed[1] == INDEXER_SCHEMA_VERSION
                    else None
                )
                changed = None
                if cached_modules is not None:
                    try:
                        changed = changed_paths(checkout_path, indexed[0], commit_sha, token)
                    except (git.GitCommandError, ValueError) as error:
                        logger.warning(
                            "Incremental index diff unavailable repo=%s from=%s to=%s error=%s; rebuilding fully",
                            repo_full_name, indexed[0], commit_sha, error,
                        )
                if changed is None:
                    index = build_index(checkout_path)
                    stats = write_index(connection, repo_full_name, commit_sha, index)
                    sync_mode = "full"
                else:
                    index = build_incremental_index(checkout_path, changed, cached_modules)
                    stats = write_incremental_index(connection, repo_full_name, commit_sha, changed, index)
                    sync_mode = "incremental"
            finally:
                remove_checkout(temporary_root)

            connection.execute(UPDATE_DEFAULT_BRANCH_SQL, (branch_name, repo_full_name))
            logger.info(
                "Synchronized repository index repo=%s branch=%s sha=%s mode=%s files=%s symbols=%s edges=%s",
                repo_full_name, branch_name, commit_sha, sync_mode, stats.files, stats.symbols, stats.edges,
            )
            return stats
        finally:
            connection.execute(UNLOCK_INDEX_SQL, (repo_full_name.lower(),))
