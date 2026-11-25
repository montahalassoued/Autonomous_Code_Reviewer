from code_index.postgres_context import IndexedSymbol
from review.context.context_builder import build_context
from review.context.context_metrics import context_block_key, measure_context


DIFF = """diff --git a/users.py b/users.py
--- a/users.py
+++ b/users.py
@@ -5,2 +5,3 @@
 def load_user(user_id):
+    return validate_user(fetch_user(user_id))
"""


class QueryResultIndex:
    def find_symbols_in_file(self, file_path: str) -> list[IndexedSymbol]:
        if file_path != "users.py":
            return []
        return [IndexedSymbol(1, "users.py", "load_user", "load_user", "function", 5, 6,
                              "def load_user(user_id):\n    return validate_user(fetch_user(user_id))")]

    def find_callers(self, name: str, file_path: str = "") -> list[IndexedSymbol]:
        return []

    def find_callees(self, name: str, file_path: str = "") -> list[IndexedSymbol]:
        if name != "load_user":
            return []
        return [
            IndexedSymbol(2, "users.py", "validate_user", "validate_user", "function", 1, 2,
                          "def validate_user(user):\n    return user is not None"),
            IndexedSymbol(3, "users.py", "fetch_user", "fetch_user", "function", 9, 10,
                          "def fetch_user(user_id):\n    return {'id': user_id}"),
        ]


def test_context_metrics_report_precision_recall_and_duplicates():
    result = build_context(QueryResultIndex(), DIFF)
    result_keys = {context_block_key(block) for block in result.selected_blocks}

    metrics = measure_context(
        result.selected_blocks,
        {"users.py::load_user", "users.py::validate_user", "users.py::fetch_user"},
        result.omitted_blocks,
        len(result.rendered),
    )

    assert result_keys == {"users.py::load_user", "users.py::validate_user", "users.py::fetch_user"}
    assert metrics.precision == 1.0
    assert metrics.recall == 1.0
    assert metrics.omitted_relevant == 0
    assert metrics.duplicate_count == 0
