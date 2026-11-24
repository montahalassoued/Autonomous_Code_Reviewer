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


def build_context(code_index, diff: str, max_chars: int | None = None) -> ContextBuildResult:
    diff_lines = map_diff_lines(diff)
    blocks_by_id: dict[str, ContextBlock] = {}
    for file_path, lines in diff_lines.items():
        for symbol in code_index.find_symbols_in_file(file_path):
            if not any(symbol.start_line <= line <= symbol.end_line for line in lines.added):
                continue
            block = ContextBlock(
                node_id=f"{symbol.file_path}::{symbol.qualified_name}",
                file_path=redact_for_llm(symbol.file_path),
                qualified_name=symbol.qualified_name,
                start_line=symbol.start_line,
                end_line=symbol.end_line,
                reason="Changed symbol",
                code=redact_for_llm(symbol.code),
            )
            blocks_by_id[block.node_id] = block
    changed_blocks = list(blocks_by_id.values())
    for block in changed_blocks:
        name = block.qualified_name.split(".")[-1]
        for symbol in code_index.find_callers(name, block.file_path):
            neighbor = ContextBlock(
                node_id=f"{symbol.file_path}::{symbol.qualified_name}",
                file_path=redact_for_llm(symbol.file_path),
                qualified_name=symbol.qualified_name,
                start_line=symbol.start_line,
                end_line=symbol.end_line,
                reason=f"Caller of {block.qualified_name}",
                code=redact_for_llm(symbol.code),
            )
            blocks_by_id.setdefault(neighbor.node_id, neighbor)
        for symbol in code_index.find_callees(name, block.file_path):
            neighbor = ContextBlock(
                node_id=f"{symbol.file_path}::{symbol.qualified_name}",
                file_path=redact_for_llm(symbol.file_path),
                qualified_name=symbol.qualified_name,
                start_line=symbol.start_line,
                end_line=symbol.end_line,
                reason=f"Callee of {block.qualified_name}",
                code=redact_for_llm(symbol.code),
            )
            blocks_by_id.setdefault(neighbor.node_id, neighbor)
    ordered = _ordered_blocks(blocks_by_id)
    rendered, selected_blocks, omitted = _render_blocks(ordered, max_chars or max_context_chars())
    return ContextBuildResult(tuple(ordered), selected_blocks, omitted, rendered)
