import { buildAssumptionScenario } from "./assumption-scenario.js";
import { sourceMarkdown } from "./input-provenance.js";
import { buildNutritionLabel, identityReviewKey } from "./nutrition-label.js";
import { buildResultReadiness, readinessMarkdown } from "./result-readiness.js";

export function reviewSignature(result) {
  return JSON.stringify([result.basis_label, result.label_batch_quantity,
    result.calculation?.nutrition_catalog_fingerprint, result.formula_rows.map(identityReviewKey)]);
}

export function snapshotLabelReview(result, options) {
  return {
    signature: reviewSignature(result),
    inputBasis: options.inputBasis,
    productName: options.productName,
    servingSize: options.servingSize,
    servingsPerPack: options.servingsPerPack,
    amountBasis: options.amountBasis,
    waterBase: options.waterBase,
    assumptionEstimate: options.assumptionEstimate,
    productDetails: options.productDetails,
    confirmedIdentities: [...options.confirmedIdentities],
  };
}

export function buildReportSnapshot(result, options) {
  const active = buildAssumptionScenario(result, options);
  const exportResult = structuredClone(active);
  exportResult.readiness = buildResultReadiness(active, options);
  exportResult.label_review = snapshotLabelReview(result, options);
  try { exportResult.label = buildNutritionLabel(active, options); }
  catch { exportResult.label = null; }
  delete exportResult.markdown;
  if (active.assumption_scenario?.active) {
    exportResult.source_result = structuredClone(result);
    delete exportResult.source_result.markdown;
  }
  return exportResult;
}

function currentOutputMarkdown(snapshot) {
  const label = snapshot.label;
  const basis = snapshot.label_review.amountBasis === "serving" ? "perServing" : "perBasis";
  const lines = [`# ${label?.productName || snapshot.product_name}`, "",
    readinessMarkdown(snapshot.readiness, snapshot.product_name), "", "## Output assumptions", "",
    ...(snapshot.report_assumptions || []).map((assumption) => `- ${assumption}`), ""];
  if (label) {
    lines.push(`## ${label.inputOnly ? "Input-only ingredient sheet" : "Nutrition label"} — ${basis === "perServing" ? label.servingLabel : label.basisLabel}`, "",
      label.inputOnly ? "Original ingredient quantities and units are shown as supplied. Nutrient totals and RDA have not been calculated."
        : `RDA percentages use the ${label.servingSize} ${label.servingUnit} dose. Men/women: moderate work; child reference: boys aged 10–12. B5 uses adequate intake (AI).`, "",
      `| ${label.inputOnly ? "Ingredient" : "Nutrient"} | Amount | Men | Women | Boys 10–12 |`, "|---|---:|---:|---:|---:|");
    for (const group of label.groups) {
      lines.push(`| **${group.name}** | | | | |`);
      for (const nutrient of group.nutrients) lines.push(`| ${nutrient.name}${nutrient.sourceLabel ? ` (${nutrient.sourceLabel})` : ""} | ${nutrient[basis]} ${nutrient.unit} | ${nutrient.rda.men} | ${nutrient.rda.women} | ${nutrient.rda.children} |`);
    }
    if (label.unavailableSummary) lines.push("", label.unavailableSummary);
    lines.push("", "## Ingredient statement", "", label.ingredients.join(", "), "");
    lines.push("## Ingredient INS status", "", "| Ingredient | INS status |", "|---|---|",
      ...label.ingredientDetails.map((item) => `| ${item.name} | ${item.insStatusLabel} |`), "");
    lines.push("## Product declarations", "", `Category: ${label.productDetails.category}. Dietary status: ${label.productDetails.dietary}.`, "",
      ...label.productDetails.sections.map((section) => `**${section.title}:** ${section.text}`), "",
      ...label.productDetails.pack.map((item) => `**${item.title}:** ${item.text}`), "",
      `**Barcode:** ${label.productDetails.barcode.valid ? label.productDetails.barcode.digits : label.productDetails.barcode.issue}`, "",
      label.productDetails.categoryDeclaration, label.productDetails.note, "",
      "## Additive identity review", "", ...label.additiveIssues.map((issue) => `- ${issue.ingredient}: ${issue.needed}`), "",
      `[${label.additiveReference.title}](${label.additiveReference.url})`, label.additiveReference.scope, "");
  } else lines.push("Serving details are invalid or missing; specify the dose before finalizing per-serving output.", "");
  if (snapshot.assumption_scenario?.active) lines.push("Original source results are retained separately in the JSON download. Assumed zero macros are not measured zeros.", "");
  lines.push(sourceMarkdown(snapshot.formula_rows, snapshot.input_provenance?.unparsed_rows));
  return lines.join("\n");
}

export function buildReportDownload(result, options, format) {
  const snapshot = buildReportSnapshot(result, options);
  const base = result.product_name.toLowerCase().replace(/[^a-z0-9]+/g, "-");
  return format === "json"
    ? { fileName: `${base}.json`, mediaType: "application/json;charset=utf-8", contents: `${JSON.stringify(snapshot, null, 2)}\n` }
    : { fileName: `${base}-report.md`, mediaType: "text/markdown;charset=utf-8", contents: currentOutputMarkdown(snapshot) };
}
