# Nutrition Formula Engine ingredient MCP

This local stdio server exposes two read-only tools for the same checked-in
ingredient reference catalogues used by the local search engine. Search
returns up to eight candidate identities. Reference lookup requires an exact
material ID and returns the original source, measurement basis, and recorded
nutrient values with their original units.

The server uses only the public checked-in reference catalogues. Formula
analysis, saved formulas, external provider lookups and ingredient writes
remain in the application.

Use Python 3.12 or newer and uv. Configure the MCP client with `uv` as the
command and these arguments:

```text
run --locked --project /absolute/path/to/nutrition-formula-engine/mcp python /absolute/path/to/nutrition-formula-engine/mcp/server.py
```

From the repository root, verify the actual stdio server with
`uv run --locked --project mcp python -B -m unittest discover -s mcp`.
