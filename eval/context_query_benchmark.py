import argparse
import math
import os
import random
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator
from uuid import uuid4

from dotenv import load_dotenv

from code_index.code_indexer import build_index
from code_index.index_writer import write_index
from code_index.postgres_context import PostgresCodeIndex
from db.migration_runner import apply_migrations
from db.postgres import build_pool


OPERATIONS = ("callers", "callees", "tests", "callers_2hop", "callees_2hop")
SAMPLE_SEED = 20261125
NEO4J_WRITE_BATCH_SIZE = 500
RESULT_FIELDS = ("id", "file_path", "name", "qualified_name", "kind", "start_line", "end_line", "code")
GRAPH_INDEXES = (
    "CREATE INDEX code_symbol_name_idx IF NOT EXISTS "
    "FOR (s:CodeSymbol) ON (s.benchmark_id, s.name)",
    "CREATE INDEX code_symbol_qualified_idx IF NOT EXISTS "
    "FOR (s:CodeSymbol) ON (s.benchmark_id, s.qualified_name)",
    "CREATE INDEX code_symbol_file_name_idx IF NOT EXISTS "
    "FOR (s:CodeSymbol) ON (s.benchmark_id, s.file_path, s.name)",
    "CREATE INDEX code_symbol_file_qualified_idx IF NOT EXISTS "
    "FOR (s:CodeSymbol) ON (s.benchmark_id, s.file_path, s.qualified_name)",
)
GRAPH_QUERIES = {
    "callers": """
        MATCH (target:CodeSymbol {benchmark_id: $benchmark_id})
        WHERE (target.name = $name OR target.qualified_name = $name)
          AND target.file_path = $file_path
        WITH target ORDER BY target.file_path, target.start_line, target.qualified_name LIMIT 10
        MATCH (neighbor:CodeSymbol {benchmark_id: $benchmark_id})-[:CALLS]->(target)
        RETURN DISTINCT neighbor.symbol_id AS id, neighbor.file_path AS file_path,
               neighbor.name AS name, neighbor.qualified_name AS qualified_name,
               neighbor.kind AS kind, neighbor.start_line AS start_line,
               neighbor.end_line AS end_line, neighbor.code AS code
        ORDER BY file_path, start_line, qualified_name
        LIMIT 10
    """,
    "callees": """
        MATCH (target:CodeSymbol {benchmark_id: $benchmark_id})
        WHERE (target.name = $name OR target.qualified_name = $name)
          AND target.file_path = $file_path
        WITH target ORDER BY target.file_path, target.start_line, target.qualified_name LIMIT 10
        MATCH (target)-[:CALLS]->(neighbor:CodeSymbol {benchmark_id: $benchmark_id})
        RETURN DISTINCT neighbor.symbol_id AS id, neighbor.file_path AS file_path,
               neighbor.name AS name, neighbor.qualified_name AS qualified_name,
               neighbor.kind AS kind, neighbor.start_line AS start_line,
               neighbor.end_line AS end_line, neighbor.code AS code
        ORDER BY file_path, start_line, qualified_name
        LIMIT 10
    """,
    "tests": """
        MATCH (target:CodeSymbol {benchmark_id: $benchmark_id})
        WHERE target.name = $name OR target.qualified_name = $name
        WITH target ORDER BY target.file_path, target.start_line, target.qualified_name LIMIT 10
        MATCH (target)-[:TESTED_BY]->(neighbor:CodeSymbol {benchmark_id: $benchmark_id})
        RETURN DISTINCT neighbor.symbol_id AS id, neighbor.file_path AS file_path,
               neighbor.name AS name, neighbor.qualified_name AS qualified_name,
               neighbor.kind AS kind, neighbor.start_line AS start_line,
               neighbor.end_line AS end_line, neighbor.code AS code
        ORDER BY file_path, start_line, qualified_name
        LIMIT 10
    """,
    "callers_2hop": """
        MATCH (target:CodeSymbol {benchmark_id: $benchmark_id})
        WHERE (target.name = $name OR target.qualified_name = $name)
          AND target.file_path = $file_path
        WITH target ORDER BY target.file_path, target.start_line, target.qualified_name LIMIT 10
        MATCH (neighbor:CodeSymbol {benchmark_id: $benchmark_id})-[:CALLS*2]->(target)
        RETURN DISTINCT neighbor.symbol_id AS id, neighbor.file_path AS file_path,
               neighbor.name AS name, neighbor.qualified_name AS qualified_name,
               neighbor.kind AS kind, neighbor.start_line AS start_line,
               neighbor.end_line AS end_line, neighbor.code AS code
        ORDER BY file_path, start_line, qualified_name
        LIMIT 10
    """,
    "callees_2hop": """
        MATCH (target:CodeSymbol {benchmark_id: $benchmark_id})
        WHERE (target.name = $name OR target.qualified_name = $name)
          AND target.file_path = $file_path
        WITH target ORDER BY target.file_path, target.start_line, target.qualified_name LIMIT 10
        MATCH (target)-[:CALLS*2]->(neighbor:CodeSymbol {benchmark_id: $benchmark_id})
        RETURN DISTINCT neighbor.symbol_id AS id, neighbor.file_path AS file_path,
               neighbor.name AS name, neighbor.qualified_name AS qualified_name,
               neighbor.kind AS kind, neighbor.start_line AS start_line,
               neighbor.end_line AS end_line, neighbor.code AS code
        ORDER BY file_path, start_line, qualified_name
        LIMIT 10
    """,
}
POSTGRES_TWO_HOP_QUERIES = {
    "callers_2hop": """
        WITH RECURSIVE targets AS (
            SELECT s.id
            FROM symbols s
            JOIN files f ON f.id = s.file_id
            WHERE f.repo_id = %s
              AND (s.name = %s OR s.qualified_name = %s)
              AND f.path = %s
            ORDER BY f.path, s.start_line, s.qualified_name
            LIMIT 10
        ), walk(symbol_id, depth) AS (
            SELECT id, 0 FROM targets
            UNION
            SELECT e.src_id, walk.depth + 1
            FROM walk
            JOIN edges e ON e.dst_id = walk.symbol_id AND e.kind = 'calls'
            WHERE walk.depth < 2
        )
        SELECT DISTINCT s.id, f.path, s.name, s.qualified_name, s.kind,
               s.start_line, s.end_line, s.code
        FROM walk
        JOIN symbols s ON s.id = walk.symbol_id
        JOIN files f ON f.id = s.file_id
        WHERE walk.depth = 2 AND f.repo_id = %s
        ORDER BY f.path, s.start_line, s.qualified_name
        LIMIT 10
    """,
    "callees_2hop": """
        WITH RECURSIVE targets AS (
            SELECT s.id
            FROM symbols s
            JOIN files f ON f.id = s.file_id
            WHERE f.repo_id = %s
              AND (s.name = %s OR s.qualified_name = %s)
              AND f.path = %s
            ORDER BY f.path, s.start_line, s.qualified_name
            LIMIT 10
        ), walk(symbol_id, depth) AS (
            SELECT id, 0 FROM targets
            UNION
            SELECT e.dst_id, walk.depth + 1
            FROM walk
            JOIN edges e ON e.src_id = walk.symbol_id AND e.kind = 'calls'
            WHERE walk.depth < 2
        )
        SELECT DISTINCT s.id, f.path, s.name, s.qualified_name, s.kind,
               s.start_line, s.end_line, s.code
        FROM walk
        JOIN symbols s ON s.id = walk.symbol_id
        JOIN files f ON f.id = s.file_id
        WHERE walk.depth = 2 AND f.repo_id = %s
        ORDER BY f.path, s.start_line, s.qualified_name
        LIMIT 10
    """,
}


