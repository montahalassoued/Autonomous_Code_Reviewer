from dataclasses import dataclass

from review.context.context_builder import ContextBlock


@dataclass(frozen=True)
class ContextMetrics:
    precision: float
    recall: float
    selected_count: int
    relevant_selected: int
    expected_count: int
    omitted_relevant: int
    duplicate_count: int
    omitted_blocks: int
    rendered_chars: int


def context_block_key(block: ContextBlock) -> str:
    return f"{block.file_path}::{block.qualified_name}"


def measure_context(
    selected_blocks: tuple[ContextBlock, ...],
    expected_keys: set[str],
    omitted_blocks: int,
    rendered_chars: int,
) -> ContextMetrics:
    keys = [context_block_key(block) for block in selected_blocks]
    unique_keys = set(keys)
    relevant_selected = len(unique_keys & expected_keys)

    precision = relevant_selected / len(unique_keys) if unique_keys else 0.0
    recall = relevant_selected / len(expected_keys) if expected_keys else 1.0
    omitted_relevant = len(expected_keys - unique_keys)

    return ContextMetrics(
        precision=precision,
        recall=recall,
        selected_count=len(unique_keys),
        relevant_selected=relevant_selected,
        expected_count=len(expected_keys),
        omitted_relevant=omitted_relevant,
        duplicate_count=len(keys) - len(unique_keys),
        omitted_blocks=omitted_blocks,
        rendered_chars=rendered_chars,
    )
