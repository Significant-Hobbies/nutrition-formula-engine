import sys
import tempfile
import unittest
from pathlib import Path

from mcp import Client, StdioServerParameters


class IngredientMCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_catalogue_functions_over_stdio(self):
        server_path = Path(__file__).resolve().with_name("server.py")
        with tempfile.TemporaryDirectory() as cwd:
            transport = StdioServerParameters(
                command=sys.executable, args=["-B", str(server_path)], cwd=cwd,
            )
            async with Client(transport) as client:
                tools = (await client.list_tools()).tools
                self.assertEqual({tool.name for tool in tools}, {
                    "formula_search_ingredients", "formula_get_ingredient_reference",
                })

                found = await client.call_tool("formula_search_ingredients", {
                    "query": "granulated sugar", "kind": "food", "limit": 1,
                })
                self.assertFalse(found.is_error, found.content)
                self.assertTrue(found.structured_content["confirmation_required"])
                self.assertEqual(found.structured_content["candidates"][0]["material_id"],
                                 "granulated_sugar")

                water = await client.call_tool("formula_get_ingredient_reference", {
                    "material_id": "water", "kind": "food",
                })
                self.assertFalse(water.is_error, water.content)
                self.assertEqual(water.structured_content["profile"]["nutrients"], {})
                self.assertIn("reference", water.structured_content["profile"]["source"])

                for tool, args, message in [
                    (
                        "formula_get_ingredient_reference", {"material_id": "../../output"},
                        "No local reference matches",
                    ),
                    ("formula_search_ingredients", {"query": "   "}, "Enter an ingredient"),
                    ("formula_search_ingredients", {"query": "sugar", "limit": 9}, "Limit must be"),
                ]:
                    result = await client.call_tool(tool, args)
                    self.assertTrue(result.is_error, result.content)
                    self.assertIn(message, result.content[0].text)
