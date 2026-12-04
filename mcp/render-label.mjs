import { readFileSync } from "node:fs";
import { buildAssumptionScenario, scenarioEligibility } from "../public/assumption-scenario.js";
import { LABEL_DETAIL_FIELDS } from "../public/label-details.js";
import { buildNutritionLabel, identityReviewKey, labelPrintReview } from "../public/nutrition-label.js";
import { RDA_SOURCE_URL } from "../public/rda-reference.js";
import { buildResultReadiness, senderChecklist } from "../public/result-readiness.js";
import { buildReportDownload } from "../public/report-download.js";

const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (character) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[character]);

function barcodeMarkup(barcode) {
  if (!barcode.valid) return `<p>Barcode: ${escape(barcode.issue)}.</p>`;
  const bars = barcode.bars.map(({ x, height }) => `<rect x="${x}" y="1" width="1" height="${height}"/>`).join("");
  const digits = [[barcode.digits[0], 4], [barcode.digits.slice(1, 7), 32], [barcode.digits.slice(7), 79]]
    .map(([text, x]) => `<text x="${x}" y="83" text-anchor="middle" font-family="monospace" font-size="8">${text}</text>`)
    .join("");
  return `<svg viewBox="0 0 113 85" width="113" height="85" role="img" aria-label="EAN-13 ${barcode.digits}">
  <rect width="113" height="85" fill="white"/>${bars}${digits}</svg>`;
}

function amountRows(groups, perServing) {
  return groups.map(({ name, nutrients }) => `<tbody>
    <tr class="group"><th colspan="5" scope="rowgroup">${escape(name)}</th></tr>
    ${nutrients.map((nutrient) => {
      const amount = perServing ? nutrient.perServing : nutrient.perBasis;
      const references = ["men", "women", "children"].map((key) =>
        `<td>${escape(amount === "Not established" ? "—" : nutrient.rda[key])}</td>`).join("");
      return `<tr><th scope="row">${escape(nutrient.name)}${nutrient.sourceLabel ? `<small>${escape(nutrient.sourceLabel)}</small>` : ""}
      </th><td>${escape(amount)} ${escape(nutrient.unit)}${nutrient.supplied ? " (as supplied)" : ""}</td>${references}</tr>`;
    }).join("")}
  </tbody>`).join("");
}

