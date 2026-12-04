export const MAX_PDF_PAGES = 8;

export function pdfPageText(items) {
  const lines = new Map();
  for (const item of items) {
    if (!item.str?.trim() || !item.transform) continue;
    const y = Math.round(item.transform[5] / 4) * 4;
    if (!lines.has(y)) lines.set(y, []);
    lines.get(y).push({ x: item.transform[4], text: item.str.trim() });
  }
  return [...lines.entries()]
    .sort(([yA], [yB]) => yB - yA)
    .map(([, pieces]) => pieces.sort((a, b) => a.x - b.x).map((piece) => piece.text).join(" "))
    .join("\n");
}
