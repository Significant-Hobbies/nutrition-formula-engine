import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from base64 import b64encode
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile

from mcp import Client, StdioServerParameters
from mcp.shared.exceptions import MCPError


def _formula_workbook():
    workbook = BytesIO()
    sheet_ns = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    doc_rels = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    package_rels = "http://schemas.openxmlformats.org/package/2006/relationships"

    def row(index, *values):
        cells = []
        for column, (kind, value) in zip("ABC", values):
            contents = f"<is><t>{escape(value)}</t></is>" if kind == "inlineStr" else f"<v>{escape(value)}</v>"
            cells.append(f'<c r="{column}{index}" t="{kind}">{contents}</c>')
        return f'<row r="{index}">{"".join(cells)}</row>'

    with ZipFile(workbook, "w", ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '<Override PartName="/xl/worksheets/sheet2.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            '</Types>'
        ))
        archive.writestr("_rels/.rels", (
            f'<Relationships xmlns="{package_rels}"><Relationship Id="rId1" Type="{doc_rels}/officeDocument"'
            ' Target="xl/workbook.xml"/></Relationships>'
        ))
        archive.writestr("xl/workbook.xml", (
            f'<workbook xmlns="{sheet_ns}" xmlns:r="{doc_rels}"><sheets>'
            '<sheet name="Formula" sheetId="1" r:id="rId1"/>'
            '<sheet name="Other" sheetId="2" r:id="rId2"/></sheets></workbook>'
        ))
        archive.writestr("xl/_rels/workbook.xml.rels", (
            f'<Relationships xmlns="{package_rels}">'
            f'<Relationship Id="rId1" Type="{doc_rels}/worksheet" Target="worksheets/sheet1.xml"/>'
            f'<Relationship Id="rId2" Type="{doc_rels}/worksheet" Target="worksheets/sheet2.xml"/>'
            '</Relationships>'
        ))
        first = (
            row(2, ("inlineStr", "Ingredient"), ("inlineStr", "Quantity"), ("inlineStr", "Unit"))
            + row(4, ("inlineStr", "Finished batch"), ("n", "100"), ("inlineStr", "g"))
            + row(6, ("inlineStr", "Granulated sugar"), ("n", "4.50"), ("inlineStr", "grams"))
            + row(7, ("inlineStr", "Water"), ("n", "95.50"), ("inlineStr", "g"))
        )
        second = row(1, ("inlineStr", "OTHER WORKSHEET MARKER"))
        for index, rows in enumerate((first, second), start=1):
            archive.writestr(f"xl/worksheets/sheet{index}.xml", (
                f'<worksheet xmlns="{sheet_ns}"><sheetData>{rows}</sheetData></worksheet>'
            ))
    return workbook.getvalue()


class IngredientMCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_prepare_xlsx_reads_the_first_worksheet_and_preserves_source_coordinates(self):
        server_path = Path(__file__).resolve().with_name("server.py")
        async with Client(StdioServerParameters(command=sys.executable, args=["-B", str(server_path)])) as client:
            response = await client.call_tool("formula_prepare_xlsx", {
                "contents_base64": b64encode(_formula_workbook()).decode("ascii"),
            })
            self.assertFalse(response.is_error, response.content)
            result = response.structured_content
            self.assertEqual(result["status"], "draft")
            self.assertEqual(result["method"], "XLSX spreadsheet")
            self.assertEqual(result["input_basis"], "batch")
            self.assertEqual(result["draft_tsv"], (
                "Item\tQuantity\tUnit\nFINISHED BATCH\t100\tg\n"
                "Granulated sugar\t4.50\tg\nWater\t95.50\tg\n"
            ))
            self.assertEqual([row["input_source"]["worksheet"] for row in result["rows"]], [1, 1, 1])
            self.assertEqual([row["input_source"]["line"] for row in result["rows"]], [4, 6, 7])
            self.assertEqual(result["rows"][1]["input_source"]["cells"], ["Granulated sugar", "4.50", "grams"])
            self.assertNotIn("OTHER WORKSHEET MARKER", str(result))
            reviewed = await client.call_tool("formula_analyze_reviewed_tsv", {"contents": result["draft_tsv"]})
            self.assertFalse(reviewed.is_error, reviewed.content)

            oversized = BytesIO()
            with ZipFile(oversized, "w", ZIP_DEFLATED) as archive:
                archive.writestr("[Content_Types].xml", b"x" * (16 * 1024 * 1024 + 1))
            for value, message in [
                ("***", "as base64"),
                (b64encode(b"not an archive").decode("ascii"), "archive could not be read"),
                (b64encode(oversized.getvalue()).decode("ascii"), "expands beyond"),
            ]:
                invalid = await client.call_tool("formula_prepare_xlsx", {"contents_base64": value})
                self.assertTrue(invalid.is_error)
                self.assertIn(message, invalid.content[0].text)

    async def test_prepare_text_returns_reviewable_rows_and_correction_evidence(self):
        server_path = Path(__file__).resolve().with_name("server.py")
        async with Client(StdioServerParameters(command=sys.executable, args=["-B", str(server_path)])) as client:
            dose = await client.call_tool("formula_prepare_text", {
                "contents": "Granulated sugar 4,5 g\nWater 10 mL\nSupplier assay pending",
            })
            self.assertFalse(dose.is_error, dose.content)
            draft = dose.structured_content
            self.assertEqual(draft["status"], "draft")
            self.assertEqual(draft["input_basis"], "dose")
            self.assertEqual(draft["draft_tsv"], (
                "Item\tQuantity\tUnit\nFINISHED BATCH\t15\tmL\n"
                "Granulated sugar\t4.5\tg\nWater\t10\tmL\n"
            ))
            self.assertEqual(draft["rows"][1]["input_source"]["text"], "Granulated sugar 4,5 g")
            self.assertEqual(draft["unparsed_rows"][0]["text"], "Supplier assay pending")
            reviewed = await client.call_tool("formula_analyze_reviewed_tsv", {
                "contents": draft["draft_tsv"],
            })
            self.assertFalse(reviewed.is_error, reviewed.content)

            csv = await client.call_tool("formula_prepare_text", {
                "contents": 'Ingredient,Quantity,Unit\nFinished batch,100,g\n"Mix, sample",20,g\nWater,80,g',
            })
            self.assertFalse(csv.is_error, csv.content)
            self.assertEqual(csv.structured_content["input_basis"], "batch")
            self.assertIn("Mix, sample\t20\tg", csv.structured_content["draft_tsv"])
            json_input = await client.call_tool("formula_prepare_text", {
                "contents": '{"batch":{"quantity":"100","unit":"grams"},'
                            '"ingredients":[{"name":"Water","quantity":"100 grams"}]}',
            })
            self.assertFalse(json_input.is_error, json_input.content)
            self.assertEqual(json_input.structured_content["method"], "JSON")
            self.assertEqual(json_input.structured_content["rows"][1]["input_source"]["json_path"], "ingredients[0]")

            malformed = await client.call_tool("formula_prepare_text", {"contents": "Salt 2 oz"})
            self.assertFalse(malformed.is_error, malformed.content)
            correction = malformed.structured_content
            self.assertEqual(correction["status"], "needs_correction")
            self.assertIn("supported mass or volume unit", correction["message"])
            self.assertEqual(correction["recovered_rows"][0]["text"], "Salt 2 oz")
            self.assertNotIn("draft_tsv", correction)

            oversized = await client.call_tool("formula_prepare_text", {"contents": "é" * 131073})
            self.assertTrue(oversized.is_error)
            self.assertIn("bytes", oversized.content[0].text)
            expanded = await client.call_tool("formula_prepare_text", {"contents": "x" * 262140 + " 1 g"})
            self.assertTrue(expanded.is_error)
            self.assertIn("draft fits", expanded.content[0].text)
            too_many = await client.call_tool("formula_prepare_text", {
                "contents": "\n".join(f"Sample material {index} 1 g" for index in range(251)),
            })
            self.assertTrue(too_many.is_error)
            self.assertIn("250 ingredients", too_many.content[0].text)

    async def test_printable_draft_label_preserves_unknowns_and_escapes_text(self):
        server_path = Path(__file__).resolve().with_name("server.py")
        contents = (
            "Item\tQuantity\tUnit\nFINISHED BATCH\t100\tg\n"
            "Reviewed sugar\t30\tg\nWater\t60\tg\n<Unknown grain>\t10\tg\n"
        )
        args = {
            "contents": contents,
            "serving_size": "20",
            "product_name": "Fixture <img src=x>",
            "product_details": {
                "category": "food", "description": "<script>unsafe</script>", "barcode": "4006381333931",
            },
            "accepted_aliases": [{"alias": "Reviewed sugar", "material_id": "granulated_sugar"}],
            "confirmed_rows": [{"row_number": 2, "material_id": "granulated_sugar"}],
        }
        async with Client(StdioServerParameters(command=sys.executable, args=["-B", str(server_path)])) as client:
            from_serving = await client.call_tool("formula_export_draft_label", args)
            self.assertFalse(from_serving.is_error, from_serving.content)
            payload = from_serving.structured_content
            self.assertEqual(payload["file_name"], "draft-nutrition-label.html")
            self.assertEqual(payload["media_type"], "text/html")
            self.assertEqual(payload["product_name"], "Fixture <img src=x>")
            html = payload["html"]
            for fragment in [
                "Per serving (20 g)", "≥23.22 kcal", "≥1.16%", "&lt;Unknown grain&gt;",
                "supplier identification is required", "known contribution",
                "% RDA 10–12 years", "To be confirmed", 'aria-label="EAN-13 4006381333931"',
                "Fixture &lt;img src=x&gt;", "&lt;script&gt;unsafe&lt;/script&gt;",
            ]:
                self.assertIn(fragment, html)
            self.assertNotIn("<script>", html)
            self.assertNotIn("<img", html)

            per_100 = await client.call_tool("formula_export_draft_label", {**args, "amount_basis": "100"})
            self.assertFalse(per_100.is_error, per_100.content)
            self.assertIn("≥116.1 kcal", per_100.structured_content["html"])
            self.assertIn("≥1.16%", per_100.structured_content["html"])
            self.assertIn("Per 100 g", per_100.structured_content["html"])
            self.assertEqual(per_100.structured_content["report_fingerprint"], payload["report_fingerprint"])

            for invalid_args, message in [
                ({"serving_size": "0"}, "greater than zero"),
                ({"product_details": {"category": "constructor"}}, "Product category"),
                ({"confirmed_rows": [{"row_number": 4, "material_id": "granulated_sugar"}]}, "exact material ID"),
                ({"assumption_estimate": True}, "finished liquid volume"),
            ]:
                with self.subTest(message=message):
                    invalid = await client.call_tool("formula_export_draft_label", {**args, **invalid_args})
                    self.assertTrue(invalid.is_error)
                    self.assertIn(message, invalid.content[0].text)

    @unittest.skipUnless(os.environ.get("FORMULA_CHROMIUM_PATH"), "local Chrome path is not configured")
    async def test_draft_label_pdf_keeps_report_identity_and_returns_private_file(self):
        server_path = Path(__file__).resolve().with_name("server.py")
        args = {
            "contents": (
                "Item\tQuantity\tUnit\nFINISHED BATCH\t100\tg\n"
                "Granulated sugar\t30\tg\nWater\t60\tg\nUnknown grain\t10\tg\n"
            ),
            "serving_size": "20",
            "product_name": "Local draft PDF fixture",
        }
        transport = StdioServerParameters(
            command=sys.executable, args=["-B", str(server_path)],
            env={"FORMULA_CHROMIUM_PATH": os.environ["FORMULA_CHROMIUM_PATH"]},
        )
        async with Client(transport) as client:
            html = await client.call_tool("formula_export_draft_label", args)
            pdf = await client.call_tool("formula_export_draft_label", {**args, "output_format": "pdf"})
            self.assertFalse(pdf.is_error, pdf.content)
            result = pdf.structured_content
            self.assertEqual(result["report_fingerprint"], html.structured_content["report_fingerprint"])
            self.assertEqual(result["media_type"], "application/pdf")
            self.assertEqual(result["file_name"], "draft-nutrition-label.pdf")
            parsed = urlsplit(result["uri"])
            self.assertEqual(parsed.scheme, "file")
            path = Path(unquote(parsed.path))
            self.addCleanup(shutil.rmtree, path.parent)
            link = next(part for part in pdf.content if part.type == "resource_link")
            self.assertEqual(str(link.uri), result["uri"])
            self.assertEqual(link.mime_type, "application/pdf")
            data = path.read_bytes()
            self.assertEqual(link.size, len(data))
            self.assertEqual(result["bytes"], len(data))
            self.assertEqual(result["sha256"], hashlib.sha256(data).hexdigest())
            self.assertTrue(data.startswith(b"%PDF-"))
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    async def test_sender_checklist_uses_existing_readiness_and_label_requests(self):
        server_path = Path(__file__).resolve().with_name("server.py")
        args = {
            "contents": (
                "Item\tQuantity\tUnit\nFINISHED BATCH\t100\tg\n"
                "Granulated sugar\t30\tg\nWater\t60\tg\nUnknown grain\t10\tg\n"
            ),
            "product_name": "Checklist fixture",
        }
        async with Client(StdioServerParameters(command=sys.executable, args=["-B", str(server_path)])) as client:
            checklist = await client.call_tool("formula_export_sender_checklist", args)
            self.assertFalse(checklist.is_error, checklist.content)
            result = checklist.structured_content
            self.assertEqual(result["file_name"], "sender-information-needed.txt")
            self.assertEqual(result["media_type"], "text/plain")
            self.assertTrue(result["readiness"]["partial"])
            requests = {row["item"] for row in result["readiness"]["requests"]}
            self.assertTrue({"Unknown grain", "Serving size", "Finished yield and processing"} <= requests)
            for value in ("Checklist fixture", "ADDITIVE IDENTITY / SUITABILITY",
                          "PRODUCT DECLARATIONS TO COMPLETE", "unmeasured or unreported"):
                self.assertIn(value, result["checklist"])

            complete = await client.call_tool("formula_export_sender_checklist", {
                **args, "serving_size": "20", "product_details": {"storage": "Keep cool"},
            })
            self.assertFalse(complete.is_error, complete.content)
            self.assertEqual(complete.structured_content["report_fingerprint"], result["report_fingerprint"])
            self.assertNotIn("Serving size", {row["item"] for row in complete.structured_content["readiness"]["requests"]})
            self.assertNotIn("- Storage", complete.structured_content["checklist"])

    async def test_reviewed_upload_reports_unresolved_and_confirmed_ingredients(self):
        server_path = Path(__file__).resolve().with_name("server.py")
        contents = (
            "Item\tQuantity\tUnit\nFINISHED BATCH\t100\tg\n"
            "Reviewed cane sugar\t30\tg\nWater\t60\tg\nLocal unknown fixture grain\t10\tg\n"
        )
        async with Client(StdioServerParameters(
            command=sys.executable, args=["-B", str(server_path)],
        )) as client:
            result = await client.call_tool("formula_analyze_reviewed_tsv", {
                "contents": contents,
                "accepted_aliases": [{"alias": "Reviewed cane sugar", "material_id": "granulated_sugar"}],
            })
            self.assertFalse(result.is_error, result.content)
            report = result.structured_content
            self.assertEqual(report["basis_label"], "per 100 g")
            self.assertEqual(report["calculation"]["arithmetic"], "Python Decimal")
            self.assertIn("nutrition_catalog_fingerprint", report["calculation"])
            self.assertEqual(report["formula_rows"][1]["material_id"], "granulated_sugar")
            self.assertTrue(report["formula_rows"][3]["unresolved"])
            self.assertTrue(report["formula_rows"][3]["needs_review"])
            energy = next(row for row in report["screened_components"] if row["id"] == "energy")
            self.assertEqual(energy["value"], "116.1")
            self.assertEqual(energy["status"], "partial")
            self.assertEqual(energy["range"]["kind"], "lower_bound")
            self.assertTrue(report["markdown"])

            for args, message in [
                ({"contents": contents.replace("FINISHED BATCH", "Incorrect row")}, "FINISHED BATCH"),
                ({"contents": contents.replace("\t100\t", "\t1e1000000\t")}, "decimal range"),
                ({"contents": contents.replace("\t100\t", "\t1e-1000000\t")}, "decimal range"),
                ({"contents": contents, "accepted_aliases": [{
                    "alias": "Reviewed cane sugar", "material_id": "not_a_local_material",
                }]}, "exact local material IDs"),
            ]:
                with self.subTest(message=message):
                    invalid = await client.call_tool("formula_analyze_reviewed_tsv", args)
                    self.assertTrue(invalid.is_error)
                    self.assertIn(message, invalid.content[0].text)

    async def test_reviewed_formula_comparison_keeps_partial_values_and_checks_basis(self):
        server_path = Path(__file__).resolve().with_name("server.py")
        before = "Item\tQuantity\tUnit\nFINISHED BATCH\t100\tg\nGranulated sugar\t30\tg\nWater\t70\tg\n"
        after = before.replace("\t30\t", "\t40\t").replace("\t70\t", "\t60\t")
        async with Client(StdioServerParameters(command=sys.executable, args=["-B", str(server_path)])) as client:
            async def compare(previous, current):
                return await client.call_tool("formula_compare_reviewed_tsv", {
                    "previous": {"contents": previous}, "current": {"contents": current},
                })

            result = await compare(before, after)
            self.assertFalse(result.is_error, result.content)
            self.assertEqual(result.structured_content["basis"], "per 100 g")
            energy = next(row for row in result.structured_content["components"] if row["id"] == "energy")
            self.assertEqual(energy["before"]["value"], "116.1")
            self.assertEqual(energy["after"]["value"], "154.8")
            self.assertEqual(energy["change"], "38.7")
            self.assertEqual(energy["before"]["status"], "complete")
            self.assertNotEqual(
                result.structured_content["previous"]["report_fingerprint"],
                result.structured_content["current"]["report_fingerprint"],
            )

            partial = after.replace("Water\t60\tg", "Water\t50\tg") + "Unidentified fixture grain\t10\tg\n"
            result = await compare(before, partial)
            self.assertFalse(result.is_error, result.content)
            energy = next(row for row in result.structured_content["components"] if row["id"] == "energy")
            self.assertEqual(energy["after"]["value"], "154.8")
            self.assertEqual(energy["after"]["range"]["kind"], "lower_bound")
            self.assertIsNone(energy["change"])

            mixed_basis = await compare(before, after.replace("FINISHED BATCH\t100\tg", "FINISHED BATCH\t100\tmL"))
            self.assertTrue(mixed_basis.is_error)
            self.assertIn("same measurement basis", mixed_basis.content[0].text)

            same = await compare(before, before)
            self.assertFalse(same.is_error)
            self.assertEqual(same.structured_content["components"], [])

    async def test_reviewed_report_files_preserve_label_edits_and_original_evidence(self):
        server_path = Path(__file__).resolve().with_name("server.py")
        args = {
            "contents": "Item\tQuantity\tUnit\nFINISHED BATCH\t100\tmL\nNiacinamide\t0.01\tg\n",
            "file_name": "report-fixture.tsv",
            "input_basis": "batch",
            "serving_size": "5",
            "amount_basis": "100",
            "product_name": "Reviewed drink",
            "product_details": {"category": "food", "storage": "Keep cool"},
            "water_base": True,
            "assumption_estimate": True,
            "confirmed_rows": [{"row_number": 2, "material_id": "niacinamide_pure"}],
            "input_provenance": {
                "version": 1,
                "rows": [None, {
                    "method": "pdf-text", "page": 3, "line": 2,
                    "original": {"item": "Niacinamide", "quantity": "0.01", "unit": "g"},
                }],
            },
        }
        transport = StdioServerParameters(command=sys.executable, args=["-B", str(server_path)])
        async with Client(transport) as client:
            fingerprints = []
            for output_format, mime in (("json", "application/json"), ("markdown", "text/markdown")):
                result = await client.call_tool("formula_export_reviewed_report", {
                    **args, "output_format": output_format,
                })
                self.assertFalse(result.is_error, result.content)
                metadata = result.structured_content
                fingerprints.append(metadata["report_fingerprint"])
                path = Path(unquote(urlsplit(metadata["uri"]).path))
                self.addCleanup(shutil.rmtree, path.parent)
                raw = path.read_bytes()
                self.assertEqual(metadata["media_type"], mime)
                self.assertEqual(metadata["sha256"], hashlib.sha256(raw).hexdigest())
                self.assertEqual(metadata["bytes"], len(raw))
                link = next(part for part in result.content if part.type == "resource_link")
                self.assertEqual(str(link.uri), metadata["uri"])
                if os.name != "nt":
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                    self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
                if output_format == "json":
                    report = json.loads(raw)
                    self.assertTrue(report["assumption_scenario"]["active"])
                    self.assertNotIn("assumption_scenario", report["source_result"])
                    self.assertEqual(report["source_result"]["input_provenance"], args["input_provenance"])
                    self.assertEqual(report["label"]["productName"], "Reviewed drink")
                    self.assertEqual(report["label"]["servingSize"], "5")
                    self.assertEqual(report["label_review"]["amountBasis"], "100")
                    self.assertEqual(len(report["label_review"]["confirmedIdentities"]), 1)
                else:
                    markdown = raw.decode("utf-8")
                    self.assertIn("# Reviewed drink", markdown)
                    self.assertIn("Per 100 mL", markdown)
                    self.assertIn("Keep cool", markdown)
                    self.assertIn("Original source results are retained", markdown)
                    self.assertIn("page 3", markdown.lower())
            self.assertEqual(fingerprints[0], fingerprints[1])

            denied = await client.call_tool("formula_export_reviewed_report", {**args, "water_base": False})
            self.assertTrue(denied.is_error)
            self.assertIn("Select water", denied.content[0].text)

    async def test_published_case_studies_over_stdio(self):
        server_path = Path(__file__).resolve().with_name("server.py")
        path = server_path.parents[1] / "public" / "case-studies.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        async with Client(StdioServerParameters(command=sys.executable, args=["-B", str(server_path)])) as client:
            async def call(**arguments):
                response = await client.call_tool("formula_browse_case_studies", arguments)
                self.assertFalse(response.is_error, response.content)
                return response.structured_content

            first = await call(limit=20)
            last = await call(offset=first["next_offset"], limit=20)
            self.assertEqual(first["total"], len(data["cases"]))
            self.assertIsNone(last["next_offset"])
            self.assertEqual(first["as_of"], data["as_of"])
            self.assertEqual(first["overall_summary"], data["overall_summary"])
            self.assertIn("do not replace laboratory", first["scope_note"])
            cases = first["studies"] + last["studies"]
            self.assertEqual([row["product"] for row in cases], [row["product"] for row in data["cases"]])
            for case, published in zip(cases, data["cases"], strict=True):
                comparisons = published.get("components") or [{
                    key: published[key]
                    for key in ("component", "declared", "predicted", "difference_percent")
                }]
                self.assertEqual(case["comparisons"], comparisons)
                self.assertEqual(case["source_url"], published["source_url"])
                self.assertEqual(case.get("assumption"), published.get("assumption"))
            self.assertEqual(sum(len(case["comparisons"]) for case in cases),
                             data["overall_summary"]["comparison_count"])

            source = await call(query=" WHO ", limit=20)
            self.assertTrue(source["studies"])
            self.assertTrue(all("who" in row["source"].lower() for row in source["studies"]))
            detail = await call(product=cases[0]["product"].upper())
            self.assertEqual(detail["studies"], cases[:1])
            self.assertEqual((await call(query="__unpublished_fixture__"))["total"], 0)

            for invalid in (
                {"product": "__unpublished_fixture__"}, {"offset": -1}, {"limit": 21},
                {"query": "WHO", "product": cases[0]["product"]},
            ):
                response = await client.call_tool("formula_browse_case_studies", invalid)
                self.assertTrue(response.is_error, invalid)

    async def test_catalogue_functions_over_stdio(self):
        server_path = Path(__file__).resolve().with_name("server.py")
        with tempfile.TemporaryDirectory() as cwd:
            transport = StdioServerParameters(
                command=sys.executable, args=["-B", str(server_path)], cwd=cwd,
            )
            async with Client(transport) as client:
                tools = (await client.list_tools()).tools
                self.assertEqual({tool.name for tool in tools}, {
                    "formula_local_ingredients", "formula_prepare", "formula_review",
                    "formula_export", "formula_public_catalog", "formula_calculate_food_composition",
                    "formula_browse_case_studies", "formula_export_session_audit",
                })
                self.assertEqual(len(tools), 8)
                grouped = {tool.name: tool for tool in tools}
                self.assertFalse(grouped["formula_local_ingredients"].annotations.open_world_hint)
                self.assertTrue(grouped["formula_public_catalog"].annotations.open_world_hint)
                self.assertFalse(grouped["formula_export"].annotations.read_only_hint)
                self.assertEqual(set(grouped["formula_prepare"].input_schema["properties"]), {"text", "xlsx", "document"})
                for invalid in ({}, {"search": {}, "reference": {}}, {"search": []}, {"workspace": {}}):
                    with self.assertRaisesRegex(MCPError, "exactly one"):
                        await client.call_tool("formula_local_ingredients", invalid)

                found = await client.call_tool("formula_search_ingredients", {
                    "query": "granulated sugar", "kind": "food", "limit": 1,
                })
                self.assertFalse(found.is_error, found.content)
                named = await client.call_tool("formula_local_ingredients", {
                    "search": {"query": "granulated sugar", "kind": "food", "limit": 1}
                })
                self.assertEqual(named.structured_content, found.structured_content)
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
