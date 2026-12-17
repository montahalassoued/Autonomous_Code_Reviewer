from types import SimpleNamespace

import pytest

from langfuse.api.commons.errors import NotFoundError

from eval.review_harness.langfuse_dataset import (
    DATASET_NAME,
    dataset_item_output,
    dataset_output_evaluations,
    run_dataset_experiment,
    sync_dataset_items,
)


class FakeDatasetItem:
    def __init__(self, case_id: str) -> None:
        self.metadata = {"case_id": case_id}


class FakeLangfuseClient:
    def __init__(self, items: list[FakeDatasetItem], dataset_missing: bool = False) -> None:
        self.dataset = SimpleNamespace(items=items)
        self.dataset_missing = dataset_missing
        self.created_datasets = []
        self.created_items = []

    def get_dataset(self, name: str):
        assert name == DATASET_NAME
        if self.dataset_missing:
            raise NotFoundError({"message": "Dataset not found"})
        return self.dataset

    def create_dataset(self, **fields):
        self.created_datasets.append(fields)

    def create_dataset_item(self, **fields):
        item = FakeDatasetItem(fields["metadata"]["case_id"])
        self.created_items.append((fields, item))
        return item

    def run_experiment(self, **fields):
        outputs = []
        for item in fields["data"]:
            output = fields["task"](item=item)
            evaluations = fields["evaluators"][0](output=output)
            outputs.append((output, evaluations))
        return SimpleNamespace(experiment_url="https://langfuse.example/experiment", outputs=outputs, **fields)


def test_sync_dataset_items_creates_missing_cases_and_reuses_existing_items():
    existing = FakeDatasetItem("already-present")
    client = FakeLangfuseClient([existing])
    cases = [
        {"id": "already-present"},
        {"id": "new-case", "diff_text": "patch", "files": ["app.py"], "expected_issues": [], "tags": ["logic"]},
    ]

    items = sync_dataset_items(client, cases)

    assert items["already-present"] is existing
    assert items["new-case"] is client.created_items[0][1]
    assert client.created_items[0][0]["input"] == {"diff": "patch", "files": ["app.py"]}
    assert client.created_items[0][0]["expected_output"] == {"issues": []}
    print("OK - golden cases are synchronized to Langfuse without duplicating existing items")


def test_sync_dataset_items_creates_dataset_when_missing():
    client = FakeLangfuseClient([], dataset_missing=True)
    cases = [{
        "id": "new-case",
        "diff_text": "patch",
        "files": ["app.py"],
        "expected_issues": [],
    }]

    items = sync_dataset_items(client, cases)

    assert client.created_datasets == [{
        "name": DATASET_NAME,
        "description": "Golden pull requests for whole-review evaluation.",
    }]
    assert items["new-case"] is client.created_items[0][1]
    print("OK - a missing Langfuse dataset is created before its items")


def test_sync_dataset_items_propagates_non_not_found_errors():
    class FailedLangfuseClient(FakeLangfuseClient):
        def get_dataset(self, name: str):
            raise RuntimeError("Langfuse unavailable")

    client = FailedLangfuseClient([])

    with pytest.raises(RuntimeError, match="Langfuse unavailable"):
        sync_dataset_items(client, [])

    assert not client.created_datasets
    print("OK - Langfuse errors other than dataset-not-found are not hidden")


def test_dataset_experiment_runs_task_and_scores_review_and_context():
    client = FakeLangfuseClient([])
    item = FakeDatasetItem("golden-case")
    items = {"golden-case": item}
    cases = [{"id": "golden-case"}]
    output = {
        "score": 0.8,
        "precision": 0.75,
        "recall": 1.0,
        "strict_recall": 0.5,
        "markdown": "review output",
        "trace_id": "original-review-trace",
        "context_metrics": {"precision": 0.6, "recall": 0.9},
    }

    experiment = run_dataset_experiment(
        client,
        items,
        cases,
        lambda *, item: output,
        run_name="structural-run-1",
        mode="structural",
    )

    assert experiment.experiment_url == "https://langfuse.example/experiment"
    assert experiment.outputs[0][0]["trace_id"] == "original-review-trace"
    assert {score["name"]: score["value"] for score in experiment.outputs[0][1]} == {
        "review_score": 0.8,
        "review_precision": 0.75,
        "review_recall": 1.0,
        "review_strict_recall": 0.5,
        "context_precision": 0.6,
        "context_recall": 0.9,
    }


def test_dataset_item_output_contains_review_and_context_results():
    records = [{
        "agent": "review",
        "score": 0.8,
        "precision": 0.75,
        "recall": 1.0,
        "strict_recall": 0.5,
        "markdown": "review output",
        "context_metrics": {"precision": 0.6, "recall": 0.9},
    }]

    output = dataset_item_output(records)

    assert output["markdown"] == "review output"
    assert output["context_metrics"]["recall"] == 0.9
    assert {score["name"]: score["value"] for score in dataset_output_evaluations(output=output)} == {
        "review_score": 0.8,
        "review_precision": 0.75,
        "review_recall": 1.0,
        "review_strict_recall": 0.5,
        "context_precision": 0.6,
        "context_recall": 0.9,
    }
    print("OK - Langfuse dataset outputs expose review and structural-context metrics")


def test_dataset_experiment_rejects_empty_case_selection():
    with pytest.raises(ValueError, match="At least one review case"):
        run_dataset_experiment(
            FakeLangfuseClient([]),
            {},
            [],
            lambda **_kwargs: {},
            run_name="empty",
            mode="structural",
        )
    print("OK - empty selections are rejected before calling Langfuse")


def test_dataset_evaluator_skips_quota_stop_placeholders():
    assert dataset_output_evaluations(output={"stopped": "daily quota exhausted"}) == []
    print("OK - quota-stop placeholders do not create misleading evaluation scores")
