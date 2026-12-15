import json
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mcp import Client, StdioServerParameters, types
from mcp.shared.exceptions import MCPError

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
from nutrition_formula.upload_analysis import analyze_formula_upload
from nutrition_formula.versioning import InMemoryFormulaRepository, VersionConflictError

CONTENTS = "Item\tQuantity\tUnit\nFINISHED BATCH\t100\tg\nSugar\t20\tg\nWater\t80\tg\n"
SAVE = "formula_save_public_version"
RESTORE = "formula_restore_public_version"


class LoopbackWorkspace:
    def __init__(self):
        self.repository = InMemoryFormulaRepository()
        self.tokens = {}
        self.posts = []
        self.decline = False
        self.conflict_after_confirmation = False
        self.redirect = False

    def dispatch(self, method, path, payload):
        parts = path.strip("/").split("/")
        if parts[:2] != ["api", "formulas"]:
            return 404, {}
        if method == "GET":
            formula_id = parts[2]
            token = self.tokens.get(formula_id)
            if token is None:
                return 404, {}
            if len(parts) == 3:
                return 200, self.repository.history(formula_id, token)
            if len(parts) == 5 and parts[3] == "versions":
                return 200, self.repository.get_version(formula_id, token, int(parts[4]))
            return 404, {}
        self.posts.append((path, payload))
        if self.conflict_after_confirmation:
            return 409, {"error": "stale after confirmation"}
        if self.redirect:
            return 302, {}
        if len(parts) == 4:
            formula_id = parts[2]
            token = self.tokens[formula_id]
            if parts[3] == "restore":
                version = self.repository.restore(
                    formula_id=formula_id, access_token=token,
                    expected_version=payload["expected_version"], target_version=payload["target_version"],
                )
                return 200, {"version": version}
        report = analyze_formula_upload(payload["contents"], payload["file_name"])
        if len(parts) == 2:
            version = self.repository.create(file_name=payload["file_name"], contents=payload["contents"], report=report)
            self.tokens[version["formula_id"]] = version.pop("access_token")
            return 201, {"version": version}
        version = self.repository.append(
            formula_id=formula_id, access_token=token, expected_version=payload["expected_version"],
            file_name=payload["file_name"], contents=payload["contents"], report=report,
            cause="formula_corrected",
        )
        return 200, {"version": version}


class PublicWorkspaceWriteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.workspace = LoopbackWorkspace()
        controller = self.workspace

        class Handler(BaseHTTPRequestHandler):
            def reply(self, method, payload):
                try:
                    status, body = controller.dispatch(method, self.path, payload)
                except VersionConflictError:
                    status, body = 409, {"error": "stale"}
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                if status == 302:
                    self.send_header("Location", "/redirected")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                self.reply("GET", {})

            def do_POST(self):
                self.reply("POST", json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

            def log_message(self, *_args):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.worker = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.worker.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.confirmations = []

    def transport(self, *, enabled=True, allowed=""):
        runner = (
            "import asyncio,sys; sys.path.insert(0,'mcp'); import server; "
            "import public_formulas,public_workspace_writes; "
            "public_formulas.ORIGIN=public_workspace_writes.ORIGIN=sys.argv[1]; "
            "asyncio.run(server.run_stdio())"
        )
        return StdioServerParameters(
            command=sys.executable,
            args=["-B", "-c", runner, f"http://127.0.0.1:{self.http.server_port}"],
            cwd=str(REPO),
            env={
                "FORMULA_ENABLE_PUBLIC_WORKSPACE_WRITES": "1" if enabled else "0",
                "FORMULA_PUBLIC_WORKSPACE_IDS": allowed,
            },
        )

    async def confirm(self, _context, request):
        self.confirmations.append(request.message)
        if self.workspace.decline:
            return types.ElicitResult(action="decline")
        return types.ElicitResult(action="accept", content={"publish": True})

    async def test_save_append_and_restore_emit_only_the_approved_loopback_writes(self):
        async with Client(self.transport(), elicitation_callback=self.confirm) as client:
            created = await client.call_tool(SAVE, {"file_name": "reviewed.tsv", "contents": CONTENTS})
            self.assertFalse(created.is_error, created.content)
            formula_id = created.structured_content["formula_id"]
            self.assertEqual(created.structured_content["version"], 1)
            self.assertNotIn("access_token", created.structured_content)
            self.assertNotIn(CONTENTS, self.confirmations[0])
            self.assertIn("public", self.confirmations[0])
            appended = await client.call_tool(SAVE, {
                "file_name": "updated.tsv", "contents": CONTENTS.replace("20", "25"),
                "formula_id": formula_id, "expected_version": 1,
            })
            self.assertFalse(appended.is_error, appended.content)
            self.assertEqual(appended.structured_content["version"], 2)
            restored = await client.call_tool(RESTORE, {
                "formula_id": formula_id, "expected_version": 2, "target_version": 1,
            })
            self.assertFalse(restored.is_error, restored.content)
            self.assertEqual(restored.structured_content["version"], 3)
            self.assertEqual(restored.structured_content["cause"], "restored_from_v1")
            self.assertEqual(restored.structured_content["input_fingerprint"], created.structured_content["input_fingerprint"])
            self.assertEqual(len(self.confirmations), 3)
            self.assertEqual([path for path, _ in self.workspace.posts], [
                "/api/formulas", f"/api/formulas/{formula_id}/versions", f"/api/formulas/{formula_id}/restore",
            ])

        async with Client(self.transport(), elicitation_callback=self.confirm) as next_client:
            blocked = await next_client.call_tool(RESTORE, {
                "formula_id": formula_id, "expected_version": 3, "target_version": 1,
            })
            self.assertTrue(blocked.is_error)
            self.assertEqual(len(self.confirmations), 3)
            self.assertEqual(len(self.workspace.posts), 3)

        async with Client(self.transport(allowed=formula_id), elicitation_callback=self.confirm) as owner:
            stale = await owner.call_tool(RESTORE, {
                "formula_id": formula_id, "expected_version": 2, "target_version": 1,
            })
            self.assertTrue(stale.is_error)
            self.assertEqual(len(self.confirmations), 3)
            self.workspace.conflict_after_confirmation = True
            conflict = await owner.call_tool(RESTORE, {
                "formula_id": formula_id, "expected_version": 3, "target_version": 1,
            })
            self.assertTrue(conflict.is_error)
            self.assertIn("version changed", conflict.content[0].text)
            self.assertEqual(len(self.workspace.posts), 4)

    async def test_disabled_declined_and_unsupported_confirmation_cannot_publish(self):
        async with Client(self.transport(enabled=False)) as client:
            self.assertNotIn(SAVE, {tool.name for tool in (await client.list_tools()).tools})
        async with Client(self.transport()) as client:
            with self.assertRaisesRegex(MCPError, "form elicitation capability"):
                await client.call_tool(SAVE, {"file_name": "draft.tsv", "contents": CONTENTS})
        self.workspace.decline = True
        async with Client(self.transport(), elicitation_callback=self.confirm) as client:
            declined = await client.call_tool(SAVE, {"file_name": "draft.tsv", "contents": CONTENTS})
            self.assertTrue(declined.is_error)
            self.assertRegex(declined.content[0].text, r"(?i)declin|cancel")
            path = await client.call_tool(SAVE, {"file_name": "../draft.tsv", "contents": CONTENTS})
            self.assertTrue(path.is_error)
            self.assertEqual(len(self.confirmations), 1)
        self.assertEqual(self.workspace.posts, [])

    async def test_unconfirmed_http_result_does_not_follow_redirect_or_retry(self):
        self.workspace.redirect = True
        async with Client(self.transport(), elicitation_callback=self.confirm) as client:
            arguments = {"file_name": "draft.tsv", "contents": CONTENTS}
            moved = await client.call_tool(SAVE, arguments)
            self.assertTrue(moved.is_error)
            self.assertIn("outcome could not be confirmed", moved.content[0].text)
            replayed = await client.call_tool(SAVE, arguments)
            self.assertTrue(replayed.is_error)
            self.assertIn("already attempted", replayed.content[0].text)
        self.assertEqual([path for path, _ in self.workspace.posts], ["/api/formulas"])

    async def test_legacy_client_requires_and_can_submit_confirmation(self):
        async with Client(self.transport(), mode="legacy", elicitation_callback=self.confirm) as client:
            created = await client.call_tool(SAVE, {"file_name": "legacy.tsv", "contents": CONTENTS})
            self.assertFalse(created.is_error, created.content)
            self.assertEqual(created.structured_content["version"], 1)
        self.assertEqual(len(self.confirmations), 1)
        self.assertEqual(len(self.workspace.posts), 1)
