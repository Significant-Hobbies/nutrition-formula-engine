"""Read-only stdio tools for the checked-in ingredient reference catalogues."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nutrition_formula.ingredient_search import local_material, search_local_ingredients

mcp = MCPServer(
    "Nutrition Formula Ingredients",
    instructions=(
        "Use the checked-in food and chemical reference catalogues. Search matches are "
        "candidates and require confirmation. Reference records preserve their original units, "
        "source and assumptions. Unknown nutrient entries are left absent."
    ),
)
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
PROFILE_FIELDS = (
    "name", "aliases", "basis", "density_g_per_ml", "nutrients", "components", "source",
    "identity_status", "identity_note", "unlisted_nutrients_are_zero",
)


@mcp.tool(annotations=READ_ONLY, structured_output=True)
def formula_search_ingredients(
    query: str,
    kind: Literal["all", "food", "chemical"] = "all",
    limit: int = 8,
) -> dict[str, object]:
    """Find candidate ingredient identities in the versioned local reference catalogues."""
    query = query.strip()
    if not 1 <= len(query) <= 150:
        raise ToolError("Enter an ingredient search term of 1 to 150 characters.")
    if not 1 <= limit <= 8:
        raise ToolError("Limit must be between 1 and 8.")
    return search_local_ingredients(query, kind, limit)


@mcp.tool(annotations=READ_ONLY, structured_output=True)
def formula_get_ingredient_reference(
    material_id: str,
    kind: Literal["food", "chemical"] = "food",
) -> dict[str, object]:
    """Get one exact ingredient profile with its original basis, values, and source."""
    if not 1 <= len(material_id) <= 150:
        raise ToolError("Enter a material ID of 1 to 150 characters.")
    material = local_material(material_id, kind)
    if material is None:
        raise ToolError("No local reference matches that material ID and catalogue.")
    return {
        "material_id": material_id,
        "catalog": kind,
        "profile": {field: material[field] for field in PROFILE_FIELDS if field in material},
    }


if __name__ == "__main__":
    mcp.run(transport="stdio")
