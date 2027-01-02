import json
import sys
import unittest
from pathlib import Path

from mcp import Client, StdioServerParameters

from mcp.shared.exceptions import MCPError
from session_audit import FormulaSessionAudit

SERVER = Path(__file__).resolve().with_name("server.py")
EXPORT = "formula_export_session_audit"


class SessionAuditTests(unittest.IsolatedAsyncioTestCase):
    async def test_stdio_audit_exports_only_activity_from_the_current_session(self):
        transport = StdioServerParameters(command=sys.executable, args=["-B", str(SERVER)])
        async with Client(transport) as client:
            initial = (await client.call_tool(EXPORT, {})).structured_content
            with_note = await client.call_tool("formula_prepare", {"text": {
                "contents": "Sugar 4.5 g\nWater 10 mL\nPRIVATE_FORMULA_NOTE",
            }})
            self.assertEqual(with_note.structured_content["status"], "draft")
            correction = await client.call_tool("formula_prepare_text", {
                "contents": "PRIVATE_SOURCE 2 oz",
            })
            self.assertEqual(correction.structured_content["status"], "needs_correction")
            failed = await client.call_tool("formula_get_ingredient_reference", {
                "material_id": "PRIVATE_INGREDIENT_ID",
            })
            self.assertTrue(failed.is_error)
            unknown = await client.call_tool("PRIVATE_UNREGISTERED_TOOL", {})
            self.assertTrue(unknown.is_error)
            with self.assertRaisesRegex(MCPError, "exactly one"):
                await client.call_tool("formula_prepare", {"PRIVATE_UNKNOWN_OPTION": {}})
            exported = await client.call_tool(EXPORT, {})
            self.assertFalse(exported.is_error)
            audit = exported.structured_content
            self.assertEqual(audit["schema_version"], 1)
            self.assertEqual(audit["session_id"], initial["session_id"])
            self.assertEqual(audit["event_count"], 6)
            entries = audit["events"]
            self.assertEqual([entry["sequence"] for entry in entries], list(range(1, 7)))
            self.assertEqual(entries[0]["type"], "audit_log_downloaded")
            self.assertEqual(entries[5]["details"], {"event_count_before_download": 5})
            self.assertEqual([entry["details"]["status"] for entry in entries[1:5]], [
                "completed", "needs_correction", "failed", "failed",
            ])
            self.assertEqual([entry["details"]["tool"] for entry in entries[1:5]], [
                "formula_prepare_text", "formula_prepare_text", "formula_get_ingredient_reference", "formula_prepare",
            ])
            for entry in entries[1:5]:
                self.assertEqual(set(entry["details"]), {"tool", "status", "duration_ms"})
                self.assertGreaterEqual(entry["details"]["duration_ms"], 0)
            self.assertNotIn("PRIVATE_", json.dumps(audit))
            self.assertNotIn("4.5 g", json.dumps(audit))

        async with Client(transport) as client:
            fresh = (await client.call_tool(EXPORT, {})).structured_content
            self.assertNotEqual(fresh["session_id"], audit["session_id"])
            self.assertEqual(fresh["event_count"], 1)
            self.assertEqual(fresh["events"][0]["details"], {"event_count_before_download": 0})

    def test_export_retains_the_latest_500_events(self):
        audit = FormulaSessionAudit(set())
        for _ in range(505):
            snapshot = audit.export()
        self.assertEqual(snapshot["event_count"], 500)
        self.assertEqual(snapshot["events"][0]["sequence"], 6)
        self.assertEqual(snapshot["events"][-1]["sequence"], 505)
