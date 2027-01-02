import json
import unittest

from jsonschema import Draft202012Validator
from mcp.server.context import ServerRequestContext

from server import mcp
from tool_catalog import GROUPS, grouped_tools, present_catalog


class ToolCatalogTests(unittest.IsolatedAsyncioTestCase):
    async def test_choices_preserve_operation_identity_inputs_and_effects(self):
        raw = {
            tool.name: tool.model_dump(by_alias=True, mode="json", exclude_none=True)
            for tool in await mcp.list_tools()
        }
        listed = {tool["name"]: tool for tool in grouped_tools(raw.values())}
        self.assertEqual(len(listed), 7)  # The audit export is registered at startup.
        seen = []
        for name, tool in listed.items():
            if name not in GROUPS:
                self.assertEqual(tool, raw[name])
                seen.append(name)
                continue
            Draft202012Validator.check_schema(tool["inputSchema"])
            validator = Draft202012Validator(tool["inputSchema"])
            options = tool["inputSchema"]["properties"]
            self.assertEqual(set(options), set(GROUPS[name][1]))
            for key, schema in options.items():
                target = GROUPS[name][1][key]
                seen.append(target)
                self.assertEqual(tool["annotations"], raw[target]["annotations"])
                self.assertEqual(tool["outputSchema"], {
                    k: v for k, v in raw[target]["outputSchema"].items() if k != "title"
                })
                # Resolve each definition referenced from a nested option.
                for definition in schema.get("$defs", {}):
                    list(validator.evolve(schema={"$ref": f"#/properties/{key}/$defs/{definition}"}).iter_errors({}))
                restored = json.loads(json.dumps(schema).replace(f"#/properties/{key}/", "#/"))
                self.assertEqual(restored.pop("description"), raw[target]["description"])
                self.assertEqual(restored, raw[target]["inputSchema"])
                args = {"fixture": False, "offset": 0}
                expected = {"name": target, "arguments": args, "_meta": {"fixture": 1}}
                calls = []

                async def dispatch(ctx):
                    calls.append(ctx.params)
                    return {"unchanged": True}

                for params in (expected, {**expected, "name": name, "arguments": {key: args}}):
                    ctx = ServerRequestContext(
                        session=None, lifespan_context={}, protocol_version="2025-11-25",
                        method="tools/call", params=params,
                    )
                    self.assertEqual(await present_catalog(ctx, dispatch), {"unchanged": True})
                self.assertEqual(calls, [expected, expected])
        self.assertCountEqual(seen, raw.keys())
