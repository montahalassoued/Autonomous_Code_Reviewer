from dataclasses import dataclass
from typing import Any

from db.postgres import database_url


@dataclass(frozen=True)
class IndexedSymbol:
    id: int
    file_path: str
    name: str
    qualified_name: str
    kind: str
    start_line: int
    end_line: int
    code: str


class PostgresCodeIndex:
    def __init__(self, pool: Any, repo_full_name: str) -> None:
        self._pool = pool
        self.repo_full_name = repo_full_name

    @classmethod
    def from_environment(cls, repo_full_name: str) -> "PostgresCodeIndex":
        from db.postgres import build_pool

        return cls(build_pool(database_url()), repo_full_name)

    def close(self) -> None:
        close = getattr(self._pool, "close", None)
        if close is not None:
            close()

    def _rows(self, sql: str, parameters: tuple) -> list[tuple]:
        with self._pool.connection() as connection:
            return list(connection.execute(sql, parameters).fetchall())

    def find_symbols(self, name: str, file_path: str = "") -> list[IndexedSymbol]:
        sql = """
            SELECT s.id, f.path, s.name, s.qualified_name, s.kind,
                   s.start_line, s.end_line, s.code
            FROM symbols s
            JOIN files f ON f.id = s.file_id
            JOIN repos r ON r.id = f.repo_id
            WHERE r.full_name = %s
              AND (s.name = %s OR s.qualified_name = %s)
              AND (%s = '' OR f.path = %s)
            ORDER BY f.path, s.start_line, s.qualified_name
            LIMIT 10
        """
        return [
            IndexedSymbol(row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7])
            for row in self._rows(sql, (self.repo_full_name, name, name, file_path, file_path))
        ]

    def find_symbols_by_name_fragment(self, name_fragment: str) -> list[IndexedSymbol]:
        sql = """
            SELECT s.id, f.path, s.name, s.qualified_name, s.kind,
                   s.start_line, s.end_line, s.code
            FROM symbols s
            JOIN files f ON f.id = s.file_id
            JOIN repos r ON r.id = f.repo_id
            WHERE r.full_name = %s
              AND s.kind IN ('function', 'method')
              AND LOWER(s.name) LIKE %s
            ORDER BY f.path, s.start_line, s.qualified_name
            LIMIT 10
        """
        return [
            IndexedSymbol(row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7])
            for row in self._rows(sql, (self.repo_full_name, f"%{name_fragment}%"))
        ]

    def find_symbols_in_file(self, file_path: str) -> list[IndexedSymbol]:
        sql = """
            SELECT s.id, f.path, s.name, s.qualified_name, s.kind,
                   s.start_line, s.end_line, s.code
            FROM symbols s
            JOIN files f ON f.id = s.file_id
            JOIN repos r ON r.id = f.repo_id
            WHERE r.full_name = %s AND f.path = %s
            ORDER BY s.start_line, s.qualified_name
        """
        return [
            IndexedSymbol(row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7])
            for row in self._rows(sql, (self.repo_full_name, file_path))
        ]

    def _neighbors(self, symbol_ids: list[int], direction: str) -> list[IndexedSymbol]:
        if not symbol_ids:
            return []
        if direction == "callers":
            join_table, source_column, target_column = "edges", "dst_id", "src_id"
        else:
            join_table, source_column, target_column = "edges", "src_id", "dst_id"
        sql = f"""
            SELECT DISTINCT s.id, f.path, s.name, s.qualified_name, s.kind,
                   s.start_line, s.end_line, s.code
            FROM {join_table} e
            JOIN symbols s ON s.id = e.{target_column}
            JOIN files f ON f.id = s.file_id
            JOIN repos r ON r.id = f.repo_id
            WHERE r.full_name = %s
              AND e.{source_column} = ANY(%s)
              AND e.kind = 'calls'
            ORDER BY f.path, s.start_line, s.qualified_name
            LIMIT 10
        """
        return [
            IndexedSymbol(row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7])
            for row in self._rows(sql, (self.repo_full_name, symbol_ids))
        ]

    def find_callers(self, name: str, file_path: str = "") -> list[IndexedSymbol]:
        symbols = self.find_symbols(name, file_path)
        return self._neighbors([symbol.id for symbol in symbols], "callers")

    def find_callees(self, name: str, file_path: str = "") -> list[IndexedSymbol]:
        symbols = self.find_symbols(name, file_path)
        return self._neighbors([symbol.id for symbol in symbols], "callees")

    def find_tests(self, name: str) -> list[IndexedSymbol]:
        symbols = self.find_symbols(name)
        if not symbols:
            return []
        sql = """
            SELECT DISTINCT s.id, f.path, s.name, s.qualified_name, s.kind,
                   s.start_line, s.end_line, s.code
            FROM edges e
            JOIN symbols s ON s.id = e.dst_id
            JOIN files f ON f.id = s.file_id
            JOIN repos r ON r.id = f.repo_id
            WHERE r.full_name = %s
              AND e.src_id = ANY(%s)
              AND e.kind = 'tested_by'
            ORDER BY f.path, s.start_line, s.qualified_name
            LIMIT 10
        """
        return [
            IndexedSymbol(row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7])
            for row in self._rows(sql, (self.repo_full_name, [symbol.id for symbol in symbols]))
        ]


