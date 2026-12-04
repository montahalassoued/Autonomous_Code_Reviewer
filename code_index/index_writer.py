from dataclasses import dataclass

from psycopg.types.json import Jsonb

from code_index.code_indexer import CodeIndex, serialize_parsed_module


# Bump when the indexer stores something new: a mismatch with repos.schema_version triggers a full rebuild.
INDEXER_SCHEMA_VERSION = 2

# DO UPDATE (a no-op) instead of DO NOTHING, so RETURNING gives the id of an existing repo too.
UPSERT_REPO_SQL = """
INSERT INTO repos (full_name) VALUES (%s)
ON CONFLICT (full_name) DO UPDATE SET full_name = EXCLUDED.full_name
RETURNING id
"""

# The cascade removes the old symbols, edges and unresolved calls; reviews and findings are untouched.
DELETE_FILES_SQL = "DELETE FROM files WHERE repo_id = %s"

INSERT_FILE_SQL = """
INSERT INTO files (repo_id, path, language, content_hash, content, parse_error, parsed_module)
VALUES (%s, %s, %s, %s, %s, %s, %s)
RETURNING id
"""

DELETE_REPO_EDGES_SQL = """
DELETE FROM edges WHERE src_id IN (
    SELECT symbols.id FROM symbols
    JOIN files ON files.id = symbols.file_id
    WHERE files.repo_id = %s
)
"""

DELETE_REPO_UNRESOLVED_SQL = """
DELETE FROM unresolved_calls WHERE src_id IN (
    SELECT symbols.id FROM symbols
    JOIN files ON files.id = symbols.file_id
    WHERE files.repo_id = %s
)
"""

DELETE_FILES_BY_PATHS_SQL = "DELETE FROM files WHERE repo_id = %s AND path = ANY(%s)"

INSERT_SYMBOL_SQL = """
INSERT INTO symbols (file_id, name, qualified_name, kind, parent_id, signature, start_line, end_line, code, content_hash)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
RETURNING id
"""

INSERT_EDGE_SQL = "INSERT INTO edges (src_id, kind, dst_id) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING"

INSERT_UNRESOLVED_SQL = "INSERT INTO unresolved_calls (src_id, name, reason) VALUES (%s, %s, %s) ON CONFLICT DO NOTHING"

REPO_SYMBOL_IDS_SQL = """
SELECT files.path, symbols.qualified_name, symbols.id
FROM symbols JOIN files ON files.id = symbols.file_id
WHERE files.repo_id = %s
"""

INDEX_STATS_SQL = """
SELECT
    (SELECT count(*) FROM files WHERE repo_id = %s),
    (SELECT count(*) FROM symbols JOIN files ON files.id = symbols.file_id WHERE files.repo_id = %s),
    (SELECT count(*) FROM edges JOIN symbols ON symbols.id = edges.src_id
     JOIN files ON files.id = symbols.file_id WHERE files.repo_id = %s),
    (SELECT count(*) FROM unresolved_calls JOIN symbols ON symbols.id = unresolved_calls.src_id
     JOIN files ON files.id = symbols.file_id WHERE files.repo_id = %s),
    (SELECT count(*) FROM files WHERE repo_id = %s AND parse_error IS NOT NULL)
"""

# Written last, so a reader never sees an indexed_sha whose rows are not there yet.
MARK_INDEXED_SQL = "UPDATE repos SET indexed_sha = %s, schema_version = %s WHERE id = %s"


@dataclass(frozen=True)
class IndexStats:
    files: int
    symbols: int
    edges: int
    unresolved: int
    parse_errors: int