@dataclass(frozen=True)
class QuerySample:
    operation: str
    name: str
    file_path: str


def percentile(values: list[float], quantile: float) -> float:
    if not values:
        raise ValueError("Cannot calculate a percentile without measurements")
    if not 0 <= quantile <= 1:
        raise ValueError("quantile must be between 0 and 1")
    ordered = sorted(values)
    return ordered[max(0, math.ceil(quantile * len(ordered)) - 1)]


def _batches(rows: list[dict], batch_size: int = NEO4J_WRITE_BATCH_SIZE) -> Iterator[list[dict]]:
    for start in range(0, len(rows), batch_size):
        yield rows[start:start + batch_size]


def _read_index_rows(connection: Any, repo_id: int) -> tuple[list[dict], list[dict]]:
    symbol_rows = connection.execute(
        """
        SELECT s.id, f.path, s.name, s.qualified_name, s.kind,
               s.start_line, s.end_line, s.code
        FROM symbols s
        JOIN files f ON f.id = s.file_id
        WHERE f.repo_id = %s
        ORDER BY s.id
        """,
        (repo_id,),
    ).fetchall()
    edge_rows = connection.execute(
        """
        SELECT e.src_id, e.kind, e.dst_id
        FROM edges e
        JOIN symbols s ON s.id = e.src_id
        JOIN files f ON f.id = s.file_id
        WHERE f.repo_id = %s AND e.kind IN ('calls', 'tested_by')
        ORDER BY e.src_id, e.kind, e.dst_id
        """,
        (repo_id,),
    ).fetchall()
    symbols = [
        {
            "symbol_id": row[0], "file_path": row[1], "name": row[2],
            "qualified_name": row[3], "kind": row[4], "start_line": row[5],
            "end_line": row[6], "code": row[7],
        }
        for row in symbol_rows
    ]
    edges = [{"src_id": row[0], "kind": row[1], "dst_id": row[2]} for row in edge_rows]
    return symbols, edges


