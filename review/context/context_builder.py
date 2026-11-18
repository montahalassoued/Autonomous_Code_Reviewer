from dataclasses import dataclass
import os

from review.diff.diff_line_map import map_diff_lines
from review.safety.secret_redactor import redact_for_llm


DEFAULT_MAX_CONTEXT_CHARS = 24_000
CONTEXT_PRIORITY = {
    "changed": 0,
    "caller": 1,
    "callee": 2,
}


@dataclass(frozen=True)
class ContextBlock:
    node_id: str
    file_path: str
    qualified_name: str
    start_line: int
    end_line: int
    reason: str
    code: str

    @property
    def key(self) -> str:
        return self.node_id

    @property
    def rendered(self) -> str:
        return (
            f"## {self.reason}: {self.qualified_name}\n"
            f"Source: {self.file_path}:{self.start_line}-{self.end_line}\n"
            f"{self.code}"
        )


@dataclass(frozen=True)
class ContextBuildResult:
    blocks: tuple[ContextBlock, ...]
    selected_blocks: tuple[ContextBlock, ...]
    omitted_blocks: int
    rendered: str


def max_context_chars() -> int:
    value = os.environ.get("REVIEW_MAX_CONTEXT_CHARS", "").strip()
    return int(value) if value.isdigit() and int(value) > 0 else DEFAULT_MAX_CONTEXT_CHARS


def _function(graph, node_id: str):
    return graph.nodes[node_id]["function"]


def _overlaps_changed_lines(function, changed_lines: set[int]) -> bool:
    return any(function.start_line <= line <= function.end_line for line in changed_lines)


def _changed_nodes(graph, diff: str) -> list[str]:
    diff_lines = map_diff_lines(diff)
    nodes = []
    for node_id in graph.nodes:
        function = _function(graph, node_id)
        changed_lines = diff_lines.get(function.file_path)
        if changed_lines and _overlaps_changed_lines(function, changed_lines.added):
            nodes.append(node_id)
    return sorted(nodes)


def _add_block(blocks: dict[str, ContextBlock], graph, node_id: str, reason: str) -> None:
    if node_id in blocks:
        return
    function = _function(graph, node_id)
    blocks[node_id] = ContextBlock(
        node_id=node_id,
        file_path=redact_for_llm(function.file_path),
        qualified_name=function.qualified_name,
        start_line=function.start_line,
        end_line=function.end_line,
        reason=reason,
        code=redact_for_llm(function.code),
    )


def _collect_blocks(graph, diff: str) -> dict[str, ContextBlock]:
    blocks: dict[str, ContextBlock] = {}
    changed_nodes = _changed_nodes(graph, diff)

    for node_id in changed_nodes:
        _add_block(blocks, graph, node_id, "Changed symbol")

    for node_id in changed_nodes:
        for caller_id in sorted(graph.predecessors(node_id)):
            _add_block(blocks, graph, caller_id, f"Caller of {_function(graph, node_id).qualified_name}")
        for callee_id in sorted(graph.successors(node_id)):
            _add_block(blocks, graph, callee_id, f"Callee of {_function(graph, node_id).qualified_name}")

    return blocks


def _ordered_blocks(blocks: dict[str, ContextBlock]) -> list[ContextBlock]:
    def priority(block: ContextBlock) -> tuple[int, str]:
        kind = "changed" if block.reason == "Changed symbol" else (
            "caller" if block.reason.startswith("Caller of ") else "callee"
        )
        return CONTEXT_PRIORITY[kind], block.node_id

    return sorted(blocks.values(), key=priority)


def _render_blocks(blocks: list[ContextBlock], max_chars: int) -> tuple[str, tuple[ContextBlock, ...], int]:
    rendered: list[str] = []
    selected: list[ContextBlock] = []
    used = 0
    omitted = 0
    for block in blocks:
        text = block.rendered
        separator = "\n\n" if rendered else ""
        if used + len(separator) + len(text) > max_chars:
            omitted += 1
            continue
        rendered.append(text)
        selected.append(block)
        used += len(separator) + len(text)
    return "\n\n".join(rendered), tuple(selected), omitted


def build_context(graph, diff: str, max_chars: int | None = None) -> ContextBuildResult:
    blocks = _ordered_blocks(_collect_blocks(graph, diff))
    rendered, selected_blocks, omitted = _render_blocks(blocks, max_chars or max_context_chars())
    return ContextBuildResult(tuple(blocks), selected_blocks, omitted, rendered)
