"""Local stdio tools for ingredient references, formulation, and saved public workspaces."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from base64 import b64decode, b64encode
from binascii import Error as Base64Error
from decimal import Decimal, DecimalException, Subnormal, localcontext
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import Annotated, Literal, NotRequired, TypedDict
from zipfile import BadZipFile, ZIP_DEFLATED, ZIP_STORED, ZipFile
from zlib import error as ZipCompressionError

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, ResourceLink, TextContent, ToolAnnotations

from label_pdf import LabelPDFError, print_label_pdf
from public_formulas import get_public_formula, list_public_formulas, list_public_ingredients
from session_audit import FormulaSessionAudit
from tool_catalog import present_catalog

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from nutrition_formula.engine import CalculationError, calculate
from nutrition_formula.http_api import validate_accepted_aliases
from nutrition_formula.ingredient_search import DATA_ROOT, local_material, search_local_ingredients
from nutrition_formula.tsv import MAX_INGREDIENTS, MAX_UPLOAD_BYTES, FormulaUploadError
from nutrition_formula.upload_analysis import analyze_formula_upload
from nutrition_formula.versioning import fingerprint, report_delta

mcp = MCPServer(
    "Nutrition Formula Ingredients",
    instructions=(
        "Use the checked-in food and chemical reference catalogues. Search matches are "
        "candidates and require confirmation. Reference records preserve their original units, "
        "source and assumptions. Calculate food composition using exact USDA material IDs "
        "or the checked-in water reference. Prepare pasted text, JSON, a worksheet, a PDF, or an image as draft rows for review. "
        "Use the reviewed TSV tool for the web app's "
        "full composition report and ingredient review. Unknown nutrient values stay unknown. "
        "Export reviewed TSV as a printable draft or the browser's Markdown and JSON reports. "
        "Browse published case studies with exact source links and original comparisons. "
        "Public workspace reads use the deployed formula catalogue and its recorded report versions. "
        "Export the current local MCP session's tool activity as a privacy-preserving audit log."
    ),
)
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=False)
MAX_BINARY_INPUT_BYTES = 2 * 1024 * 1024
MAX_REPORT_BYTES = 8_000_000
MAX_XLSX_INFLATED_BYTES = 16 * 1024 * 1024
MAX_XLSX_ENTRIES = 128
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


class FoodIngredient(TypedDict):
    material_id: str
    grams: str


class ReviewedIngredientAlias(TypedDict):
    alias: str
    material_id: str


class ReviewedFormula(TypedDict):
    contents: str
    accepted_aliases: NotRequired[list[ReviewedIngredientAlias]]


class ConfirmedFormulaRow(TypedDict):
    row_number: int
    material_id: str


def _prepare_formula_input(
    contents: str, input_basis: str, dose_volume_ml: str, *, input_format: str,
) -> dict[str, object]:
    if len(dose_volume_ml) > 25:
        raise ToolError("Supply a dose volume of at most 25 characters.")
    preparer = Path(__file__).resolve().with_name("prepare-input.mjs")
    payload = {
        "contents": contents, "inputBasis": input_basis, "doseVolume": dose_volume_ml,
        "inputFormat": input_format, "maxRows": MAX_INGREDIENTS + 1, "maxBytes": MAX_UPLOAD_BYTES,
    }
    document = input_format in ("pdf", "image")
    node_memory = ["--max-old-space-size=256"] if document else (
        ["--max-old-space-size=128"] if input_format == "xlsx" else []
    )
    try:
        process = subprocess.run(
            ["node", *node_memory, str(preparer)], input=json.dumps(payload), encoding="utf-8",
            capture_output=True, check=True, timeout=120 if document else 20,
        )
        result = json.loads(process.stdout)
    except FileNotFoundError as error:
        raise ToolError("Formula preparation needs Node.js 22 or later on the MCP server PATH.") from error
    except (subprocess.SubprocessError, json.JSONDecodeError) as error:
        raise ToolError("The local formula parser could not prepare the input.") from error
    if "error" in result:
        raise ToolError(result["error"])
    return result


@mcp.tool(annotations=READ_ONLY, structured_output=True)
def formula_prepare_text(
    contents: str,
    input_basis: Literal["dose", "batch"] = "dose",
    dose_volume_ml: str = "15",
) -> dict[str, object]:
    """Prepare pasted formula text, CSV, TSV, or JSON as editable draft rows.

    Uses the application's parser and returns canonical draft TSV, row-level
    source evidence, and any unparsed notes. Inspect the rows before analysis.
    """
    try:
        byte_count = len(contents.encode("utf-8"))
    except UnicodeError as error:
        raise ToolError("Supply UTF-8 formula text.") from error
    if byte_count > MAX_UPLOAD_BYTES:
        raise ToolError(f"Supply at most {MAX_UPLOAD_BYTES} bytes of formula text.")
    return _prepare_formula_input(contents, input_basis, dose_volume_ml, input_format="text")


def _base64_file_bytes(contents_base64: str, label: str) -> bytes:
    if len(contents_base64) > 4 * ((MAX_BINARY_INPUT_BYTES + 2) // 3):
        raise ToolError(f"Supply {label} of at most 2 MiB.")
    try:
        contents = b64decode(contents_base64, validate=True)
    except (Base64Error, ValueError) as error:
        raise ToolError("Supply the file bytes as base64.") from error
    if len(contents) > MAX_BINARY_INPUT_BYTES:
        raise ToolError(f"Supply {label} of at most 2 MiB.")
    return contents


def _checked_xlsx(contents_base64: str) -> str:
    contents = _base64_file_bytes(contents_base64, "an XLSX workbook")
    buffer = BytesIO()
    try:
        with ZipFile(BytesIO(contents)) as workbook:
            entries = workbook.infolist()
            if len(entries) > MAX_XLSX_ENTRIES or sum(item.file_size for item in entries) > MAX_XLSX_INFLATED_BYTES:
                raise ToolError("The XLSX workbook expands beyond the local parser's limits.")
            names = {item.filename for item in entries}
            if "[Content_Types].xml" not in names or len(names) != len(entries):
                raise ToolError("Supply a valid XLSX workbook with unique archive entries.")
            # Repack only bytes read under the limits so both ZIP readers see the
            # same entry sizes and compression metadata.
            with ZipFile(buffer, "w", compression=ZIP_DEFLATED, compresslevel=1) as checked:
                for item in entries:
                    path = PurePosixPath(item.filename)
                    if (
                        path.is_absolute() or ".." in path.parts or "\\" in item.filename
                        or item.flag_bits & 1 or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                    ):
                        raise ToolError("Use an ordinary, unencrypted XLSX workbook.")
                    if not item.is_dir():
                        checked.writestr(item.filename, workbook.read(item))
    except (BadZipFile, OSError, EOFError, ZipCompressionError) as error:
        raise ToolError("The XLSX archive could not be read.") from error
    return b64encode(buffer.getvalue()).decode("ascii")


@mcp.tool(annotations=READ_ONLY, structured_output=True)
def formula_prepare_xlsx(
    contents_base64: str,
    input_basis: Literal["dose", "batch"] = "dose",
    dose_volume_ml: str = "15",
) -> dict[str, object]:
    """Prepare the first worksheet of a caller-supplied XLSX workbook for review.

    Supply file bytes as base64, up to 2 MiB before encoding. Returns draft TSV,
    original worksheet row coordinates, and any rows that need correction.
    """
    checked = _checked_xlsx(contents_base64)
    return _prepare_formula_input(checked, input_basis, dose_volume_ml, input_format="xlsx")


@mcp.tool(annotations=READ_ONLY, structured_output=True)
def formula_prepare_document(
    contents_base64: str,
    document_type: Literal["pdf", "image"],
    input_basis: Literal["dose", "batch"] = "dose",
    dose_volume_ml: str = "15",
) -> dict[str, object]:
    """Prepare a PDF or PNG, JPEG, WebP, or BMP formula for review.

    Pass file bytes as base64, up to 2 MiB before encoding. Use up to eight PDF
    pages. Text is extracted locally, with local English OCR for scanned pages
    and images. Draft rows preserve source coordinates and OCR evidence.
    """
    data = _base64_file_bytes(contents_base64, "a document")
    if document_type == "pdf" and b"%PDF-" not in data[:1024]:
        raise ToolError("Supply a readable PDF document.")
    return _prepare_formula_input(contents_base64, input_basis, dose_volume_ml, input_format=document_type)


@mcp.tool(annotations=READ_ONLY, structured_output=True)
def formula_analyze_reviewed_tsv(
    contents: str,
    file_name: str = "reviewed-formula.tsv",
    accepted_aliases: list[ReviewedIngredientAlias] | None = None,
    input_provenance: dict | None = None,
) -> dict[str, object]:
    """Analyze reviewed Item, Quantity, Unit TSV with a FINISHED BATCH first row.

    Returns the web app's full composition report, formula rows and unresolved
    identities, sources, assumptions, ranges, calculation fingerprint, and Markdown.
    Caller-confirmed aliases select exact checked-in materials for this report.
    Supply row-aligned input_provenance from a draft to retain its source evidence.
    """
    if not 1 <= len(file_name) <= 150:
        raise ToolError("Supply a TSV file name of 1 to 150 characters.")
    try:
        aliases = validate_accepted_aliases({"accepted_aliases": accepted_aliases or []})
        if aliases:
            catalog = json.loads((DATA_ROOT / "catalog.json").read_text(encoding="utf-8"))
            if not set(aliases.values()).issubset(catalog["materials"]):
                raise ToolError("Confirmed aliases must reference exact local material IDs.")
        with localcontext(Emax=128, Emin=-128) as context:
            context.traps[Subnormal] = True
            return analyze_formula_upload(
                contents, file_name, accepted_aliases=aliases, input_provenance=input_provenance,
            )
    except FormulaUploadError as error:
        raise ToolError(str(error)) from error
    except DecimalException as error:
        raise ToolError("A quantity exceeds the supported decimal range.") from error


def _label_quantity(value: str, field: str) -> str:
    trimmed = value.strip()
    if len(trimmed) > 25 or not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)", trimmed):
        raise ToolError(f"{field} must be a positive decimal string of up to 25 characters.")
    if Decimal(trimmed) <= 0:
        raise ToolError(f"{field} must be greater than zero.")
    return trimmed


def _render_reviewed_output(
    contents: str,
    file_name: str,
    accepted_aliases: list[ReviewedIngredientAlias] | None,
    confirmed_rows: list[ConfirmedFormulaRow] | None,
    *,
    serving_size: str,
    product_name: str,
    product_details: dict[str, str] | None,
    water_base: bool,
    assumption_estimate: bool,
    servings_per_pack: str = "",
    amount_basis: str = "serving",
    output: str = "label",
    input_basis: Literal["dose", "batch"] | None = None,
    input_provenance: dict | None = None,
) -> tuple[dict, str]:
    details = product_details or {}
    if len(product_name) > 150 or len(details) > 19 or any(
        len(value) > 500 for value in details.values()
    ):
        raise ToolError("Use up to 150 characters for the name and 500 per product detail.")
    if len(confirmed_rows or []) > 250:
        raise ToolError("Confirm at most 250 formula rows.")
    report = formula_analyze_reviewed_tsv(contents, file_name, accepted_aliases, input_provenance)
    payload = {
        "report": report,
        "confirmations": confirmed_rows or [],
        "output": output,
        "options": {
            "servingSize": serving_size,
            "productName": product_name.strip(),
            "servingsPerPack": servings_per_pack.strip(),
            "productDetails": details,
            "amountBasis": amount_basis,
            "waterBase": water_base,
            "assumptionEstimate": assumption_estimate,
        },
    }
    if input_basis is not None:
        report["input_basis"] = input_basis
        payload["options"]["inputBasis"] = input_basis
    renderer = Path(__file__).resolve().with_name("render-label.mjs")
    try:
        process = subprocess.run(
            ["node", str(renderer)], input=json.dumps(payload), encoding="utf-8",
            capture_output=True, check=True, timeout=20,
        )
        result = json.loads(process.stdout)
    except FileNotFoundError as error:
        raise ToolError("Formula export needs Node.js 22 or later on the MCP server PATH.") from error
    except (subprocess.SubprocessError, json.JSONDecodeError) as error:
        raise ToolError("The local formula renderer could not complete the export.") from error
    if "error" in result:
        raise ToolError(result["error"])
    return result, fingerprint(report)

@mcp.tool(annotations=ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False,
), structured_output=True)
def formula_export_draft_label(
    contents: str,
    serving_size: str,
    file_name: str = "reviewed-formula.tsv",
    amount_basis: Literal["serving", "100"] = "serving",
    product_name: str = "",
    servings_per_pack: str = "",
    product_details: dict[str, str] | None = None,
    water_base: bool = False,
    assumption_estimate: bool = False,
    accepted_aliases: list[ReviewedIngredientAlias] | None = None,
    confirmed_rows: list[ConfirmedFormulaRow] | None = None,
    output_format: Literal["html", "pdf"] = "html",
) -> Annotated[CallToolResult, dict[str, object]]:
    """Export a printable HTML or PDF draft from reviewed formula TSV.

    Serving size uses the formula's g or mL basis. The amount column can show
    per serving or per 100 g/mL; reference percentages always use the serving.
    Supply optional operator-approved product facts using the label editor's
    field names. Confirmed rows refer to the one-based formula_rows positions
    returned by the analyze option of formula_review, with the exact selected material
    IDs. An assumption estimate requires an eligible recipe and explicit water
    base. HTML is returned inline. PDF uses local Chrome and returns a private
    temporary file link. Formula inputs and exports stay on this machine.
    """
    serving_size = _label_quantity(serving_size, "Serving size")
    if servings_per_pack.strip():
        servings_per_pack = _label_quantity(servings_per_pack, "Servings per pack")
    label, report_fingerprint = _render_reviewed_output(
        contents, file_name, accepted_aliases, confirmed_rows,
        serving_size=serving_size, product_name=product_name, servings_per_pack=servings_per_pack,
        product_details=product_details, amount_basis=amount_basis,
        water_base=water_base, assumption_estimate=assumption_estimate,
    )
    if output_format == "pdf":
        try:
            output = print_label_pdf(label["html"])
        except LabelPDFError as error:
            raise ToolError(str(error)) from error
        result = {**output, "product_name": label["product_name"], "report_fingerprint": report_fingerprint}
        link = ResourceLink(
            type="resource_link", uri=output["uri"], name=output["file_name"],
            mime_type=output["media_type"], size=output["bytes"],
        )
        return CallToolResult(
            content=[TextContent(type="text", text=json.dumps(result, ensure_ascii=False)), link],
            structured_content=result,
        )

    result = {
        **label,
        "media_type": "text/html",
        "file_name": "draft-nutrition-label.html",
        "report_fingerprint": report_fingerprint,
    }
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(result, ensure_ascii=False))],
        structured_content=result,
    )


@mcp.tool(annotations=READ_ONLY, structured_output=True)
def formula_export_sender_checklist(
    contents: str,
    file_name: str = "reviewed-formula.tsv",
    product_name: str = "",
    serving_size: str = "",
    product_details: dict[str, str] | None = None,
    water_base: bool = False,
    assumption_estimate: bool = False,
    accepted_aliases: list[ReviewedIngredientAlias] | None = None,
    confirmed_rows: list[ConfirmedFormulaRow] | None = None,
) -> dict[str, object]:
    """Prepare the app's supplier information checklist from reviewed formula TSV.

    Get the missing ingredient specifications, assays, finished yield and
    product declarations as text, along with the structured readiness result.
    Omit the serving size to add it to the checklist. Supply only confirmed
    ingredient identities and operator-provided product details.
    """
    if serving_size:
        serving_size = _label_quantity(serving_size, "Serving size")
    result, report_fingerprint = _render_reviewed_output(
        contents, file_name, accepted_aliases, confirmed_rows,
        serving_size=serving_size, product_name=product_name, product_details=product_details,
        water_base=water_base, assumption_estimate=assumption_estimate, output="checklist",
    )
    return {
        **result,
        "media_type": "text/plain",
        "file_name": "sender-information-needed.txt",
        "report_fingerprint": report_fingerprint,
    }


@mcp.tool(annotations=ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False,
), structured_output=True)
def formula_export_reviewed_report(
    contents: str,
    output_format: Literal["json", "markdown"] = "json",
    file_name: str = "reviewed-formula.tsv",
    input_basis: Literal["dose", "batch"] = "batch",
    serving_size: str = "",
    amount_basis: Literal["serving", "100"] = "serving",
    product_name: str = "",
    servings_per_pack: str = "",
    product_details: dict[str, str] | None = None,
    water_base: bool = False,
    assumption_estimate: bool = False,
    accepted_aliases: list[ReviewedIngredientAlias] | None = None,
    confirmed_rows: list[ConfirmedFormulaRow] | None = None,
    input_provenance: dict | None = None,
) -> Annotated[CallToolResult, dict[str, object]]:
    """Download a private local JSON or Markdown report with the browser's label and readiness.

    Supply reviewed TSV, optional row-aligned source evidence, exact ingredient
    confirmations, and the label editor's product details. Use an explicit
    serving size when you have one. JSON retains the original calculation if an
    eligible assumption estimate is requested. Outputs stay on this machine.
    """
    if serving_size.strip():
        serving_size = _label_quantity(serving_size, "Serving size")
    if servings_per_pack.strip():
        servings_per_pack = _label_quantity(servings_per_pack, "Servings per pack")
    rendered, report_fingerprint = _render_reviewed_output(
        contents, file_name, accepted_aliases, confirmed_rows,
        serving_size=serving_size, product_name=product_name, servings_per_pack=servings_per_pack,
        product_details=product_details, amount_basis=amount_basis, water_base=water_base,
        assumption_estimate=assumption_estimate, output=output_format, input_basis=input_basis,
        input_provenance=input_provenance,
    )
    name = rendered["fileName"]
    raw = rendered["contents"].encode("utf-8")
    if not re.fullmatch(r"[a-z0-9-]*\.(json|md)", name) or not 0 < len(raw) <= MAX_REPORT_BYTES:
        raise ToolError("The rendered report has an invalid filename or exceeds 8 MB.")
    try:
        directory = Path(tempfile.mkdtemp(prefix="formula-report-export-"))
        file = directory / name
        try:
            with open(file, "xb", opener=lambda path, flags: os.open(path, flags, 0o600)) as output:
                output.write(raw)
        except OSError:
            file.unlink(missing_ok=True)
            directory.rmdir()
            raise
    except OSError as error:
        raise ToolError("The private local report could not be written.") from error
    media_type = rendered["mediaType"].split(";", 1)[0]
    result = {
        "uri": file.as_uri(), "file_name": name, "media_type": media_type, "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(), "report_fingerprint": report_fingerprint,
    }
    return CallToolResult(
        content=[
            TextContent(type="text", text=json.dumps(result)),
            ResourceLink(type="resource_link", uri=result["uri"], name=name, mime_type=media_type, size=len(raw)),
        ],
        structured_content=result,
    )


def _comparison_components(previous: dict, current: dict) -> list[dict[str, object]]:
    before = {row["id"]: row for row in previous["screened_components"]}
    after = {row["id"]: row for row in current["screened_components"]}
    comparable = sorted(
        key for key in before.keys() & after.keys()
        if before[key]["status"] == after[key]["status"] == "complete"
        and before[key]["unit"] == after[key]["unit"]
    )
    changes = {
        row["id"]: row["change"]
        for row in report_delta(
            {"screened_components": [before[key] for key in comparable]},
            {"screened_components": [after[key] for key in comparable]},
        )
    }

    def point(row):
        if row is None:
            return None
        return {field: row[field] for field in ("value", "unit", "status", "range", "unknown_materials")}

    rows = []
    for key in sorted(before.keys() | after.keys()):
        old, new = point(before.get(key)), point(after.get(key))
        if old != new:
            rows.append({
                "id": key,
                "name": (after.get(key) or before[key])["name"],
                "before": old,
                "after": new,
                "change": changes.get(key, "0") if key in comparable else None,
            })
    return rows


@mcp.tool(annotations=READ_ONLY, structured_output=True)
def formula_compare_reviewed_tsv(previous: ReviewedFormula, current: ReviewedFormula) -> dict[str, object]:
    """Compare two reviewed formula drafts using the app's reported composition.

    Provide each draft's canonical TSV and any confirmed aliases. The
    result includes changed components and coverage. Numerical deltas require
    complete values on the same measurement basis and in the same unit.
    Partial reported values retain their evidence and have no numeric delta.
    """
    before = formula_analyze_reviewed_tsv(previous["contents"], accepted_aliases=previous.get("accepted_aliases"))
    after = formula_analyze_reviewed_tsv(current["contents"], accepted_aliases=current.get("accepted_aliases"))
    if before["basis_label"] != after["basis_label"]:
        raise ToolError("Compare formulas on the same measurement basis, such as per 100 g.")
    return {
        "basis": after["basis_label"],
        "previous": {"report_fingerprint": fingerprint(before), "coverage": before["coverage"]},
        "current": {"report_fingerprint": fingerprint(after), "coverage": after["coverage"]},
        "calculation": after["calculation"],
        "components": _comparison_components(before, after),
    }


def _positive_grams(value: str, field: str) -> Decimal:
    if re.fullmatch(r"[0-9]{1,9}(?:\.[0-9]{1,9})?", value) is None:
        raise ToolError(f"{field} must be a positive decimal string in grams.")
    decimal_value = Decimal(value)
    if decimal_value <= 0:
        raise ToolError(f"{field} must be greater than zero.")
    return decimal_value


@mcp.tool(annotations=READ_ONLY, structured_output=True)
def formula_calculate_food_composition(
    ingredients: list[FoodIngredient],
    final_mass_grams: str | None = None,
    serving_grams: str | None = None,
    explain_nutrients: list[str] | None = None,
) -> dict[str, object]:
    """Calculate theoretical food nutrients from exact USDA references and water.

    Supply positive decimal strings in grams. Supply measured final mass to
    account for yield. An optional serving mass provides a per-serving amount.
    Request up to five exact nutrient IDs to include their contribution ledgers.
    """
    if not 1 <= len(ingredients) <= 20:
        raise ToolError("Supply between 1 and 20 food ingredients.")

    catalog = json.loads((DATA_ROOT / "catalog.json").read_text(encoding="utf-8"))
    if explain_nutrients is not None and not 1 <= len(explain_nutrients) <= 5:
        raise ToolError("Supply between 1 and 5 nutrient IDs to explain.")
    requested_nutrients = set(explain_nutrients or [])
    if not requested_nutrients.issubset(catalog["nutrients"]):
        raise ToolError("Use exact nutrient IDs returned in the food composition result.")
    lines = []
    sources = []
    input_mass = Decimal(0)
    for ingredient in ingredients:
        material_id = ingredient["material_id"]
        profile = catalog["materials"].get(material_id)
        source = profile.get("source", {}) if profile is not None else {}
        usda_ref = (
            source.get("kind") == "reference_database"
            and source.get("reference", "").startswith("USDA FoodData Central")
        )
        if profile is None or profile.get("components") or (material_id != "water" and not usda_ref):
            raise ToolError("Choose an exact checked-in USDA food reference or water.")

        amount = _positive_grams(ingredient["grams"], "Ingredient mass")
        input_mass += amount
        lines.append({"material_id": material_id, "quantity": {"value": str(amount), "unit": "g"}})
        sources.append({"material_id": material_id, "name": profile["name"], "source": source})

    final_mass = input_mass if final_mass_grams is None else _positive_grams(
        final_mass_grams, "Final mass"
    )
    formula = {
        "schema_version": 1,
        "ingredients": lines,
        "batch": {
            "name": "Food composition",
            "final_quantity": {"value": str(final_mass), "unit": "g"},
        },
    }
    if serving_grams is not None:
        serving_mass = _positive_grams(serving_grams, "Serving mass")
        formula["serving"] = {"value": str(serving_mass), "unit": "g"}
    try:
        report = calculate(catalog, formula)
    except CalculationError as error:
        raise ToolError(str(error)) from error

    nutrients = []
    for item in report["nutrients"]:
        has_evidence = Decimal(item["coverage_percent"]) > 0
        nutrient = {
            "id": item["id"],
            "unit": item["unit"],
            "known_total_batch": item["total_batch"] if has_evidence else None,
            "known_per_100_g": item["per_100_g"] if has_evidence else None,
            "known_per_serving": item["per_serving"] if has_evidence else None,
            "status": item["status"],
            "coverage_percent": item["coverage_percent"],
            "unknown_materials": item["unknown_materials"],
        }
        if item["id"] in requested_nutrients:
            nutrient["contributions"] = item["contributions"]
        nutrients.append(nutrient)
    return {
        "calculation_type": report["calculation_type"],
        "input_mass_g": report["input_mass_g"],
        "final_mass_g": report["final_mass_g"],
        "final_mass_basis": "ingredient_total" if final_mass_grams is None else "caller_supplied",
        "serving": report["serving"],
        "ingredient_sources": sources,
        "nutrients": nutrients,
        "warnings": report["warnings"],
    }


@mcp.tool(annotations=READ_ONLY, structured_output=True)
def formula_browse_case_studies(
    query: str = "", product: str | None = None, limit: int = 10, offset: int = 0,
) -> dict[str, object]:
    """Browse the shipped Case Studies or open one exact published product comparison."""
    query = query.strip().casefold()
    exact = product.strip().casefold() if product is not None else None
    if len(query) > 150 or (exact is not None and not 1 <= len(exact) <= 150):
        raise ToolError("Use a search term or exact product name of at most 150 characters.")
    if exact is not None and query:
        raise ToolError("Choose either a search term or an exact product name.")
    if not 1 <= limit <= 20 or offset < 0:
        raise ToolError("Use a limit between 1 and 20 and a non-negative offset.")

    catalogue = Path(__file__).resolve().parents[1] / "public" / "case-studies.json"
    try:
        data = json.loads(catalogue.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ToolError("The bundled case-study catalogue could not be loaded.") from error

    rows = []
    for study in data["cases"]:
        if exact is not None and study["product"].casefold() != exact:
            continue
        if query and not any(query in study[key].casefold() for key in ("product", "source")):
            continue
        comparisons = study.get("components")
        if comparisons is None:
            comparisons = [{
                key: study[key]
                for key in ("component", "declared", "predicted", "difference_percent")
            }]
        rows.append({
            "product": study["product"],
            "source": study["source"],
            "source_url": study["source_url"],
            "comparisons": comparisons,
            **({"assumption": study["assumption"]} if "assumption" in study else {}),
        })

    if exact is not None and not rows:
        raise ToolError("No published case study has that exact product name.")

    return {
        "schema_version": data["schema_version"],
        "as_of": data["as_of"],
        "source_page": "https://formula.significanthobbies.com/case-studies/",
        "scope_note": (
            "Only published ingredient and nutrient values supported by the source are compared. "
            "These checks do not replace laboratory testing or show government approval."
        ),
        "overall_summary": data["overall_summary"],
        "marketed_medicine_summary": data["marketed_medicine_summary"],
        "total": len(rows),
        "next_offset": offset + limit if offset + limit < len(rows) else None,
        "studies": rows[offset:offset + limit],
    }


PUBLIC_READ = ToolAnnotations(read_only_hint=True, open_world_hint=True)


@mcp.tool(annotations=PUBLIC_READ, structured_output=True)
def formula_list_public_workspaces(limit: int = 20, offset: int = 0) -> dict[str, object]:
    """Browse the public saved formulas from Recent Formulas, with their current saved versions."""
    return list_public_formulas(limit, offset)


@mcp.tool(annotations=PUBLIC_READ, structured_output=True)
def formula_get_public_workspace(formula_id: str, version: int | None = None) -> dict[str, object]:
    """Read one public formula's version history or open one exact saved report by version."""
    return get_public_formula(formula_id, version)


@mcp.tool(annotations=PUBLIC_READ, structured_output=True)
def formula_list_shared_ingredients(limit: int = 20, offset: int = 0) -> dict[str, object]:
    """Browse active ingredients in the public shared library, with aliases, exact versions and sources."""
    return list_public_ingredients(limit, offset)


async def run_stdio() -> None:
    if os.environ.get("FORMULA_ENABLE_PUBLIC_WORKSPACE_WRITES") == "1":
        from public_workspace_writes import register_public_workspace_writes

        register_public_workspace_writes(mcp, os.environ.get("FORMULA_PUBLIC_WORKSPACE_IDS", ""))
    audit = FormulaSessionAudit({tool.name for tool in await mcp.list_tools()})

    @mcp.tool(annotations=READ_ONLY, structured_output=True)
    async def formula_export_session_audit() -> dict[str, object]:
        """Export a JSON activity log for the current local MCP session."""
        return audit.export()

    mcp.middleware.extend([audit.capture, present_catalog])
    await mcp.run_stdio_async()


if __name__ == "__main__":
    asyncio.run(run_stdio())