class InMemoryCodeIndex:
    def __init__(self, index) -> None:
        self._symbols: dict[tuple[str, str], IndexedSymbol] = {}
        self._callers: dict[str, set[str]] = {}
        self._callees: dict[str, set[str]] = {}
        self._tests: dict[str, set[str]] = {}
        sequence = 1
        for indexed in index.files:
            if indexed.module is None:
                continue
            for symbol in indexed.module.symbols:
                key = (indexed.path, symbol.qualified_name)
                self._symbols[key] = IndexedSymbol(
                    sequence, indexed.path, symbol.name, symbol.qualified_name, symbol.kind,
                    symbol.start_line, symbol.end_line, symbol.code,
                )
                sequence += 1
        for edge in index.resolution.edges:
            src = "::".join(edge.src)
            dst = "::".join(edge.dst)
            if edge.kind == "calls":
                self._callers.setdefault(dst, set()).add(src)
                self._callees.setdefault(src, set()).add(dst)
            elif edge.kind == "tested_by":
                self._tests.setdefault(src, set()).add(dst)

    def find_symbols_in_file(self, file_path: str) -> list[IndexedSymbol]:
        return [
            symbol for (path, _), symbol in self._symbols.items()
            if path == file_path and symbol.kind != "module"
        ]

    def find_symbols(self, name: str, file_path: str = "") -> list[IndexedSymbol]:
        matches = []
        for (path, qualified_name), symbol in self._symbols.items():
            if (symbol.name == name or qualified_name == name) and (not file_path or path == file_path):
                matches.append(symbol)
        return matches

    def find_symbols_by_name_fragment(self, name_fragment: str) -> list[IndexedSymbol]:
        fragment = name_fragment.lower()
        return [
            symbol for symbol in self._symbols.values()
            if fragment in symbol.name.lower()
        ]

    def _neighbors(self, name: str, file_path: str, neighbors: dict[str, set[str]]) -> list[IndexedSymbol]:
        symbols = self.find_symbols(name, file_path)
        keys = {"::".join((symbol.file_path, symbol.qualified_name)) for symbol in symbols}
        related = set().union(*(neighbors.get(key, set()) for key in keys))
        return [symbol for (path, qualified_name), symbol in self._symbols.items()
                if "::".join((path, qualified_name)) in related]

    def find_callers(self, name: str, file_path: str = "") -> list[IndexedSymbol]:
        return self._neighbors(name, file_path, self._callers)

    def find_callees(self, name: str, file_path: str = "") -> list[IndexedSymbol]:
        return self._neighbors(name, file_path, self._callees)

    def find_tests(self, name: str) -> list[IndexedSymbol]:
        symbols = self.find_symbols(name)
        keys = {"::".join((symbol.file_path, symbol.qualified_name)) for symbol in symbols}
        related = set().union(*(self._tests.get(key, set()) for key in keys))
        return [symbol for (path, qualified_name), symbol in self._symbols.items()
                if "::".join((path, qualified_name)) in related]
