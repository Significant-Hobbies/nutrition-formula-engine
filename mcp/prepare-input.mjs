import { readFileSync } from "node:fs";
import { hasExplicitBatchSource, normalizeMatrix, normalizeText, rowsToTsv } from "../public/input-normalizer.js";

async function prepare({ contents, inputBasis, doseVolume, inputFormat, maxRows, maxBytes }) {
  const options = inputBasis === "dose"
    ? { basisRow: { quantity: doseVolume, unit: "mL" } } : {};
  let matrix;
  if (inputFormat === "xlsx") {
    let reader;
    try {
      reader = await import("read-excel-file/node");
    } catch (error) {
      if (error.code !== "ERR_MODULE_NOT_FOUND") throw error;
      return { error: "Formula spreadsheet preparation needs the repository's locked Node dependencies." };
    }
    try {
      matrix = await reader.readSheet(Buffer.from(contents, "base64"), 1, {
        trim: false, parseNumber: (value) => value,
      });
    } catch {
      return { error: "The first XLSX worksheet could not be read." };
    }
  }
  let extraction;
  try {
    if (inputFormat === "pdf" || inputFormat === "image") {
      const { prepareDocument } = await import("./prepare-document.mjs");
      extraction = await prepareDocument(Buffer.from(contents, "base64"), inputFormat, options);
    } else {
      extraction = inputFormat === "xlsx"
        ? normalizeMatrix(matrix, "XLSX spreadsheet", { ...options, worksheet: 1 })
        : normalizeText(contents, "pasted text", options);
    }
  } catch (error) {
    if (error.code === "ERR_MODULE_NOT_FOUND") {
      return { error: "Formula document preparation needs the repository's locked Node dependencies." };
    }
    if (error.name === "DocumentPreparationError") return { error: error.message };
    const recovered = error.recoveredRows ?? [];
    return {
      status: "needs_correction",
      message: error.message,
      recovered_rows: recovered.slice(0, maxRows),
      recovered_rows_truncated: recovered.length > maxRows,
    };
  }
  const { method, rows, unparsedRows = [] } = extraction;
  if (rows.length > maxRows || unparsedRows.length > maxRows) {
    return { error: `Supply at most ${maxRows - 1} ingredients and ${maxRows} unparsed lines.` };
  }
  const draftTsv = rowsToTsv(rows);
  if (Buffer.byteLength(draftTsv, "utf8") > maxBytes) {
    return { error: `Shorten the input so the draft fits within ${maxBytes} bytes.` };
  }
  return {
    status: "draft",
    method,
    input_basis: hasExplicitBatchSource(extraction) ? "batch" : inputBasis,
    rows,
    unparsed_rows: unparsedRows,
    draft_tsv: draftTsv,
  };
}

const input = JSON.parse(readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(await prepare(input)));
