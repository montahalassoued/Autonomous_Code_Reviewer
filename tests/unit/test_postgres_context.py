from code_index.postgres_context import IndexedSymbol, PostgresCodeIndex


class FakeConnection:
    def __init__(self, rows: list[tuple]) -> None:
        self.rows = rows
        self.calls: list[tuple[str, tuple]] = []

    def execute(self, sql: str, parameters: tuple):
        self.calls.append((sql, parameters))
        return FakeResult(self.rows)


class FakeResult:
    def __init__(self, rows: list[tuple]) -> None:
        self.rows = rows

    def fetchall(self) -> list[tuple]:
        return self.rows


class FakePool:
    def __init__(self, rows: list[tuple]) -> None:
        self.connection_instance = FakeConnection(rows)

    def connection(self):
        return FakeConnectionContext(self.connection_instance)


class FakeConnectionContext:
    def __init__(self, connection: FakeConnection) -> None:
        self.connection = connection

    def __enter__(self) -> FakeConnection:
        return self.connection

    def __exit__(self, exc_type, exc, traceback) -> None:
        return None


def symbol_row(symbol_id: int = 7, file_path: str = "shop/orders.py",
               name: str = "checkout", qualified_name: str = "checkout") -> tuple:
    return (symbol_id, file_path, name, qualified_name, "function", 10, 20, "def checkout():\n    pass")


def test_postgres_context_finds_callers_by_repository_and_symbol():
    rows = [symbol_row(42, "shop/orders.py", "checkout", "checkout")]
    pool = FakePool(rows)
    index = PostgresCodeIndex(pool, "owner/shop")

    symbols = index.find_callers("checkout", "shop/api.py")

    assert [symbol.qualified_name for symbol in symbols] == ["checkout"]
    sql, parameters = pool.connection_instance.calls[-1]
    assert "r.full_name = %s" in sql
    assert "e.kind = 'calls'" in sql
    assert parameters == ("owner/shop", [42])
    print("OK - PostgreSQL caller lookup is scoped to the repository")


def test_postgres_context_returns_typed_symbols():
    pool = FakePool([symbol_row()])
    index = PostgresCodeIndex(pool, "owner/shop")

    symbols = index.find_symbols("checkout", "shop/orders.py")

    assert isinstance(symbols[0], IndexedSymbol)
    assert symbols[0].file_path == "shop/orders.py"
    assert symbols[0].start_line == 10
    print("OK - PostgreSQL rows become typed indexed symbols")


def test_symbols_in_file_excludes_module_rows():
    pool = FakePool([symbol_row()])
    index = PostgresCodeIndex(pool, "owner/shop")

    index.find_symbols_in_file("shop/orders.py")

    sql, parameters = pool.connection_instance.calls[-1]
    assert "s.kind <> 'module'" in sql
    assert parameters == ("owner/shop", "shop/orders.py")
    print("OK - context selection only receives symbols with source code")
