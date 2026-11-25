from pathlib import Path
from types import TracebackType
from uuid import uuid4

from code_index.code_indexer import build_index
from code_index.index_writer import write_index
from code_index.postgres_context import PostgresCodeIndex
from db.migration_runner import apply_migrations
from db.postgres import build_pool


class PostgresIndexFixture:
    def __init__(self) -> None:
        self.repo_full_name = f"eval-fixture/{uuid4().hex}"
        self._pool = build_pool()
        self._ready = False

    def __enter__(self) -> "PostgresIndexFixture":
        try:
            with self._pool.connection() as connection:
                apply_migrations(connection)
        except Exception:
            self._pool.close()
            raise
        self._ready = True
        return self

    def __exit__(self, exc_type: type[BaseException] | None, exc_value: BaseException | None,
                 traceback: TracebackType | None) -> None:
        try:
            if self._ready:
                with self._pool.connection() as connection:
                    connection.execute("DELETE FROM repos WHERE full_name = %s", (self.repo_full_name,))
        finally:
            self._pool.close()

    def index_repository(self, repo_path: str | Path) -> PostgresCodeIndex:
        if not self._ready:
            raise RuntimeError("PostgresIndexFixture must be used inside a with block")
        index = build_index(str(repo_path))
        commit_sha = uuid4().hex + uuid4().hex[:8]
        with self._pool.connection() as connection:
            write_index(connection, self.repo_full_name, commit_sha, index)
        return PostgresCodeIndex(self._pool, self.repo_full_name)
