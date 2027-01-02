"""Expose single-choice inputs on stdio, with the original operation audit."""

from dataclasses import replace

from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp.types import INVALID_PARAMS


# Never combine local and online inputs. Public writes and session exports
# stay outside these choices even when the write feature is enabled.
GROUPS = {
    "formula_local_ingredients": ("Search local ingredients or open an exact reference.", {
        "search": "formula_search_ingredients", "reference": "formula_get_ingredient_reference",
    }),
    "formula_prepare": ("Prepare local draft rows for review from one source.", {
        "text": "formula_prepare_text", "xlsx": "formula_prepare_xlsx", "document": "formula_prepare_document",
    }),
    "formula_review": ("Analyze reviewed TSV, compare versions or prepare a supplier checklist.", {
        "analyze": "formula_analyze_reviewed_tsv", "compare": "formula_compare_reviewed_tsv",
        "checklist": "formula_export_sender_checklist",
    }),
    "formula_export": ("Create a local draft label or reviewed report.", {
        "label": "formula_export_draft_label", "report": "formula_export_reviewed_report",
    }),
    "formula_public_catalog": ("Read the online public workspace or shared ingredient library.", {
        "workspaces": "formula_list_public_workspaces", "workspace": "formula_get_public_workspace",
        "ingredients": "formula_list_shared_ingredients",
    }),
}


def _nested(value, key):
    """Rebase Pydantic's local definition pointers within each input option."""
    if isinstance(value, list):
        return [_nested(item, key) for item in value]
    if not isinstance(value, dict):
        return value
    return {
        field: f"#/properties/{key}{child[1:]}"
        if field == "$ref" and isinstance(child, str) and child.startswith("#/")
        else _nested(child, key)
        for field, child in value.items()
    }


def grouped_tools(tools):
    remaining = {tool["name"]: tool for tool in tools}
    result = []
    for name, (description, choices) in GROUPS.items():
        properties = {}
        annotations = None
        output = None
        for key, target in choices.items():
            tool = remaining.pop(target)
            if properties and tool["annotations"] != annotations:
                raise ValueError("Cannot combine operations with different effects")
            annotations = tool["annotations"]
            # Titles identify original methods. Their structural result contracts must agree.
            schema = {k: v for k, v in tool["outputSchema"].items() if k != "title"}
            if properties and schema != output:
                raise ValueError("Cannot combine operations with different output schemas")
            output = schema
            properties[key] = {
                **_nested(tool["inputSchema"], key),
                "description": tool["description"],
            }
        result.append({
            "name": name,
            "description": description + " Supply exactly one named option containing its arguments.",
            "inputSchema": {
                "type": "object", "properties": properties, "additionalProperties": False,
                "minProperties": 1, "maxProperties": 1,
            },
            "outputSchema": output,
            "annotations": annotations,
        })
    return result + list(remaining.values())


def resolve_choice(name, args):
    if isinstance(args, dict) and len(args) == 1:
        key, value = next(iter(args.items()))
        target = GROUPS[name][1].get(key)
        if target and isinstance(value, dict):
            return target, value
    return None


async def present_catalog(ctx: ServerRequestContext, call_next: CallNext) -> HandlerResult:
    if ctx.method == "tools/list":
        response = await call_next(ctx)
        return {**response, "tools": grouped_tools(response["tools"])}
    params = ctx.params
    if ctx.method != "tools/call" or not isinstance(params, dict):
        return await call_next(ctx)
    name = params.get("name")
    if not isinstance(name, str) or name not in GROUPS:
        return await call_next(ctx)
    choice = resolve_choice(name, params.get("arguments"))
    if choice:
        target, value = choice
        return await call_next(replace(ctx, params={**params, "name": target, "arguments": value}))
    raise MCPError(code=INVALID_PARAMS, message="Supply exactly one supported option with its arguments.")
