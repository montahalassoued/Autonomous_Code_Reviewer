from code_index.ast_parser import parse_file
from code_index.knowledge_graph import build_knowledge_graph
from review.context.context_builder import build_context


SOURCE = '''def validate_user(user):
    return user is not None


def load_user(user_id):
    user = fetch_user(user_id)
    return validate_user(user)


def fetch_user(user_id):
    return {"id": user_id}


def unrelated():
    return "not selected"
'''

DIFF = """diff --git a/users.py b/users.py
--- a/users.py
+++ b/users.py
@@ -4,3 +4,4 @@
 def load_user(user_id):
+    user = fetch_user(user_id)
     return validate_user(user)
"""


def build_test_graph():
    return build_knowledge_graph(parse_file("users.py", SOURCE))


def test_context_selects_changed_symbol_and_one_hop_relationships():
    result = build_context(build_test_graph(), DIFF)

    names = {block.qualified_name for block in result.blocks}
    assert names == {"load_user", "validate_user", "fetch_user"}
    assert "Changed symbol: load_user" in result.rendered
    assert "Caller of" not in result.rendered
    assert "Callee of load_user" in result.rendered


def test_context_deduplicates_a_symbol_reached_by_multiple_relationships():
    result = build_context(build_test_graph(), DIFF)

    assert len(result.blocks) == len({block.node_id for block in result.blocks})
    assert sum(block.qualified_name == "validate_user" for block in result.blocks) == 1


def test_context_respects_the_character_budget_and_reports_omissions():
    result = build_context(build_test_graph(), DIFF, max_chars=120)

    assert len(result.rendered) <= 120
    assert result.omitted_blocks > 0