function printableLabel(result, label, { amountBasis, confirmedIdentities }) {
  const perServing = amountBasis === "serving";
  const details = label.productDetails;
  const status = result.assumption_scenario?.active ? "Assumption-based working estimate — supplier data needed"
    : label.hasIncompleteData || label.hasIdentityReview ? "Partial draft — macros/nutrient totals incomplete"
    : "Calculated draft — source and regulatory review required";
  return `<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>${escape(label.productName)} — Draft label</title>
<style>
@page{size:A4;margin:12mm}
*{box-sizing:border-box}
body{max-width:186mm;margin:16px auto;padding:0 12px;color:#171717;background:#fff;font:13px/1.4 Arial,sans-serif;overflow-wrap:anywhere}
main{border:1px solid;padding:12px}
header{border-bottom:2px solid;margin-bottom:8px}
h1,h2,p,dl{margin:0 0 5px}
h1{font-size:20px}h2{font-size:14px}
.panels{display:grid;grid-template-columns:minmax(0,1.16fr) minmax(0,1fr);gap:12px}
table{width:100%;border-collapse:collapse;font-size:11px}
th,td{padding:3px;border-bottom:1px solid #999;text-align:right;vertical-align:top}
th:first-child{text-align:left}thead th:first-child{width:24%}small{display:block;font-weight:normal}
.group th{border-top:1px solid #171717;background:#ececec}
.notes{font-size:10px}dl{margin-top:8px}dl div{display:flex;gap:6px}dt{font-weight:bold}dd{margin:0}
tr,svg{break-inside:avoid}
@media screen and (max-width:590px){.panels{grid-template-columns:1fr}}
@media print{body{margin:0;padding:0}}
</style></head>
<body><main aria-label="Draft product back label">
<header><p><strong>${status}</strong></p><h1>${escape(label.productName)}</h1>
${details.values.description ? `<p>${escape(details.values.description)}</p>` : ""}
<p>Category: ${escape(details.category)} · Dietary status: ${escape(details.dietary)}</p>
<p>Serving size: ${escape(label.servingSize)} ${escape(label.servingUnit)}${label.servingsPerPack ? ` · Servings per pack: ${escape(label.servingsPerPack)}` : ""}</p>
</header>
<div class="panels"><section aria-label="Nutrition panel">
<h2>Nutritional Information (Approximate Values)</h2>
<table><thead><tr><th scope="col">Nutrient</th><th scope="col">${escape(perServing ? label.servingLabel : label.basisLabel)}</th>
<th scope="col">% RDA Men*</th><th scope="col">% RDA Women**</th><th scope="col">% RDA 10–12 years***</th></tr></thead>
${amountRows(label.groups, perServing)}</table>
<p class="notes">* ICMR-NIN 2020: men (moderate work). ** Women (moderate work).
*** Boys aged 10–12; girls’ requirements differ. Includes the 2021 corrigendum, as published by FSSAI.</p>
<p class="notes">Percentages are per serving, truncated to two decimals. “Known &lt;0.01%” describes the calculated contribution. “—” means the amount or reference is unavailable.
Adult energy, added sugar and fat use fixed FSSAI pack-label references. Fibre, biotin and pantothenic acid use adequate intake (AI); vitamin E uses the 7.5–10 mg range. Molybdenum uses Codex. Folic acid is converted to dietary folate equivalents (×1.7) for its percentage.</p>
<p class="notes"><a href="${escape(RDA_SOURCE_URL)}">Intake references</a>. Theoretical formulation calculation — not a laboratory assay or regulatory approval.</p>
</section><section aria-label="Product information panel">
<p><strong>Ingredients:</strong> ${escape(label.ingredients.join(", ") || "Not established")}</p>
<p class="notes">${escape(label.ingredientIdentifierSummary)}</p>
${details.sections.map(({ title, text }) => `<p><strong>${escape(title)}:</strong> ${escape(text)}</p>`).join("")}
${details.categoryDeclaration ? `<p><strong>${escape(details.categoryDeclaration)}</strong></p>` : ""}
<dl>${details.pack.map(({ title, text }) => `<div><dt>${escape(title)}:</dt><dd>${escape(text)}</dd></div>`).join("")}</dl>
${barcodeMarkup(details.barcode)}
<p class="notes">${escape(labelPrintReview(result, label, confirmedIdentities))}</p>
${label.hasIncompleteData && !result.assumption_scenario?.active ? '<p class="notes">≥ is the known contribution under incomplete composition coverage. Supplier evidence can change this value.</p>' : ""}
${label.waterBase && !result.assumption_scenario?.active ? '<p class="notes">Base assumption: water sufficient to make the finished volume; no sugar syrup added. Other ingredients may still contribute energy or macronutrients.</p>' : ""}
${(result.assumption_scenario?.assumptions || []).map((note) => `<p class="notes">${escape(note)}</p>`).join("")}
<p class="notes">INS codes identify additives; they do not establish permission for this product or complete nutrient data. Manufacturer / marketer details must be added separately.</p>
</section></div></main></body></html>`;
}

function render({ report, options, confirmations, output }) {
  if (Object.keys(options.productDetails).some((key) => !Object.hasOwn(LABEL_DETAIL_FIELDS, key))) {
    return { error: "Use the product-detail field names from the label editor." };
  }
  for (const [key, allowed] of Object.entries({
    category: ["", "food", "health_supplement", "nutraceutical", "medicine"],
    allergens: ["", "contains", "none"],
    dietaryStatus: ["", "vegetarian", "nonvegetarian"],
  })) {
    if (!allowed.includes((options.productDetails[key] || "").trim())) {
      return { error: `Use a supported value for ${LABEL_DETAIL_FIELDS[key]}.` };
    }
  }
  const confirmedIdentities = new Set();
  for (const { row_number, material_id } of confirmations) {
    const row = row_number > 1 && report.formula_rows[row_number - 1];
    if (!row || row.unresolved || row.material_id !== material_id) {
      return { error: "Confirm only a resolved formula row with its exact material ID." };
    }
    confirmedIdentities.add(identityReviewKey(row));
  }
  options.confirmedIdentities = confirmedIdentities;
  if (options.assumptionEstimate) {
    const eligibility = scenarioEligibility(report, options);
    if (!eligibility.allowed) return { error: eligibility.reason };
  }
  if (output === "json" || output === "markdown") {
    options.productDetails = Object.fromEntries(Object.keys(LABEL_DETAIL_FIELDS).map((key) => [
      key, options.productDetails[key] ?? "",
    ]));
    return buildReportDownload(report, options, output);
  }
  const result = buildAssumptionScenario(report, options);
  const label = buildNutritionLabel(result, options);
  if (output === "checklist") {
    const readiness = buildResultReadiness(result, options);
    return { product_name: label.productName, readiness, checklist: senderChecklist(readiness, label.productName, label) };
  }
  return { product_name: label.productName, html: printableLabel(result, label, options) };
}

const input = JSON.parse(readFileSync(0, "utf8"));
process.stdout.write(JSON.stringify(render(input)));
