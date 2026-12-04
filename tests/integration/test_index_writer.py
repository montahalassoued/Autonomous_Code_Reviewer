import os
import uuid

import pytest
from dotenv import load_dotenv

load_dotenv()

from db.migration_runner import apply_migrations  # noqa: E402 - .env must be loaded before DATABASE_URL is read
from code_index.code_indexer import (
    build_incremental_index,
    build_index,
    deserialize_parsed_module,
)  # noqa: E402
from code_index.index_writer import INDEXER_SCHEMA_VERSION, write_incremental_index, write_index  # noqa: E402
from eval.review_harness.postgres_index_fixture import PostgresIndexFixture  # noqa: E402
from review.context.context_builder import build_context  # noqa: E402

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="needs DATABASE_URL (docker compose up postgres)")

SERVICE = '''class AuthService:
    def login(self, name):
        return verify(name)


def verify(name):
    return bool(name)
'''

TESTS = '''from app.service import verify


def test_verify():
    assert verify("ada")
'''

CALLERS_SQL = """
SELECT caller.qualified_name FROM edges
JOIN symbols caller ON caller.id = edges.src_id
JOIN symbols callee ON callee.id = edges.dst_id
JOIN files ON files.id = callee.file_id
WHERE files.repo_id = %s AND callee.qualified_name = %s AND edges.kind = %s
"""


@pytest.fixture
def connection():
    import psycopg

    from db.postgres import database_url

    with psycopg.connect(database_url()) as connection:
        apply_migrations(connection)
        connection.commit()
        yield connection


def build_repo(tmp_path) -> str:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "service.py").write_text(SERVICE, encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_service.py").write_text(TESTS, encoding="utf-8")
    return str(tmp_path)


def repo_id_of(connection, full_name: str) -> int:
    return connection.execute("SELECT id FROM repos WHERE full_name = %s", (full_name,)).fetchone()[0]


def test_index_is_written_and_queryable(connection, tmp_path):
    repo = f"test/{uuid.uuid4().hex[:12]}"

    stats = write_index(connection, repo, "a" * 40, build_index(build_repo(tmp_path)))
    repo_id = repo_id_of(connection, repo)

    assert connection.execute("SELECT indexed_sha, schema_version FROM repos WHERE id = %s", (repo_id,)).fetchone() == (
        "a" * 40, INDEXER_SCHEMA_VERSION,
    )
    callers = sorted(connection.execute(CALLERS_SQL, (repo_id, "verify", "calls")).fetchall())
    assert callers == [("AuthService.login",), ("test_verify",)]
    assert connection.execute(CALLERS_SQL.replace("caller.id = edges.src_id", "caller.id = edges.dst_id").replace(
        "callee.id = edges.dst_id", "callee.id = edges.src_id"), (repo_id, "verify", "tested_by")).fetchall() == [("test_verify",)]
    parent = connection.execute(
        "SELECT parent.qualified_name FROM symbols child JOIN symbols parent ON parent.id = child.parent_id "
        "JOIN files ON files.id = child.file_id WHERE files.repo_id = %s AND child.qualified_name = 'AuthService.login'",
        (repo_id,),
    ).fetchone()
    assert parent == ("AuthService",)
    print(f"OK - written to Postgres and queryable: {stats}")


def test_reindexing_the_same_commit_gives_the_same_rows(connection, tmp_path):
    repo = f"test/{uuid.uuid4().hex[:12]}"
    index = build_index(build_repo(tmp_path))

    first = write_index(connection, repo, "a" * 40, index)
    second = write_index(connection, repo, "b" * 40, index)
    repo_id = repo_id_of(connection, repo)
    symbols = connection.execute(
        "SELECT count(*) FROM symbols JOIN files ON files.id = symbols.file_id WHERE files.repo_id = %s", (repo_id,)
    ).fetchone()[0]

    assert first == second and symbols == first.symbols, "a full rebuild replaces rows, it never duplicates them"
    print("OK - a second full index replaces the first one")


def test_incremental_write_relinks_edges_and_keeps_unchanged_files(connection, tmp_path):
    repo = f"test/{uuid.uuid4().hex[:12]}"
    repo_path = build_repo(tmp_path)
    first_index = build_index(repo_path)
    try:
        write_index(connection, repo, "a" * 40, first_index)
        cached_modules = [
            deserialize_parsed_module(row[0])
            for row in connection.execute(
                "SELECT parsed_module FROM files JOIN repos ON repos.id = files.repo_id "
                "WHERE repos.full_name = %s AND files.language = 'python' ORDER BY files.path",
                (repo,),
            ).fetchall()
        ]
        (tmp_path / "app" / "service.py").write_text(
            "class AuthService:\n    def login(self, name):\n        return validate(name)\n\n"
            "def validate(name):\n    return bool(name)\n",
            encoding="utf-8",
        )
        changed_paths = ["app/service.py"]
        incremental = build_incremental_index(repo_path, changed_paths, cached_modules)
        stats = write_incremental_index(connection, repo, "b" * 40, changed_paths, incremental)
        repo_id = repo_id_of(connection, repo)

        assert connection.execute(
            "SELECT indexed_sha, schema_version FROM repos WHERE id = %s", (repo_id,),
        ).fetchone() == ("b" * 40, INDEXER_SCHEMA_VERSION)
        callers = connection.execute(CALLERS_SQL, (repo_id, "validate", "calls")).fetchall()
        assert callers == [("AuthService.login",)]
        unresolved = connection.execute(
            "SELECT unresolved_calls.name FROM unresolved_calls "
            "JOIN symbols ON symbols.id = unresolved_calls.src_id "
            "JOIN files ON files.id = symbols.file_id WHERE files.repo_id = %s",
            (repo_id,),
        ).fetchall()
        assert ("verify",) in unresolved, "unchanged callers are re-resolved against the updated module"
        assert stats.files == 2, "unchanged files remain in the index"
        print("OK - changed files update atomically and unchanged files get fresh edges")
    finally:
        connection.execute("DELETE FROM repos WHERE full_name = %s", (repo,))


def test_postgres_context_reader_builds_context_and_cleans_fixture(connection, tmp_path):
    with PostgresIndexFixture() as fixture:
        repo_full_name = fixture.repo_full_name
        index = fixture.index_repository(build_repo(tmp_path))
        symbols = index.find_symbols_in_file("app/service.py")
        callers = index.find_callers("verify", "app/service.py")
        tests = index.find_tests("verify")
        context = build_context(index, """diff --git a/app/service.py b/app/service.py
--- a/app/service.py
+++ b/app/service.py
@@ -5,2 +5,3 @@
 def verify(name):
+    return bool(name.strip())
""")

    assert all(symbol.kind != "module" for symbol in symbols)
    assert {symbol.qualified_name for symbol in callers} == {"AuthService.login", "test_verify"}
    assert [symbol.qualified_name for symbol in tests] == ["test_verify"]
    assert {block.qualified_name for block in context.selected_blocks} == {"verify", "AuthService.login", "test_verify"}
    assert connection.execute("SELECT id FROM repos WHERE full_name = %s", (repo_full_name,)).fetchone() is None
    print("OK - PostgreSQL context selection works and its temporary repo is deleted")
