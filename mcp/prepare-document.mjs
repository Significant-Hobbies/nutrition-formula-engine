import { createRequire } from "node:module";
import { dirname, join, sep } from "node:path";
import { createCanvas, loadImage } from "@napi-rs/canvas";
import { imageSize } from "image-size";
import { getDocument } from "pdfjs-dist/legacy/build/pdf.mjs";
import { createWorker, OEM, PSM } from "tesseract.js";
import { normalizePages, normalizeText } from "../public/input-normalizer.js";
import { MAX_PDF_PAGES, pdfPageText } from "../public/pdf-page-text.js";

const require = createRequire(import.meta.url);
const MAX_RASTER_PIXELS = 12_000_000;
const MAX_RASTER_DIMENSION = 8192;
const IMAGE_TYPES = new Set(["png", "jpg", "webp", "bmp"]);
const pdfRoot = dirname(require.resolve("pdfjs-dist/package.json"));
const langPath = join(dirname(require.resolve("@tesseract.js-data/eng")), "4.0.0_best_int");

class DocumentPreparationError extends Error {
  name = "DocumentPreparationError";
}

function checkRaster(width, height) {
  if (!Number.isInteger(width) || !Number.isInteger(height) || width < 1 || height < 1 ||
      width > MAX_RASTER_DIMENSION || height > MAX_RASTER_DIMENSION ||
      width * height > MAX_RASTER_PIXELS) {
    throw new DocumentPreparationError("Use an image or rendered page of at most 12 megapixels and 8192 pixels per side.");
  }
}

async function withOcr(run) {
  const worker = await createWorker("eng", OEM.LSTM_ONLY, { langPath, cacheMethod: "none" });
  try {
    await worker.setParameters({ tessedit_pageseg_mode: PSM.SINGLE_BLOCK, preserve_interword_spaces: "1" });
    return await run(async (bytes, scope) => {
      const { data } = await worker.recognize(bytes);
      if (!data.text.trim()) throw new DocumentPreparationError("OCR did not recover any text from this image.");
      return {
        text: data.text,
        ocr: {
          engine: "Tesseract.js 7 / LSTM", language: "eng", scope,
          confidence: Number.isFinite(data.confidence) ? data.confidence : null,
        },
      };
    });
  } finally {
    await worker.terminate();
  }
}

async function prepareImage(bytes, options) {
  let size;
  try {
    size = imageSize(bytes);
  } catch {
    throw new DocumentPreparationError("Supply a readable PNG, JPEG, WebP, or BMP image.");
  }
  if (!IMAGE_TYPES.has(size.type)) throw new DocumentPreparationError("Supply a PNG, JPEG, WebP, or BMP image.");
  checkRaster(size.width, size.height);
  let input = bytes;
  if (size.type === "webp") {
    const image = await loadImage(bytes);
    const canvas = createCanvas(size.width, size.height);
    canvas.getContext("2d").drawImage(image, 0, 0);
    input = canvas.toBuffer("image/png");
  }
  const { text, ocr } = await withOcr((recognize) => recognize(input, "image"));
  const sourceRows = text.split(/\r\n|\r|\n/).map(() => ({ ocr }));
  return normalizeText(text, "image OCR", { ...options, sourceRows });
}

async function renderForOcr(page) {
  const viewport = page.getViewport({ scale: 2 });
  const width = Math.ceil(viewport.width);
  const height = Math.ceil(viewport.height);
  checkRaster(width, height);
  const canvas = createCanvas(width, height);
  const context = canvas.getContext("2d", { alpha: false });
  await page.render({ canvasContext: context, viewport }).promise;
  return canvas.toBuffer("image/png");
}

async function preparePdf(bytes, options) {
  const loading = getDocument({
    data: new Uint8Array(bytes),
    enableXfa: false,
    useWorkerFetch: false,
    maxImageSize: MAX_RASTER_PIXELS,
    standardFontDataUrl: join(pdfRoot, "standard_fonts") + sep,
    cMapUrl: join(pdfRoot, "cmaps") + sep,
    wasmUrl: join(pdfRoot, "wasm") + sep,
  });
  try {
    let pdf;
    try {
      pdf = await loading.promise;
    } catch {
      throw new DocumentPreparationError("The PDF could not be opened. Supply an unencrypted PDF.");
    }
    if (pdf.numPages > MAX_PDF_PAGES) {
      throw new DocumentPreparationError(`Supply up to ${MAX_PDF_PAGES} PDF pages. This file has ${pdf.numPages}.`);
    }
    const pages = [];
    const pageTexts = [];
    for (let index = 1; index <= pdf.numPages; index += 1) {
      const page = await pdf.getPage(index);
      const text = pdfPageText((await page.getTextContent()).items);
      const empty = !text && (await page.getOperatorList()).fnArray.length === 0;
      pages.push(page);
      pageTexts.push({ text, empty });
    }
    if (pageTexts.some(({ text }) => text.trim()) && pageTexts.every(({ text, empty }) => text.trim() || empty)) {
      try {
        return normalizePages(pageTexts, "PDF embedded text", options);
      } catch {
        // The browser also retries layout-heavy embedded text with page OCR.
      }
    }
    const recognizedPages = await withOcr(async (recognize) => {
      const results = [];
      for (const [index, page] of pages.entries()) {
        if (pageTexts[index].empty) {
          results.push({ text: "" });
          continue;
        }
        const rendered = await renderForOcr(page);
        try {
          results.push(await recognize(rendered, "page"));
        } catch {
          throw new DocumentPreparationError(`Could not recover text from nonblank PDF page ${index + 1}. Check this page or enter its rows manually.`);
        }
      }
      return results;
    });
    return normalizePages(recognizedPages, "PDF OCR", options);
  } finally {
    await loading.destroy().catch(() => {});
  }
}

export function prepareDocument(bytes, format, options) {
  return format === "pdf" ? preparePdf(bytes, options) : prepareImage(bytes, options);
}
