from pathlib import Path

import pytest

from code_index import repository_sync
from code_index.index_writer import INDEXER_SCHEMA_VERSION, IndexStats


class FakeResult:
    def __init__(self, row=None) -> None:
        self._row = row

    def fetchone(self):
        return self._row


class FakeConnection:
    def __init__(self, indexed=None) -> None:
        self.indexed = indexed
        self.statements = []

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def execute(self, sql, parameters=()):
        self.statements.append((sql, parameters))
        if sql == repository_sync.INDEX_STATE_SQL:
            return FakeResult(self.indexed)
        return FakeResult()


def test_fresh_main_index_skips_rebuild_and_releases_lock(monkeypatch, tmp_path):
    sha = "a" * 40
    connection = FakeConnection((sha, INDEXER_SCHEMA_VERSION))
    monkeypatch.setattr(repository_sync, "_connect", lambda: connection)
    monkeypatch.setattr(repository_sync, "get_default_branch_revision", lambda _repo: ("main", sha))
    monkeypatch.setattr(repository_sync, "checkout_commit", lambda *_args: pytest.fail("fresh index needs no checkout"))

    result = repository_sync.synchronize_main_branch("owner/repo", str(tmp_path))

    assert result is None
    assert connection.statements[0] == (repository_sync.LOCK_INDEX_SQL, ("owner/repo",))
    assert connection.statements[-1] == (repository_sync.UNLOCK_INDEX_SQL, ("owner/repo",))
    assert (repository_sync.UPDATE_DEFAULT_BRANCH_SQL, ("main", "owner/repo")) in connection.statements


def test_stale_main_push_indexes_its_base_before_review(monkeypatch, tmp_path):
    latest_sha = "b" * 40
    before_sha = "a" * 40
    connection = FakeConnection(("older", INDEXER_SCHEMA_VERSION))
    checked_out = []
    written = []
    stats = IndexStats(files=1, symbols=2, edges=1, unresolved=0, parse_errors=0)

    def checkout(repo, sha, root, token):
        path = Path(root) / repo / sha
        path.mkdir(parents=True)
        checked_out.append((repo, sha, token, path))
        return str(path)

    monkeypatch.setattr(repository_sync, "_connect", lambda: connection)
    monkeypatch.setattr(repository_sync, "get_default_branch_revision", lambda _repo: ("main", latest_sha))
    monkeypatch.setattr(repository_sync, "checkout_commit", checkout)
    monkeypatch.setattr(repository_sync, "build_index", lambda _path: "built-index")
    monkeypatch.setattr(repository_sync, "write_index", lambda _connection, repo, sha, index: (
        written.append((repo, sha, index)) or stats
    ))

    result = repository_sync.synchronize_main_branch(
        "owner/repo", str(tmp_path), "token", "refs/heads/main", before_sha, latest_sha,
    )

    assert result == stats
    assert checked_out[0][:3] == ("owner/repo", before_sha, "token")
    assert written == [("owner/repo", before_sha, "built-index")]
    assert not checked_out[0][3].exists(), "temporary main checkout is removed after indexing"
    assert connection.statements[-1] == (repository_sync.UNLOCK_INDEX_SQL, ("owner/repo",))


def test_sync_failure_releases_lock_and_propagates(monkeypatch, tmp_path):
    connection = FakeConnection()
    monkeypatch.setattr(repository_sync, "_connect", lambda: connection)

    def fail_to_resolve(_repo):
        raise RuntimeError("GitHub unavailable")

    monkeypatch.setattr(repository_sync, "get_default_branch_revision", fail_to_resolve)

    with pytest.raises(RuntimeError, match="GitHub unavailable"):
        repository_sync.synchronize_main_branch("owner/repo", str(tmp_path))

    assert connection.statements[-1] == (repository_sync.UNLOCK_INDEX_SQL, ("owner/repo",))
