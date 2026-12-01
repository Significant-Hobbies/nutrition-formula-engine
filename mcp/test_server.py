import sys
import tempfile
import unittest
from decimal import Decimal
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
                    "formula_calculate_food_composition",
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

                composition = await client.call_tool("formula_calculate_food_composition", {
                    "ingredients": [
                        {"material_id": "granulated_sugar", "grams": "30"},
                        {"material_id": "water", "grams": "70"},
                    ],
                    "final_mass_grams": "80",
                    "serving_grams": "40",
                })
                self.assertFalse(composition.is_error, composition.content)
                report = composition.structured_content
                self.assertEqual(report["input_mass_g"], "100")
                self.assertEqual(report["final_mass_g"], "80")
                self.assertEqual(report["final_mass_basis"], "caller_supplied")
                energy = next(row for row in report["nutrients"] if row["id"] == "energy")
                self.assertEqual(energy["known_total_batch"], "116.1")
                self.assertEqual(energy["known_per_100_g"], "145.125")
                self.assertEqual(energy["known_per_serving"], "58.05")
                self.assertEqual(energy["status"], "complete")
                self.assertNotIn("contributions", energy)
                self.assertIn("USDA FoodData Central",
                              report["ingredient_sources"][0]["source"]["reference"])

                explained = await client.call_tool("formula_calculate_food_composition", {
                    "ingredients": [
                        {"material_id": "granulated_sugar", "grams": "30"},
                        {"material_id": "water", "grams": "70"},
                    ],
                    "final_mass_grams": "80",
                    "serving_grams": "40",
                    "explain_nutrients": ["energy"],
                })
                self.assertFalse(explained.is_error, explained.content)
                explained_rows = explained.structured_content["nutrients"]
                self.assertEqual(
                    [row["id"] for row in explained_rows if "contributions" in row],
                    ["energy"],
                )
                explained_energy = next(row for row in explained_rows if row["id"] == "energy")
                contributions = explained_energy["contributions"]
                self.assertIn("granulated_sugar", {row["material_id"] for row in contributions})
                self.assertEqual(
                    sum(Decimal(row["total_batch"]) for row in contributions),
                    Decimal(explained_energy["known_total_batch"]),
                )
                self.assertEqual(
                    sum(Decimal(row["per_serving"]) for row in contributions),
                    Decimal(explained_energy["known_per_serving"]),
                )

                cocoa = await client.call_tool("formula_calculate_food_composition", {
                    "ingredients": [{"material_id": "cocoa_powder", "grams": "25"}],
                })
                self.assertFalse(cocoa.is_error, cocoa.content)
                self.assertEqual(cocoa.structured_content["final_mass_basis"], "ingredient_total")
                unknown = [
                    row for row in cocoa.structured_content["nutrients"]
                    if row["coverage_percent"] == "0"
                ]
                self.assertTrue(unknown)
                self.assertTrue(all(row["known_total_batch"] is None for row in unknown))

                for tool, args, message in [
                    (
                        "formula_calculate_food_composition",
                        {"ingredients": [{"material_id": "lysine_hcl_pure_assumed", "grams": "10"}]},
                        "Choose an exact checked-in USDA food reference",
                    ),
                    (
                        "formula_calculate_food_composition",
                        {"ingredients": [{"material_id": "water", "grams": "1e1000"}]},
                        "positive decimal string",
                    ),
                    (
                        "formula_calculate_food_composition",
                        {"ingredients": [{"material_id": "water", "grams": "20"}],
                         "explain_nutrients": ["unknown-nutrient"]},
                        "Use exact nutrient IDs",
                    ),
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
