import argparse
import json
from pathlib import Path

from code_index.ast_parser import parse_file
from code_index.knowledge_graph import build_knowledge_graph
from review.context.context_builder import build_context
from review.context.context_metrics import measure_context


DEFAULT_CASES = Path(__file__).parent / "dataset" / "context_quality_cases.json"


def load_cases(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


def evaluate_case(case: dict) -> dict:
    functions = []
    for file_path, source in case["files"].items():
        functions.extend(parse_file(file_path, source))

    result = build_context(build_knowledge_graph(functions), case["diff"])
    metrics = measure_context(
        result.selected_blocks,
        set(case["expected_symbols"]),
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
    parser = argparse.ArgumentParser(description="Measure deterministic repository-context selection.")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES)
    arguments = parser.parse_args()
    records = [evaluate_case(case) for case in load_cases(arguments.cases)]
    print(format_report(records))


if __name__ == "__main__":
    main()
