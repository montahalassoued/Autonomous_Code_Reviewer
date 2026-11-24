from review.context.context_builder import build_context
from review.context.context_metrics import context_block_key, measure_context
from code_index.code_indexer import build_index
from code_index.postgres_context import InMemoryCodeIndex
from eval.context_quality import evaluate_golden_case
from eval.review_harness.case_builder import load_review_cases


SOURCE = '''def validate_user(user):
    return user is not None


def load_user(user_id):
    return validate_user(fetch_user(user_id))


def fetch_user(user_id):
    return {"id": user_id}


def unrelated():
    return True
'''

DIFF = """diff --git a/users.py b/users.py
--- a/users.py
+++ b/users.py
@@ -5,2 +5,3 @@
 def load_user(user_id):
+    return validate_user(fetch_user(user_id))
"""


def test_context_metrics_report_precision_recall_and_duplicates(tmp_path):
    (tmp_path / "users.py").write_text(SOURCE, encoding="utf-8")
    result = build_context(InMemoryCodeIndex(build_index(str(tmp_path))), DIFF)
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


def test_real_golden_case_has_labeled_context():
    case = next(
        case for case in load_review_cases()
        if case["id"] == "sec_sql_injection_search"
    )

    metrics = evaluate_golden_case(case)

    assert metrics["id"] == "sec_sql_injection_search"
    assert metrics["expected_count"] == 2
    assert metrics["relevant_selected"] >= 1
