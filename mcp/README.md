# Nutrition Formula Engine MCP

This local stdio server exposes eight tools by default, covering sixteen operations backed by the same
reference catalogues and calculation engine as the application. Search
returns up to eight candidate identities. Reference lookup requires an exact
material ID and returns the original source, measurement basis, and recorded
nutrient values with their original units.

For a grouped tool, send one named option with its arguments. For example,
call `formula_prepare` with `{"text":{"contents":"Sugar 4.5 g"}}`.
The dotted names below refer to the option under a tool. Cached callers can
still use the original names. The audit records the operation performed.

Use `formula_local_ingredients.search` for local candidates and
`formula_local_ingredients.reference` for an exact material.

The food-composition tool accepts exact checked-in USDA food IDs and water.
Supply quantities as decimal strings in grams. You can also supply measured
final batch mass and serving mass. Results include ingredient sources and
the known contribution for each nutrient, with missing values left unknown.
Pass up to five exact IDs in `explain_nutrients` to see the calculation
engine's ingredient contributions, quantities, source bases, and units for
those nutrients.

Use `formula_prepare.text` to turn pasted formula text, CSV, TSV, or JSON
into draft rows with source evidence, unparsed notes, and canonical TSV.
The default basis and dose volume match the app's 15 mL dose. Set
`input_basis` to `batch` for a production batch. A batch quantity declared
in the input takes precedence. If a source row needs a correction, the tool
returns the parser's message and any recovered rows. Review the values
before sending the TSV to the analysis tool.

Use `formula_prepare.xlsx` with base64-encoded workbook bytes to prepare the
first worksheet, including its row coordinates and original cells. The
workbook may be up to 2 MiB before base64 encoding. The same dose and batch
options apply. This tool uses the repository's locked Node dependencies.

Use `formula_prepare.document` with base64-encoded PDF, PNG, JPEG, WebP,
or BMP bytes. It returns draft rows, source page or line numbers, and OCR
confidence where available. Up to eight PDF pages and 2 MiB of file bytes
are accepted. Scans use the installed English OCR model locally.

Use `formula_review.analyze` for the full formula review and report.
Supply the reviewed `Item`, `Quantity`, and `Unit` TSV with `FINISHED BATCH`
as the first data row. The tool uses the web application's report engine and
preserves unresolved identities, assumptions, reported ranges, and source
provenance. Exact local material IDs can be supplied for caller-confirmed
aliases in the current report.

Use `formula_review.compare` to compare two reviewed drafts and their
confirmed aliases. It returns changed components, coverage and report
fingerprints. Compare drafts on the same measurement basis. An unresolved
ingredient can leave a lower bound visible. The numerical change is omitted
when either side is partial.

Use `formula_export.label` to turn reviewed TSV and a serving size into a
printable HTML or PDF draft. HTML is returned inline. Set `output_format`
to `pdf` to print the same draft in local Chrome or Chromium and receive a
file link, size, and SHA-256 checksum. The PDF is stored in a private
temporary folder. Move it out of that folder to keep it. Set
`FORMULA_CHROMIUM_PATH` if Chrome or Chromium is elsewhere. Choose `serving`
or `100` for the amount column. Both use per-serving reference percentages and
retain unresolved ingredients and lower bounds. Optional product details use
the [label editor field names](../public/label-details.js). Confirm label rows
with their one-based `formula_rows` positions and exact material IDs from the
analysis tool. This export uses Node.js 22 or newer on the server's PATH.

Use `formula_review.checklist` to prepare the application's supplier
checklist from reviewed TSV. It returns plain text and structured readiness
and includes missing assays, composition, finished yield and declarations.
Leave the serving size blank if it still needs confirmation.

Use `formula_export.report` to download the browser's edited report
as JSON or Markdown. Pass label details, ingredient confirmations, input basis,
and row-aligned source evidence from the prepared draft as applicable. The report
includes label review, readiness, and source notes. When you request an eligible
assumption estimate, JSON also carries the original calculation. The response links
to a private temporary file on the machine running the server.

Use `formula_browse_case_studies` to review the same public label comparisons
shown on the Case Studies page. Browse by product or source, or pass an exact
published `product` to open one case. Results retain the evidence date,
declared and calculated values, source links, assumptions, and units. This
reads the bundled public evidence without requesting an external service.

Use `formula_public_catalog.workspaces` to browse the public records from
Recent Formulas. `formula_public_catalog.workspace` lists recorded versions or
opens one exact saved report, including its input and report fingerprints,
engine version, reported values, reviewed decisions, and source links.
Both options read the public online workspace. Device-local formulas, editing,
external provider lookups, and ingredient writes remain in the application.

Use `formula_public_catalog.ingredients` to browse the active public ingredient
library. Results include saved aliases, immutable version identifiers and original
sources. Use `next_offset` to advance through the shared library. Ingredients
saved in a single browser are available in that browser's ingredient library.

Use `formula_export_session_audit` to export this Codex connection's activity
as JSON. The log holds up to 500 recent events in memory for the current
local session. It includes tool names, outcomes, and timing. Formula inputs,
file paths, and tool results stay out of the log. Reconnecting starts a new
session.

To offer public saving and restoration, set
`FORMULA_ENABLE_PUBLIC_WORKSPACE_WRITES=1` in the local client configuration.
Use a client that presents MCP form confirmations. The save tool can create
a workspace or append to one created during the same connection. To allow
changes to an existing workspace, add its exact UUID to the comma-separated
`FORMULA_PUBLIC_WORKSPACE_IDS` list.

`formula_save_public_version` publishes reviewed TSV and any supplied
source evidence. `formula_restore_public_version` creates a fresh version
from a saved one. Both request confirmation for the exact change. Appends
and restores require the current version number. Check Recent Formulas
before retrying an unconfirmed result.

Use Python 3.12 or newer and uv. Configure the MCP client with `uv` as the
command and these arguments:

```text
run --locked --project /absolute/path/to/nutrition-formula-engine/mcp python /absolute/path/to/nutrition-formula-engine/mcp/server.py
```

From the repository root, verify the actual stdio server with
`uv run --locked --project mcp python -B -m unittest discover -s mcp`.
