"""Print the existing self-contained label HTML using a local browser profile."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PDF_NAME = "draft-nutrition-label.pdf"
PDF_MIME = "application/pdf"
MAX_PDF_BYTES = 8_000_000
MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


class LabelPDFError(Exception):
    """An unavailable or unsuccessful local PDF export."""


def _chrome() -> str:
    configured = os.environ.get("FORMULA_CHROMIUM_PATH")
    candidates = (configured,) if configured else (
        *([MAC_CHROME] if sys.platform == "darwin" else []),
        "google-chrome", "chromium", "chromium-browser",
    )
    for candidate in candidates:
        if executable := shutil.which(candidate):
            return executable
    raise LabelPDFError("Install Chrome or Chromium, or set FORMULA_CHROMIUM_PATH to its executable.")


def print_label_pdf(html: str) -> dict[str, object]:
    chrome = _chrome()
    directory = Path(tempfile.mkdtemp(prefix="formula-label-export-"))
    output = directory / PDF_NAME
    try:
        with tempfile.TemporaryDirectory(prefix="render-", dir=directory) as scratch:
            work = Path(scratch)
            source = work / "label.html"
            source.write_text(html, encoding="utf-8")
            pdf = work / PDF_NAME

            keys = ("PATH", "HOME", "LANG", "LC_ALL", "SYSTEMROOT", "WINDIR")
            env = {key: os.environ[key] for key in keys if key in os.environ}
            env["TMPDIR"] = scratch
            subprocess.run(
                [chrome, "--headless", "--disable-background-networking", "--disable-component-update",
                 "--disable-extensions", "--disable-sync", "--no-first-run", "--no-default-browser-check",
                 f"--user-data-dir={work / 'profile'}", "--no-pdf-header-footer",
                 f"--print-to-pdf={pdf}", source.as_uri()],
                cwd=work, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                check=True, timeout=20,
            )
            size = pdf.stat().st_size
            if not 100 < size <= MAX_PDF_BYTES:
                raise LabelPDFError("The generated draft PDF was empty or exceeded 8 MB.")
            data = pdf.read_bytes()
            if not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
                raise LabelPDFError("Chrome did not produce a complete PDF.")
            pdf.chmod(0o600)
            pdf.replace(output)
    except (OSError, subprocess.SubprocessError, LabelPDFError) as error:
        output.unlink(missing_ok=True)
        directory.rmdir()
        if isinstance(error, LabelPDFError):
            raise
        raise LabelPDFError("Chrome did not finish the local PDF export.") from error

    return {
        "file_name": PDF_NAME, "media_type": PDF_MIME, "uri": output.as_uri(),
        "bytes": size, "sha256": hashlib.sha256(data).hexdigest(),
    }
