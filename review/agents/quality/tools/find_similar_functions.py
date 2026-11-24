from review.agents.tools.code_graph import MAX_GRAPH_RESULTS, require_index
from review.agents.tools.tool_definition import Tool, ToolContext


MIN_NAME_CHARS = 3


# Functions whose name contains the given one ("parse_date" finds "parse_date_utc"), to spot a re-implemented helper.
def find_similar_functions(context: ToolContext, arguments: dict) -> str:
    index = require_index(context)
    name = str(arguments["name"]).strip().lower()
    if len(name) < MIN_NAME_CHARS:
        return f"Name must be at least {MIN_NAME_CHARS} characters."
    excluded_file = str(arguments.get("exclude_file", "")).strip()

    matches = sorted(
        index.find_symbols_by_name_fragment(name),
        key=lambda symbol: (symbol.file_path, symbol.start_line),
    )
    matches = [symbol for symbol in matches if symbol.file_path != excluded_file]
    if not matches:
        return f"No other function named like '{name}'."
    shown = matches[:MAX_GRAPH_RESULTS]
    lines = [
        f"- {symbol.qualified_name} ({symbol.file_path}:{symbol.start_line})\n"
        + "\n".join(symbol.code.splitlines()[:MAX_GRAPH_RESULTS])
        for symbol in shown
    ]
    if len(matches) > len(shown):
        lines.append(f"... {len(matches) - len(shown)} more not shown; use a more specific name")
    return "\n".join(lines)


FIND_SIMILAR_FUNCTIONS = Tool(
    name="find_similar_functions",
    description=(
        "List existing functions whose name contains the given text, with their code. Use it before reporting "
        "duplicated code: a new helper may already exist elsewhere in the repo."
    ),
    parameters={
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "function name or part of it, e.g. parse_date"},
            "exclude_file": {"type": "string", "description": "optional file to skip, usually the changed file"},
        },
        "required": ["name"],
    },
    run=find_similar_functions,
    requires="index",
)
