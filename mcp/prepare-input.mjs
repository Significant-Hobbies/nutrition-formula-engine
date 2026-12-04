import { readFileSync } from "node:fs";
import { hasExplicitBatchSource, normalizeText, rowsToTsv } from "../public/input-normalizer.js";

function prepare({ contents, inputBasis, doseVolume, maxRows, maxBytes }) {
  const options = inputBasis === "dose"
    ? { basisRow: { quantity: doseVolume, unit: "mL" } } : {};
  let extraction;
  try {
    extraction = normalizeText(contents, "pasted text", options);
  } catch (error) {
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
process.stdout.write(JSON.stringify(prepare(input)));