# Replaces the repo's whole index with this commit's, in one transaction: a failure leaves the old index intact.
def write_index(connection, repo_full_name: str, commit_sha: str, index: CodeIndex) -> IndexStats:
    symbol_ids: dict[tuple[str, str], int] = {}
    with connection.transaction():
        repo_id = connection.execute(UPSERT_REPO_SQL, (repo_full_name,)).fetchone()[0]
        connection.execute(DELETE_FILES_SQL, (repo_id,))
        for indexed in index.files:
            file_id = connection.execute(INSERT_FILE_SQL, (
                repo_id, indexed.path, indexed.language, indexed.content_hash, indexed.content, indexed.parse_error,
                Jsonb(serialize_parsed_module(indexed.module)) if indexed.module else None,
            )).fetchone()[0]
            if indexed.module is None:
                continue
            # The extractor lists parents before their children, so parent ids already exist.
            for symbol in indexed.module.symbols:
                parent_id = symbol_ids[(indexed.path, symbol.parent)] if symbol.parent else None
                symbol_ids[(indexed.path, symbol.qualified_name)] = connection.execute(INSERT_SYMBOL_SQL, (
                    file_id, symbol.name, symbol.qualified_name, symbol.kind, parent_id, symbol.signature,
                    symbol.start_line, symbol.end_line, symbol.code, symbol.content_hash,
                )).fetchone()[0]

        edges = [(symbol_ids[edge.src], edge.kind, symbol_ids[edge.dst]) for edge in index.resolution.edges]
        unresolved = [(symbol_ids[call.src], call.name, call.reason) for call in index.resolution.unresolved]
        with connection.cursor() as cursor:
            cursor.executemany(INSERT_EDGE_SQL, edges)
            cursor.executemany(INSERT_UNRESOLVED_SQL, unresolved)
        connection.execute(MARK_INDEXED_SQL, (commit_sha, INDEXER_SCHEMA_VERSION, repo_id))

    return IndexStats(
        files=len(index.files), symbols=len(symbol_ids), edges=len(edges), unresolved=len(unresolved),
        parse_errors=sum(1 for indexed in index.files if indexed.parse_error),
    )


def write_incremental_index(
    connection, repo_full_name: str, commit_sha: str, changed_paths: list[str], index: CodeIndex,
) -> IndexStats:
    symbol_ids: dict[tuple[str, str], int] = {}
    with connection.transaction():
        repo_id = connection.execute(UPSERT_REPO_SQL, (repo_full_name,)).fetchone()[0]
        if changed_paths:
            connection.execute(DELETE_REPO_EDGES_SQL, (repo_id,))
            connection.execute(DELETE_REPO_UNRESOLVED_SQL, (repo_id,))
            connection.execute(DELETE_FILES_BY_PATHS_SQL, (repo_id, sorted(set(changed_paths))))
            for indexed in index.files:
                file_id = connection.execute(INSERT_FILE_SQL, (
                    repo_id, indexed.path, indexed.language, indexed.content_hash, indexed.content, indexed.parse_error,
                    Jsonb(serialize_parsed_module(indexed.module)) if indexed.module else None,
                )).fetchone()[0]
                if indexed.module is None:
                    continue
                for symbol in indexed.module.symbols:
                    parent_id = symbol_ids[(indexed.path, symbol.parent)] if symbol.parent else None
                    symbol_ids[(indexed.path, symbol.qualified_name)] = connection.execute(INSERT_SYMBOL_SQL, (
                        file_id, symbol.name, symbol.qualified_name, symbol.kind, parent_id, symbol.signature,
                        symbol.start_line, symbol.end_line, symbol.code, symbol.content_hash,
                    )).fetchone()[0]

            rows = connection.execute(REPO_SYMBOL_IDS_SQL, (repo_id,)).fetchall()
            symbol_ids = {(path, qualified_name): symbol_id for path, qualified_name, symbol_id in rows}
            edges = [(symbol_ids[edge.src], edge.kind, symbol_ids[edge.dst]) for edge in index.resolution.edges]
            unresolved = [(symbol_ids[call.src], call.name, call.reason) for call in index.resolution.unresolved]
            with connection.cursor() as cursor:
                cursor.executemany(INSERT_EDGE_SQL, edges)
                cursor.executemany(INSERT_UNRESOLVED_SQL, unresolved)
        connection.execute(MARK_INDEXED_SQL, (commit_sha, INDEXER_SCHEMA_VERSION, repo_id))

    stats = connection.execute(INDEX_STATS_SQL, (repo_id,) * 5).fetchone()
    return IndexStats(*stats)
