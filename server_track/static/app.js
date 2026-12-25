"use strict";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

// ---- File viewer -----------------------------------------------------------------------------

// Documents are parsed in the browser, so very large ones would freeze the tab.
const MAX_DOCUMENT_BYTES = 40 * 1024 * 1024;
const DRAWN_IN_FRAME = ["docx", "sheet", "text"];

function message(title, text) {
  const box = document.createElement("div");
  const heading = document.createElement("strong");
  box.className = "stage-message";
  heading.textContent = title;
  box.append(heading, text);
  return box;
}

/** Draws a document inside a sandboxed frame that cannot reach this page or the session. */
function drawDocument(stage, { url, kind, name }, signal) {
  const frame = document.createElement("iframe");
  const waiting = message("Đang mở file", "");
  const bytes = fetch(url, { signal }).then((response) => {
    if (!response.ok || response.redirected) throw new Error("download failed");
    return response.arrayBuffer();
  });
  const fail = () => {
    if (signal.aborted) return;
    stage.replaceChildren(message(
      "Không mở được file này", "File có thể bị hỏng hoặc có mật khẩu. Bạn vẫn tải về được."));
  };
  bytes.catch(fail);
  window.addEventListener("message", async (event) => {
    if (event.source !== frame.contentWindow) return;
    if (event.data === "ready") {
      const buffer = await bytes.catch(() => null);
      if (buffer) frame.contentWindow?.postMessage({ kind, name, buffer }, "*", [buffer]);
    } else if (event.data === "drawn") {
      waiting.remove();
    } else if (event.data === "failed") {
      fail();
    } else if (event.data === "escape" && panel.open) {
      history.back();
    }
  }, { signal });
  frame.sandbox = "allow-scripts";
  frame.title = name;
  frame.src = "/viewer";
  stage.replaceChildren(frame, waiting);
}

let drawing = new AbortController();

function showVersion(viewer, button) {
  drawing.abort();
  drawing = new AbortController();
  const { version, kind, name, size } = button.dataset;
  const stage = $("[data-stage]", viewer);
  const url = `/version/${version}`;
  $$("[data-version]", viewer).forEach((b) => b.removeAttribute("aria-current"));
  button.setAttribute("aria-current", "true");
  const download = $("[data-download]", viewer);
  download.href = `${url}/download`;
  download.hidden = kind === "lost";

  if (kind === "pdf") {
    const frame = document.createElement("iframe");
    frame.title = name;
    frame.src = `${url}/view#navpanes=0&view=FitH`;
    stage.replaceChildren(frame);
  } else if (kind === "image") {
    const image = new Image();
    image.alt = name;
    image.src = `${url}/view`;
    stage.replaceChildren(image);
  } else if (kind === "lost") {
    stage.replaceChildren(message(
      "Không kịp lưu nội dung", "File bị xóa ngay sau khi xuất hiện, trước khi app chép xong."));
  } else if (!DRAWN_IN_FRAME.includes(kind)) {
    stage.replaceChildren(message(
      "Chưa xem trước được loại file này", "Bấm Tải về để mở bằng phần mềm trên máy."));
  } else if (Number(size) > MAX_DOCUMENT_BYTES) {
    stage.replaceChildren(message(
      "File quá lớn để xem trên web", "Bấm Tải về để mở bằng phần mềm trên máy."));
  } else {
    drawDocument(stage, { url: `${url}/download`, kind, name }, drawing.signal);
  }
}

function mountViewer(root) {
  const viewer = $("[data-viewer]", root);
  if (!viewer) return;
  viewer.addEventListener("click", (event) => {
    const button = event.target.closest("[data-version]");
    if (button) showVersion(viewer, button);
  });
  showVersion(viewer, $("[data-version][aria-current]", viewer));
}

// ---- Panel over the current list -------------------------------------------------------------

const panel = $("[data-panel]");
const fileLinks = $$("a[data-file]");
let current = -1;
let loading = 0;

async function loadFile(index) {
  const link = fileLinks[index];
  const turn = ++loading;
  current = index;
  let html = "";
  try {
    const response = await fetch(`${link.getAttribute("href")}&partial=1`);
    if (response.ok && !response.redirected) html = await response.text();
  } catch { /* Handled below: the full page shows the login or the error. */ }
  if (turn !== loading) return;
  if (!html) {
    location.href = link.href;
    return;
  }
  panel.innerHTML = html;
  $("[data-previous]", panel).disabled = index === 0;
  $("[data-next]", panel).disabled = index === fileLinks.length - 1;
  if (!panel.open) panel.showModal();
  mountViewer(panel);
  $("[data-close]", panel).focus();
}

