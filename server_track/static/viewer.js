"use strict";
// Runs in a sandboxed frame without an origin: whatever a document contains stays in here.

const VENDOR = {
  zip: "/static/vendor/jszip-3.10.2.min.js",
  docx: "/static/vendor/docx-preview-0.4.1.min.js",
  sheet: "/static/vendor/xlsx-0.20.3.full.min.js",
};
const MAX_ROWS = 2000;
const MAX_COLUMNS = 100;
const MAX_TEXT = 2_000_000;
const DEFAULT_COLUMN_PX = 88;
const ROW_NUMBER_PX = 46;
const root = document.getElementById("document");
const tabs = document.getElementById("tabs");
const note = document.getElementById("note");

function load(src) {
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = src;
    script.onload = resolve;
    script.onerror = reject;
    document.head.append(script);
  });
}

function say(text) {
  note.textContent = text;
  note.hidden = !text;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function decode(buffer) {
  const bytes = new Uint8Array(buffer);
  if (bytes[0] === 0xff && bytes[1] === 0xfe) return new TextDecoder("utf-16le").decode(bytes);
  for (const encoding of ["utf-8", "shift_jis"]) {
    try {
      return new TextDecoder(encoding, { fatal: true }).decode(bytes);
    } catch { /* Try the next encoding. */ }
  }
  return new TextDecoder("windows-1258").decode(bytes);
}

function drawText({ buffer }) {
  const text = decode(buffer);
  if (text.length > MAX_TEXT) say("File dài, chỉ hiện phần đầu. Tải về để xem đủ.");
  root.replaceChildren(element("pre", text.slice(0, MAX_TEXT)));
}

async function drawDocx({ buffer }) {
  await load(VENDOR.zip);
  await load(VENDOR.docx);
  await docx.renderAsync(buffer, root, null, { useBase64URL: true });
}

// ---- Spreadsheets ----------------------------------------------------------------------------

/** Merged areas: the size of each top-left cell, and the cells it covers. */
function mergedCells(sheet, last) {
  const spans = new Map();
  const covered = new Set();
  for (const { s, e } of sheet["!merges"] ?? []) {
    const endRow = Math.min(e.r, last.r);
    const endColumn = Math.min(e.c, last.c);
    spans.set(`${s.r},${s.c}`, [endRow - s.r + 1, endColumn - s.c + 1]);
    for (let r = s.r; r <= endRow; r++) {
      for (let c = s.c; c <= endColumn; c++) {
        if (r !== s.r || c !== s.c) covered.add(`${r},${c}`);
      }
    }
  }
  return { spans, covered };
}

function columnWidth(info) {
  return info?.hidden ? 0 : Math.min(Math.max(info?.wpx ?? DEFAULT_COLUMN_PX, 24), 600);
}

function drawColumns(table, sheet, first, last) {
  const group = element("colgroup");
  const letters = element("tr");
  const widths = [ROW_NUMBER_PX];
  letters.append(element("th", ""));
  for (let c = first.c; c <= last.c; c++) {
    widths.push(columnWidth(sheet["!cols"]?.[c]));
    letters.append(element("th", XLSX.utils.encode_col(c)));
  }
  for (const width of widths) {
    const column = element("col");
    column.style.width = `${width}px`;
    if (!width) column.style.visibility = "collapse";
    group.append(column);
  }
  table.style.width = `${widths.reduce((a, b) => a + b)}px`;
  table.append(group, letters);
}

function drawCell(cell) {
  const node = element("td", cell ? cell.w ?? String(cell.v ?? "") : "");
  if (cell?.t === "n") node.className = "number";
  const fill = cell?.s?.patternType === "solid" && cell.s.fgColor?.rgb;
  if (fill) node.style.backgroundColor = `#${fill.slice(-6)}`;
  return node;
}

function drawSheet(sheet) {
  say("");
  window.scrollTo(0, 0);
  if (!sheet["!ref"]) {
    root.replaceChildren(element("pre", "Sheet trống."));
    return;
  }
  const { s: first, e: end } = XLSX.utils.decode_range(sheet["!ref"]);
  const last = {
    r: Math.min(end.r, first.r + MAX_ROWS - 1),
    c: Math.min(end.c, first.c + MAX_COLUMNS - 1),
  };
  if (last.r < end.r || last.c < end.c) {
    say(`Sheet lớn, chỉ hiện ${MAX_ROWS} dòng và ${MAX_COLUMNS} cột đầu. Tải về để xem đủ.`);
  }
  const { spans, covered } = mergedCells(sheet, last);
  const table = element("table");
  drawColumns(table, sheet, first, last);
  for (let r = first.r; r <= last.r; r++) {
    if (sheet["!rows"]?.[r]?.hidden) continue;
    const row = element("tr");
    row.append(element("th", String(r + 1)));
    for (let c = first.c; c <= last.c; c++) {
      if (covered.has(`${r},${c}`)) continue;
      const cell = drawCell(sheet[XLSX.utils.encode_cell({ r, c })]);
      const span = spans.get(`${r},${c}`);
      if (span) [cell.rowSpan, cell.colSpan] = span;
      row.append(cell);
    }
    table.append(row);
  }
  const holder = element("div", undefined, "sheet");
  holder.append(table);
  root.replaceChildren(holder);
}

async function drawWorkbook({ buffer, name }) {
  await load(VENDOR.sheet);
  const options = { cellStyles: true, sheetRows: MAX_ROWS + 1 };
  const book = name.toLowerCase().endsWith(".csv")
    ? XLSX.read(decode(buffer), { ...options, type: "string", raw: true })
    : XLSX.read(buffer, options);
  const visible = book.SheetNames.filter((_, i) => !book.Workbook?.Sheets?.[i]?.Hidden);
  const buttons = visible.map((sheetName) => {
    const button = element("button", sheetName);
    button.onclick = () => {
      buttons.forEach((b) => b.removeAttribute("aria-current"));
      button.setAttribute("aria-current", "true");
      drawSheet(book.Sheets[sheetName]);
    };
    return button;
  });
  tabs.append(...buttons);
  tabs.hidden = buttons.length < 2;
  buttons[0].click();
}

// ---- Messages from the page ------------------------------------------------------------------

const DRAW = { text: drawText, docx: drawDocx, sheet: drawWorkbook };

window.addEventListener("message", async (event) => {
  if (event.source !== parent) return;
  try {
    await DRAW[event.data.kind](event.data);
    parent.postMessage("drawn", "*");
  } catch (error) {
    console.error(error);
    parent.postMessage("failed", "*");
  }
});
document.addEventListener("keydown", (event) => {
  // Keys pressed in here never reach the page, which would leave Esc dead after a click.
  if (event.key === "Escape") parent.postMessage("escape", "*");
});
parent.postMessage("ready", "*");
