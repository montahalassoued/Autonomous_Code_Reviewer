from typing import Any, Callable

from langfuse.api.commons.errors import NotFoundError


DATASET_NAME = "review-eval-golden-prs"


def sync_dataset_items(client: Any, cases: list[dict]) -> dict[str, Any]:
    try:
        dataset_items = client.get_dataset(DATASET_NAME).items
    except NotFoundError:
        client.create_dataset(
            name=DATASET_NAME,
            description="Golden pull requests for whole-review evaluation.",
        )
        dataset_items = []
    items_by_case = {}
    for item in dataset_items:
        metadata = getattr(item, "metadata", None) or {}
        case_id = metadata.get("case_id")
        if case_id:
            items_by_case[case_id] = item
    for case in cases:
        if case["id"] in items_by_case:
            continue
        item = client.create_dataset_item(
            dataset_name=DATASET_NAME,
            input={"diff": case["diff_text"], "files": case["files"]},
            expected_output={"issues": case["expected_issues"]},
            metadata={"case_id": case["id"], "tags": case.get("tags", [])},
        )
        if item is None:
            raise RuntimeError(f"Langfuse did not return the dataset item for case {case['id']}")
        items_by_case[case["id"]] = item
    return items_by_case


def dataset_item_output(records: list[dict]) -> dict:
    review = next(record for record in records if record["agent"] == "review")
    output = {
        key: review.get(key)
        for key in ("score", "precision", "recall", "strict_recall", "error", "markdown", "trace_id")
    }
    context_metrics = review.get("context_metrics")
    if context_metrics is not None:
        output["context_metrics"] = context_metrics
    return output


def dataset_output_evaluations(*, output: dict, **_kwargs: Any) -> list[dict]:
    if output.get("stopped"):
        return []
    evaluations = []
    for key in ("score", "precision", "recall", "strict_recall"):
        value = output.get(key)
        if value is not None:
            evaluations.append({"name": f"review_{key}", "value": float(value)})
    context_metrics = output.get("context_metrics")
    if context_metrics is not None:
        evaluations.extend([
            {"name": "context_precision", "value": float(context_metrics["precision"])},
            {"name": "context_recall", "value": float(context_metrics["recall"])},
        ])
    return evaluations


def run_dataset_experiment(
    client: Any,
    items_by_case: dict[str, Any],
    cases: list[dict],
    task: Callable,
    run_name: str,
    mode: str,
) -> Any:
    if not cases:
        raise ValueError("At least one review case is required for a Langfuse experiment")
    missing_cases = [case["id"] for case in cases if case["id"] not in items_by_case]
    if missing_cases:
        raise RuntimeError(f"Langfuse dataset is missing review cases: {', '.join(missing_cases)}")
    return client.run_experiment(
        name="Autonomous code reviewer evaluation",
        run_name=run_name,
        description="Whole-review evaluation of the production graph and deterministic scorers.",
        data=[items_by_case[case["id"]] for case in cases],
        task=task,
        evaluators=[dataset_output_evaluations],
        max_concurrency=1,
        metadata={"mode": mode},
    )
