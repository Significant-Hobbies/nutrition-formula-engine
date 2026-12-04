import json
import subprocess
import struct
import sys
import unittest
from base64 import b64decode, b64encode
from pathlib import Path

from mcp import Client, StdioServerParameters

REPO = Path(__file__).resolve().parents[1]
SERVER = REPO / "mcp" / "server.py"


def _scanned_pdf(jpeg: bytes) -> bytes:
    content = b"q 500 0 0 150 0 0 cm /Scan Do Q"
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 500 150] "
        b"/Resources << /XObject << /Scan 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /XObject /Subtype /Image /Width 1000 /Height 300 /ColorSpace /DeviceRGB "
        b"/BitsPerComponent 8 /Filter /DCTDecode /Length " + str(len(jpeg)).encode() +
        b" >>\nstream\n" + jpeg + b"\nendstream",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream",
    ]
    pdf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010d} 00000 n \n".encode())
    pdf.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(pdf)


def _image_fixture() -> dict[str, str]:
    script = """
        import { createCanvas } from "@napi-rs/canvas";
        const canvas = createCanvas(1000, 300);
        const context = canvas.getContext("2d");
        context.fillStyle = "white";
        context.fillRect(0, 0, 1000, 300);
        context.fillStyle = "black";
        context.font = "52px sans-serif";
        context.fillText("FINISHED BATCH 100 g", 35, 95);
        context.fillText("Sugar 60 g", 35, 175);
        context.fillText("Water 40 g", 35, 255);
        console.log(JSON.stringify({
          png: canvas.toBuffer("image/png").toString("base64"),
          jpeg: canvas.toBuffer("image/jpeg").toString("base64"),
          webp: canvas.toBuffer("image/webp").toString("base64"),
        }));
    """
    return json.loads(subprocess.check_output(
        ["node", "--input-type=module", "-e", script], cwd=REPO, text=True, timeout=20,
    ))


class FormulaDocumentTests(unittest.IsolatedAsyncioTestCase):
    async def test_pdf_text_preserves_page_numbers_across_blank_pages(self):
        pdf = (REPO / "tests-browser" / "fixtures" / "blank-page.pdf").read_bytes()
        async with Client(StdioServerParameters(command=sys.executable, args=["-B", str(SERVER)])) as client:
            result = await client.call_tool("formula_prepare_document", {
                "contents_base64": b64encode(pdf).decode("ascii"), "document_type": "pdf",
            })
            self.assertFalse(result.is_error, result.content)
            payload = result.structured_content
            self.assertEqual(payload["status"], "draft", payload)
            self.assertEqual(payload["method"], "PDF embedded text")
            self.assertEqual(payload["input_basis"], "batch")
            self.assertEqual([row["input_source"]["page"] for row in payload["rows"]], [1, 3])

    async def test_image_and_scanned_pdf_use_local_ocr_with_source_evidence(self):
        fixture = _image_fixture()
        scan = b64encode(_scanned_pdf(b64decode(fixture["jpeg"]))).decode("ascii")
        async with Client(StdioServerParameters(command=sys.executable, args=["-B", str(SERVER)])) as client:
            for kind, data, method, scope in (
                ("image", fixture["png"], "image OCR", "image"),
                ("image", fixture["jpeg"], "image OCR", "image"),
                ("image", fixture["webp"], "image OCR", "image"),
                ("pdf", scan, "PDF OCR", "page"),
            ):
                with self.subTest(kind=kind):
                    result = await client.call_tool("formula_prepare_document", {
                        "contents_base64": data, "document_type": kind,
                    })
                    self.assertFalse(result.is_error, result.content)
                    payload = result.structured_content
                    self.assertEqual(payload["status"], "draft", payload)
                    self.assertEqual(payload["method"], method)
                    self.assertEqual(payload["draft_tsv"], (
                        "Item\tQuantity\tUnit\nFINISHED BATCH\t100\tg\nSugar\t60\tg\nWater\t40\tg\n"
                    ))
                    sources = [row["input_source"] for row in payload["rows"]]
                    self.assertTrue(all(source["ocr"]["scope"] == scope for source in sources))
                    self.assertTrue(all(0 <= source["ocr"]["confidence"] <= 100 for source in sources))
                    if kind == "pdf":
                        self.assertEqual([source["page"] for source in sources], [1, 1, 1])
                    reviewed = await client.call_tool("formula_analyze_reviewed_tsv", {
                        "contents": payload["draft_tsv"],
                    })
                    self.assertFalse(reviewed.is_error, reviewed.content)

            oversized_image = bytearray(b64decode(fixture["png"]))
            struct.pack_into(">I", oversized_image, 16, 8193)
            rejected = await client.call_tool("formula_prepare_document", {
                "contents_base64": b64encode(oversized_image).decode("ascii"), "document_type": "image",
            })
            self.assertTrue(rejected.is_error)
            self.assertIn("8192 pixels per side", rejected.content[0].text)