def _select_samples(connection: Any, repo_id: int, sample_size: int) -> list[QuerySample]:
    rows = connection.execute(
        """
        SELECT s.name, f.path
        FROM symbols s
        JOIN files f ON f.id = s.file_id
        WHERE f.repo_id = %s AND s.kind IN ('function', 'method')
        ORDER BY f.path, s.start_line, s.qualified_name
        """,
        (repo_id,),
    ).fetchall()
    if not rows:
        raise RuntimeError("The indexed checkout has no function or method symbols to benchmark")
    candidates = list(dict.fromkeys((row[0], row[1]) for row in rows))
    random.Random(SAMPLE_SEED).shuffle(candidates)
    selected = candidates[:sample_size]
    return [QuerySample(operation, name, path) for name, path in selected for operation in OPERATIONS]


def _graph_relation(kind: str) -> str:
    return {"calls": "CALLS", "tested_by": "TESTED_BY"}[kind]


def _load_graph(driver: Any, database: str, benchmark_id: str,
                symbols: list[dict], edges: list[dict]) -> float:
    started = time.perf_counter()
    with driver.session(database=database) as session:
        session.run(
            "CREATE CONSTRAINT code_symbol_identity IF NOT EXISTS "
            "FOR (s:CodeSymbol) REQUIRE (s.benchmark_id, s.symbol_id) IS UNIQUE"
        ).consume()
        session.run(
            "MATCH (s:CodeSymbol {benchmark_id: $benchmark_id}) DETACH DELETE s",
            benchmark_id=benchmark_id,
        ).consume()
        for batch in _batches(symbols):
            session.run(
                """
                UNWIND $rows AS row
                CREATE (:CodeSymbol {
                    benchmark_id: $benchmark_id, symbol_id: row.symbol_id,
                    file_path: row.file_path, name: row.name,
                    qualified_name: row.qualified_name, kind: row.kind,
                    start_line: row.start_line, end_line: row.end_line, code: row.code
                })
                """,
                rows=batch,
                benchmark_id=benchmark_id,
            ).consume()
        for kind in ("calls", "tested_by"):
            relation = _graph_relation(kind)
            kind_edges = [edge for edge in edges if edge["kind"] == kind]
            for batch in _batches(kind_edges):
                session.run(
                    f"""
                    UNWIND $rows AS row
                    MATCH (source:CodeSymbol {{benchmark_id: $benchmark_id, symbol_id: row.src_id}})
                    MATCH (target:CodeSymbol {{benchmark_id: $benchmark_id, symbol_id: row.dst_id}})
                    CREATE (source)-[:{relation}]->(target)
                    """,
                    rows=batch,
                    benchmark_id=benchmark_id,
                ).consume()
        for statement in GRAPH_INDEXES:
            session.run(statement).consume()
        session.run("CALL db.awaitIndexes(300)").consume()
    return time.perf_counter() - started


