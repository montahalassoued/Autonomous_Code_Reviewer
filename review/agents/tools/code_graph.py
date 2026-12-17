from review.agents.tools.tool_definition import Tool, ToolContext


# 10 results x 15 lines stays under the tool output cap, so a result is never cut mid-function.
MAX_GRAPH_RESULTS = 10
MAX_CODE_LINES_PER_RESULT = 15


def require_index(context: ToolContext):
    if context.code_index is None:
        raise RuntimeError("no PostgreSQL code index is available in this review")
    return context.code_index


def _neighbours(context: ToolContext, arguments: dict, direction: str) -> str:
    name = str(arguments["name"])
    file_path = str(arguments.get("file_path") or "").strip()
    index = require_index(context)
    if not index.find_symbols(name, file_path):
        return f"No function named '{name}' in the PostgreSQL code index."
    related = (index.find_callers(name, file_path) if direction == "callers"
               else index.find_callees(name, file_path))
    if not related:
        return f"No {direction} of '{name}' found."
    return "\n".join(
        f"- {symbol.qualified_name} ({symbol.file_path}:{symbol.start_line})\n"
        + "\n".join(symbol.code.splitlines()[:MAX_CODE_LINES_PER_RESULT])
        for symbol in related
    )


def find_callers(context: ToolContext, arguments: dict) -> str:
    return _neighbours(context, arguments, "callers")


def find_callees(context: ToolContext, arguments: dict) -> str:
    return _neighbours(context, arguments, "callees")


FUNCTION_NAME_PARAMETERS = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "description": "function or Class.method name, e.g. login or AuthService.login"},
        "file_path": {
            "type": ["string", "null"],
            "description": "optional file of that function, when the name is ambiguous; omit or use null when unknown",
        },
    },
    "required": ["name"],
}

FIND_CALLERS = Tool(
    name="find_callers",
    description="List the functions that call the given function, with their code. Use it to check who breaks when a signature or return value changes.",
    parameters=FUNCTION_NAME_PARAMETERS,
    run=find_callers,
    requires="index",
)

FIND_CALLEES = Tool(
    name="find_callees",
    description="List the functions the given function calls, with their code. Use it to check what can return None or raise.",
    parameters=FUNCTION_NAME_PARAMETERS,
    run=find_callees,
    requires="index",
)