function step(offset) {
  const next = current + offset;
  if (!fileLinks[next]) return;
  history.replaceState({ file: next }, "", fileLinks[next].href);
  loadFile(next);
}

function hidePanel() {
  loading++;
  drawing.abort();
  if (panel.open) panel.close();
  panel.replaceChildren();
  fileLinks[current]?.focus();
}

document.addEventListener("click", (event) => {
  const link = event.target.closest("a[data-file]");
  if (!link || event.button || event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  const index = fileLinks.indexOf(link);
  history.pushState({ file: index }, "", link.href);
  loadFile(index);
});
panel?.addEventListener("click", (event) => {
  // The dialog itself is only hit when the click lands outside its content.
  if (event.target === panel || event.target.closest("[data-close]")) history.back();
  else if (event.target.closest("[data-previous]")) step(-1);
  else if (event.target.closest("[data-next]")) step(1);
});
panel?.addEventListener("cancel", (event) => {
  event.preventDefault();
  history.back();
});
window.addEventListener("popstate", (event) => {
  if (fileLinks[event.state?.file]) loadFile(event.state.file);
  else if (panel?.open) hidePanel();
});
document.addEventListener("keydown", (event) => {
  if (panel?.open) {
    if (event.key === "ArrowLeft") step(-1);
    if (event.key === "ArrowRight") step(1);
  } else if (event.key === "/" && !event.target.closest("input, select, textarea")) {
    event.preventDefault();
    $(".search input")?.focus();
  }
});

// ---- Filters ---------------------------------------------------------------------------------

$$("[data-autosubmit]").forEach((form) => {
  form.addEventListener("change", () => form.requestSubmit());
  form.addEventListener("formdata", ({ formData }) => {
    // Keeps empty and default filters out of the address bar.
    for (const [key, value] of [...formData]) {
      if (!value || value === form.elements[key].dataset.default) formData.delete(key);
    }
  });
});

/** Lower case without accents, because names in the user list may lack them. */
const plain = (text) => text.toLowerCase().normalize("NFD").replace(/\p{M}/gu, "").replace(/đ/g, "d");

function arrangeMachines() {
  const text = plain($("[data-machine-filter]").value.trim());
  const key = $("[data-machine-sort]").value;
  const hideEmpty = $("[data-machine-empty]").checked;
  let shown = 0;
  $$("[data-machines]").forEach((list) => {
    const items = [...list.children];
    items.forEach((item) => {
      const { name, user, files } = item.dataset;
      item.hidden = !plain(`${name} ${user}`).includes(text) || (hideEmpty && files === "0");
      shown += !item.hidden;
    });
    items.sort((a, b) => (key === "name" ? 0 : b.dataset[key] - a.dataset[key])
      || a.dataset.name.localeCompare(b.dataset.name, "vi", { numeric: true }));
    list.append(...items);
    list.closest("section").hidden = items.every((item) => item.hidden);
  });
  $("[data-machine-none]").hidden = shown > 0;
}
const machineTools = $("[data-machine-tools]");
if (machineTools) {
  machineTools.addEventListener("input", arrangeMachines);
  arrangeMachines(); // The browser may have restored the controls after "back".
}

// ---- Live status -----------------------------------------------------------------------------

const PULSE_MS = 15000;

async function pulse() {
  if (document.hidden) return;
  let state;
  try {
    const response = await fetch(`/api/pulse?after=${document.body.dataset.newest}`);
    if (response.redirected || !response.ok) return;
    state = await response.json();
  } catch {
    state = { changes: 0, problem: "Mất kết nối tới Server Track.", scanned: "Mất kết nối" };
  }
  const health = $("[data-health]");
  health.classList.toggle("bad", Boolean(state.problem));
  $("span", health).textContent = state.scanned;
  const alert = $("[data-problem]");
  alert.hidden = !state.problem;
  $("span", alert).textContent = state.problem;
  const toast = $("[data-toast]");
  toast.hidden = !state.changes;
  toast.textContent = `${state.changes} thay đổi mới, bấm để xem`;
}

if (panel) {
  setInterval(pulse, PULSE_MS);
  document.addEventListener("visibilitychange", pulse);
  mountViewer($("main"));
}