def _normalize(rows: list[Any]) -> list[tuple]:
    normalized = []
    for row in rows:
        if isinstance(row, dict):
            values = tuple(row[field] for field in RESULT_FIELDS)
        else:
            values = (
                row.id, row.file_path, row.name, row.qualified_name,
                row.kind, row.start_line, row.end_line, row.code,
            )
        normalized.append(values)
    return normalized


def _postgres_query(pool: Any, index: PostgresCodeIndex, repo_id: int, sample: QuerySample) -> list[Any]:
    if sample.operation == "callers":
        return index.find_callers(sample.name, sample.file_path)
    if sample.operation == "callees":
        return index.find_callees(sample.name, sample.file_path)
    if sample.operation == "tests":
        return index.find_tests(sample.name)
    sql = POSTGRES_TWO_HOP_QUERIES[sample.operation]
    parameters = (repo_id, sample.name, sample.name, sample.file_path, repo_id)
    with pool.connection() as connection:
        rows = connection.execute(sql, parameters).fetchall()
    return [dict(zip(RESULT_FIELDS, row)) for row in rows]


def _graph_query(session: Any, benchmark_id: str, sample: QuerySample) -> list[dict]:
    return session.run(
        GRAPH_QUERIES[sample.operation],
        benchmark_id=benchmark_id,
        name=sample.name,
        file_path=sample.file_path,
    ).data()


def _verify_results(pool: Any, index: PostgresCodeIndex, session: Any, repo_id: int,
                    benchmark_id: str, samples: list[QuerySample]) -> None:
    for sample in samples:
        postgres_rows = _normalize(_postgres_query(pool, index, repo_id, sample))
        graph_rows = _normalize(_graph_query(session, benchmark_id, sample))
        if postgres_rows != graph_rows:
            raise RuntimeError(
                f"Result mismatch for {sample.operation}({sample.name!r}, {sample.file_path!r}): "
                f"PostgreSQL returned {len(postgres_rows)} rows, Neo4j returned {len(graph_rows)}"
            )


def _benchmark_engine(queries: Callable[[QuerySample], Any], samples: list[QuerySample],
                      warmups: int, iterations: int) -> dict[str, list[float]]:
    measurements = {operation: [] for operation in OPERATIONS}
    for _ in range(warmups):
        for sample in samples:
            queries(sample)
    for _ in range(iterations):
        for sample in samples:
            started = time.perf_counter()
            queries(sample)
            measurements[sample.operation].append((time.perf_counter() - started) * 1000)
    return measurements


def _print_report(postgres_results: dict[str, list[float]],
                  graph_results: dict[str, list[float]]) -> None:
    print("\nWarm-cache query latency (milliseconds)")
    print("| operation | engine | p50 | p95 | samples |")
    print("|---|---|---:|---:|---:|")
    for operation in OPERATIONS:
        for engine, measurements in (("PostgreSQL", postgres_results), ("Neo4j", graph_results)):
            values = measurements[operation]
            print(
                f"| {operation} | {engine} | {percentile(values, 0.50):.3f} | "
                f"{percentile(values, 0.95):.3f} | {len(values)} |"
            )


