# Nutrition Formula Engine MCP

This local stdio server exposes seven read-only tools backed by the same
reference catalogues and calculation engine as the application. Search
returns up to eight candidate identities. Reference lookup requires an exact
material ID and returns the original source, measurement basis, and recorded
nutrient values with their original units.

The food-composition tool accepts exact checked-in USDA food IDs and water.
Supply quantities as decimal strings in grams. You can also supply measured
final batch mass and serving mass. Results include ingredient sources and
the known contribution for each nutrient, with missing values left unknown.
Pass up to five exact IDs in `explain_nutrients` to see the calculation
engine's ingredient contributions, quantities, source bases, and units for
those nutrients.

Use `formula_analyze_reviewed_tsv` for the full formula review and report.
Supply the reviewed `Item`, `Quantity`, and `Unit` TSV with `FINISHED BATCH`
as the first data row. The tool uses the web application's report engine and
preserves unresolved identities, assumptions, reported ranges, and source
provenance. Exact local material IDs can be supplied for caller-confirmed
aliases in the current report.

Use `formula_compare_reviewed_tsv` to compare two reviewed drafts and their
confirmed aliases. It returns changed components, coverage and report
fingerprints. Compare drafts on the same measurement basis. An unresolved
ingredient can leave a lower bound visible. The numerical change is omitted
when either side is partial.

Use `formula_list_public_workspaces` to browse the public records from
Recent Formulas. `formula_get_public_workspace` lists recorded versions or
opens one exact saved report, including its input and report fingerprints,
engine version, reported values, reviewed decisions, and source links.
Both tools read the public online workspace. Device-local formulas, editing,
external provider lookups, and ingredient writes remain in the application.

Use Python 3.12 or newer and uv. Configure the MCP client with `uv` as the
command and these arguments:

```text
run --locked --project /absolute/path/to/nutrition-formula-engine/mcp python /absolute/path/to/nutrition-formula-engine/mcp/server.py
```

From the repository root, verify the actual stdio server with
`uv run --locked --project mcp python -B -m unittest discover -s mcp`.
