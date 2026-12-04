import json
import unittest
from email.message import Message
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from mcp.server.mcpserver.exceptions import ToolError

import public_formulas as source

FORMULA = "8d6bd8fd-fabc-460b-bfcd-be536c634527"
OTHER = "2b9740d3-223c-4cd1-8596-952f0ba41116"


class PublicFormulaTests(unittest.TestCase):
    def test_list_retains_public_fields_and_validates_pagination(self):
        rows = [
            {"formula_id": formula, "current_version": index, "product_name": f"Formula {index}",
             "file_name": "example.tsv", "access_token": "must-not-be-returned"}
            for index, formula in enumerate([FORMULA, OTHER], 1)
        ]
        with patch.object(source, "_fetch_public_json", return_value={"workspaces": rows}) as fetch:
            result = source.list_public_formulas(1, 0)
            fetch.assert_called_once_with("/api/formulas")
            self.assertEqual(result["total"], 2)
            self.assertEqual(result["next_offset"], 1)
            self.assertEqual(result["workspaces"][0]["formula_id"], FORMULA)
            self.assertNotIn("access_token", result["workspaces"][0])
            self.assertIsNone(source.list_public_formulas(1, 1)["next_offset"])
            with self.assertRaises(ToolError):
                source.list_public_formulas(0, 0)

    def test_history_and_exact_version_are_pinned_to_the_requested_workspace(self):
        metadata = {"version": 2, "report_fingerprint": "public-fingerprint", "delta": []}
        history = {"formula_id": FORMULA, "current_version": 2,
                   "versions": [{**metadata, "access_token": "strip"}]}
        exact = {"formula_id": FORMULA, **metadata, "report": {"energy": {"value": None}},
                 "normalized_input": {"rows": []}, "access_token": "strip"}
        with patch.object(source, "_fetch_public_json", side_effect=[history, exact]) as fetch:
            self.assertEqual(source.get_public_formula(FORMULA, None)["versions"], [metadata])
            record = source.get_public_formula(FORMULA, 2)
            self.assertEqual(record["record"]["report"], exact["report"])
            self.assertNotIn("access_token", record["record"])
            self.assertTrue(record["source"].endswith(f"/{FORMULA}/versions/2"))
            self.assertEqual([call.args[0] for call in fetch.call_args_list], [
                f"/api/formulas/{FORMULA}", f"/api/formulas/{FORMULA}/versions/2",
            ])
        with patch.object(source, "_fetch_public_json", return_value={**exact, "formula_id": OTHER}):
            with self.assertRaisesRegex(ToolError, "different workspace"):
                source.get_public_formula(FORMULA, 2)
        with patch.object(source, "_fetch_public_json") as fetch:
            with self.assertRaises(ToolError):
                source.get_public_formula("../other", 2)
            with self.assertRaises(ToolError):
                source.get_public_formula(FORMULA, True)
            fetch.assert_not_called()

    def test_saved_ingredient_pages_retain_versions_aliases_and_sources(self):
        profile = {
            "id": "water", "version": "exact-version", "name": "Water", "kind": "food",
            "status": "active", "aliases": ["Water", "Aqua"],
            "source": {"kind": "reference_database", "reference": "Original source"},
        }
        with patch.object(source, "_fetch_public_json", return_value={
            "profiles": [{**profile, "internal_field": "strip"}, {**profile, "id": "other"}],
        }) as fetch:
            page = source.list_public_ingredients(1, 0)
            fetch.assert_called_once_with("/api/ingredients")
            self.assertEqual(page["profiles"], [profile])
            self.assertEqual(page["total"], 2)
            self.assertEqual(page["next_offset"], 1)
            self.assertIsNone(source.list_public_ingredients(1, 1)["next_offset"])

        with patch.object(source, "_fetch_public_json", return_value={"profiles": [{**profile, "aliases": "Water"}]}):
            with self.assertRaisesRegex(ToolError, "invalid saved profile"):
                source.list_public_ingredients(1, 0)
        with patch.object(source, "_fetch_public_json") as fetch:
            with self.assertRaises(ToolError):
                source.list_public_ingredients(1, -1)
            fetch.assert_not_called()

    def test_fetch_is_anonymous_get_and_rejects_redirects_and_overlong_bodies(self):
        class Response(BytesIO):
            status = 200
            headers = Message()
            headers["Content-Type"] = "application/json"

        with patch.object(source._opener, "open", return_value=Response(b'{"workspaces": []}')) as open_url:
            self.assertEqual(source._fetch_public_json(source.COLLECTION), {"workspaces": []})
            request = open_url.call_args.args[0]
            self.assertEqual(request.full_url, source.ORIGIN + source.COLLECTION)
            self.assertEqual(request.get_method(), "GET")
            for key in ("Authorization", "Cookie"):
                self.assertIsNone(request.get_header(key))
        self.assertIsNone(source.RejectRedirects().redirect_request(None, None, 302, "", {}, "https://example.org"))
        with patch.object(source, "MAX_RESPONSE_BYTES", 6), patch.object(
            source._opener, "open", return_value=Response(json.dumps({"workspaces": []}).encode())
        ):
            with self.assertRaisesRegex(ToolError, "size limit"):
                source._fetch_public_json(source.COLLECTION)
        with patch.object(source._opener, "open", side_effect=HTTPError(source.ORIGIN, 404, "", {}, None)):
            with self.assertRaisesRegex(ToolError, "was not found"):
                source._fetch_public_json(source.COLLECTION)
