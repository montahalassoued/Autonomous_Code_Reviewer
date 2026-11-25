from code_index.postgres_context import IndexedSymbol
from review.context.context_builder import build_context


DIFF = """diff --git a/users.py b/users.py
--- a/users.py
+++ b/users.py
@@ -4,3 +4,4 @@
 def load_user(user_id):
+    user = fetch_user(user_id)
     return validate_user(user)
"""


class QueryResultIndex:
    def __init__(self) -> None:
        self.changed = IndexedSymbol(1, "users.py", "load_user", "load_user", "function", 5, 7,
                                     "def load_user(user_id):\n    user = fetch_user(user_id)\n    return validate_user(user)")
        self.fetch_user = IndexedSymbol(2, "users.py", "fetch_user", "fetch_user", "function", 13, 14,
                                       "def fetch_user(user_id):\n    return {'id': user_id}")
        self.validate_user = IndexedSymbol(3, "users.py", "validate_user", "validate_user", "function", 1, 2,
                                           "def validate_user(user):\n    return user is not None")

    def find_symbols_in_file(self, file_path: str) -> list[IndexedSymbol]:
        return [self.changed] if file_path == "users.py" else []

    def find_callers(self, name: str, file_path: str = "") -> list[IndexedSymbol]:
        return []

    def find_callees(self, name: str, file_path: str = "") -> list[IndexedSymbol]:
        if name == "load_user":
            return [self.fetch_user, self.validate_user, self.validate_user]
        return []


def test_context_selects_changed_symbol_and_one_hop_relationships():
    result = build_context(QueryResultIndex(), DIFF)

    names = {block.qualified_name for block in result.blocks}
    assert names == {"load_user", "validate_user", "fetch_user"}
    assert "Changed symbol: load_user" in result.rendered
    assert "Caller of" not in result.rendered
    assert "Callee of load_user" in result.rendered


def test_context_deduplicates_a_symbol_reached_by_multiple_relationships():
    result = build_context(QueryResultIndex(), DIFF)

    assert len(result.blocks) == len({block.node_id for block in result.blocks})
    assert sum(block.qualified_name == "validate_user" for block in result.blocks) == 1


def test_context_respects_the_character_budget_and_reports_omissions():
    result = build_context(QueryResultIndex(), DIFF, max_chars=120)

    assert len(result.rendered) <= 120
    assert result.omitted_blocks > 0
