import argparse
import json
import shutil
import tempfile
from pathlib import Path

from dotenv import load_dotenv

from eval.review_harness.case_builder import FIXTURE_REPO, apply_edits, load_review_cases
from eval.review_harness.postgres_index_fixture import PostgresIndexFixture
from review.context.context_builder import build_context
from review.context.context_metrics import measure_context


DEFAULT_CASES = Path(__file__).parent / "dataset" / "context_quality_cases.json"


def load_cases(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


def evaluate_case(case: dict, index_fixture: PostgresIndexFixture) -> dict:
    with tempfile.TemporaryDirectory() as directory:
        repo = Path(directory) / "context_repo"
        repo.mkdir()
        for file_path, source in case["files"].items():
            target = repo / file_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(source, encoding="utf-8")
        result = build_context(index_fixture.index_repository(repo), case["diff"])
    metrics = measure_context(
        result.selected_blocks,
        set(case["expected_symbols"]),
        result.omitted_blocks,
        len(result.rendered),
    )
    return {"id": case["id"], **metrics.__dict__}


def evaluate_golden_case(case: dict, index_fixture: PostgresIndexFixture) -> dict:
    expected_symbols = set(case.get("context_expected_symbols", []))
    if not expected_symbols:
        return {}

    with tempfile.TemporaryDirectory() as directory:
        repo = Path(directory) / "review_repo"
        shutil.copytree(FIXTURE_REPO, repo)
        edited_files = apply_edits(case["id"], case["edits"], repo)
        for file_path, (_, edited_source) in edited_files.items():
            target = repo / file_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(edited_source, encoding="utf-8")

        result = build_context(index_fixture.index_repository(repo), case["diff_text"])

    metrics = measure_context(
        result.selected_blocks,
        expected_symbols,
        result.omitted_blocks,
        len(result.rendered),
    )
    return {"id": case["id"], **metrics.__dict__}


def format_report(records: list[dict]) -> str:
    lines = ["# Context quality", ""]
    lines.append("| case | precision | recall | selected | relevant | omitted relevant | duplicates | omitted blocks | rendered chars |")
    lines.append("|---|---|---|---|---|---|---|---|---|")
    for record in records:
        lines.append(
            f"| {record['id']} | {record['precision']:.2f} | {record['recall']:.2f} | "
            f"{record['selected_count']} | {record['relevant_selected']} | {record['omitted_relevant']} | "
            f"{record['duplicate_count']} | {record['omitted_blocks']} | {record['rendered_chars']} |"
        )
    return "\n".join(lines)


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Measure deterministic repository-context selection.")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    arguments = parser.parse_args()
    with PostgresIndexFixture() as index_fixture:
        records = [evaluate_case(case, index_fixture) for case in load_cases(arguments.cases)]
        golden_cases = [
            case for case in load_review_cases()
            if case.get("context_expected_symbols")
        ]
        records.extend(evaluate_golden_case(case, index_fixture) for case in golden_cases)
    print(format_report(records))


if __name__ == "__main__":
    main()