def run_benchmark(arguments: argparse.Namespace) -> None:
    try:
        from neo4j import GraphDatabase
    except ImportError as exc:
        raise RuntimeError("Install eval/requirements_graph_benchmark.txt to use the Neo4j benchmark") from exc

    password = os.environ.get("NEO4J_PASSWORD", "")
    if not password:
        raise RuntimeError("NEO4J_PASSWORD is not set; set the local Neo4j benchmark password")
    database = os.environ.get("NEO4J_DATABASE", "neo4j")
    uri = os.environ.get("NEO4J_URI", "bolt://localhost:7687")
    username = os.environ.get("NEO4J_USERNAME", "neo4j")
    benchmark_id = uuid4().hex
    repo_full_name = f"context-benchmark/{benchmark_id}"
    pool = build_pool()
    driver = None
    postgres_ready = graph_ready = False
    try:
        driver = GraphDatabase.driver(uri, auth=(username, password))
        with pool.connection() as connection:
            apply_migrations(connection)
        postgres_ready = True
        started = time.perf_counter()
        index_data = build_index(str(arguments.repo_path))
        parse_seconds = time.perf_counter() - started
        commit_sha = uuid4().hex + uuid4().hex[:8]
        started = time.perf_counter()
        with pool.connection() as connection:
            write_index(connection, repo_full_name, commit_sha, index_data)
            repo_id = connection.execute(
                "SELECT id FROM repos WHERE full_name = %s", (repo_full_name,)
            ).fetchone()[0]
            symbols, edges = _read_index_rows(connection, repo_id)
            samples = _select_samples(connection, repo_id, arguments.samples)
        if not any(edge["kind"] == "calls" for edge in edges):
            raise RuntimeError("The indexed checkout has no call edges to benchmark")
        postgres_write_seconds = time.perf_counter() - started
        index = PostgresCodeIndex(pool, repo_full_name)
        driver.verify_connectivity()
        graph_ready = True
        graph_seconds = _load_graph(driver, database, benchmark_id, symbols, edges)
        print(
            f"Indexed {len(symbols)} symbols and {len(edges)} call/test edges from {arguments.repo_path}."
        )
        print(
            f"PostgreSQL parse: {parse_seconds:.3f}s; index write/read: {postgres_write_seconds:.3f}s; "
            f"Neo4j import/index setup: {graph_seconds:.3f}s."
        )
        print(f"Checking result parity for {len(samples)} queries before timing.")
        with driver.session(database=database) as session:
            _verify_results(pool, index, session, repo_id, benchmark_id, samples)
            print("PostgreSQL and Neo4j returned identical results for every sampled query.")
            postgres_results = _benchmark_engine(
                lambda sample: _postgres_query(pool, index, repo_id, sample),
                samples, arguments.warmups, arguments.iterations,
            )
            graph_results = _benchmark_engine(
                lambda sample: _graph_query(session, benchmark_id, sample),
                samples, arguments.warmups, arguments.iterations,
            )
        _print_report(postgres_results, graph_results)
    finally:
        try:
            if graph_ready:
                with driver.session(database=database) as session:
                    session.run(
                        "MATCH (s:CodeSymbol {benchmark_id: $benchmark_id}) DETACH DELETE s",
                        benchmark_id=benchmark_id,
                    ).consume()
        finally:
            try:
                if postgres_ready:
                    with pool.connection() as connection:
                        connection.execute("DELETE FROM repos WHERE full_name = %s", (repo_full_name,))
            finally:
                if driver is not None:
                    driver.close()
                pool.close()


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Compare indexed one-hop and two-hop context queries.")
    parser.add_argument("--repo-path", type=Path, default=Path.cwd(), help="local checkout to index")
    parser.add_argument("--samples", type=int, default=30, help="sampled functions or methods")
    parser.add_argument("--warmups", type=int, default=2, help="untimed passes per engine")
    parser.add_argument("--iterations", type=int, default=10, help="timed passes per engine")
    arguments = parser.parse_args()
    if arguments.samples < 1 or arguments.warmups < 0 or arguments.iterations < 1:
        parser.error("--samples and --iterations must be positive; --warmups cannot be negative")
    if not arguments.repo_path.is_dir():
        parser.error(f"--repo-path is not a directory: {arguments.repo_path}")
    run_benchmark(arguments)


if __name__ == "__main__":
    main()
