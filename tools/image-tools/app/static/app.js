// Image Tools page. Inside Workbench, files come as real paths (pickers, drops,
// "Open With"); in a plain browser they are uploaded and results go to Downloads.
const $ = (id) => document.getElementById(id);
const wb = () => window.workbench || null;
const S = { files: [], byId: new Map(), job: null, info: null, modelTimer: null, applying: false };
const KEY = "image-tools.options.v2";
const FORMAT_NAMES = { jpg: "JPG", png: "PNG", webp: "WebP", heic: "HEIC", avif: "AVIF", gif: "GIF", tiff: "TIFF", bmp: "BMP" };

// ---- helpers ---------------------------------------------------------------------------------

async function api(path, body) {
  let r;
  try {
    r = await fetch(path, body === undefined ? {} : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
  } catch {
    throw new Error("Image Tools isn't responding. Its server may have stopped: reopen the tool.");
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `${r.status} ${r.statusText}`);
  return data;
}
function msg(text, kind = "") { const m = $("msg"); m.textContent = text || ""; m.className = kind; m.title = text || ""; }
function fmtSize(n) {
  if (n == null) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1048576) return `${Math.round(n / 1024)} KB`;
  return `${(n / 1048576).toFixed(n < 10 * 1048576 ? 1 : 0)} MB`;
}
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
const radio = (name) => document.querySelector(`input[name=${name}]:checked`).value;
const setRadio = (name, v) => { const r = document.querySelector(`input[name=${name}][value="${v}"]`); if (r) r.checked = true; };

// ---- options ---------------------------------------------------------------------------------

function readOptions() {
  return {
    remove_bg: $("removeBg").checked,
    background: radio("bgFill") === "color" ? $("bgColor").value : "transparent",
    trim: $("trim").checked,
    resize: $("resize").value,
    width: +$("width").value || 0, height: +$("height").value || 0, percent: +$("percent").value || 0,
    enlarge: $("enlarge").checked,
    format: $("format").value,
    quality: +$("quality").value,
    target_kb: $("useTarget").checked ? (+$("targetKb").value || 0) : 0,
    png_colors: +$("pngColors").value,
    strip_metadata: $("strip").checked,
    out_dir: radio("dest") === "folder" ? $("outDir").value.trim() : "",
    suffix: $("suffix").value,
  };
}

// Everything the panel shows, including values that aren't sent (for saving and presets).
function readForm() {
  return { ...readOptions(), _fill: radio("bgFill"), _color: $("bgColor").value, _dest: radio("dest"), _outDir: $("outDir").value,
    _useTarget: $("useTarget").checked, _targetKb: +$("targetKb").value, _preset: $("preset").value };
}

function writeForm(o) {
  const set = (id, v) => { if (v === undefined || v === null) return; const e = $(id); if (e.type === "checkbox") e.checked = !!v; else e.value = v; };
  set("removeBg", o.remove_bg); set("trim", o.trim); set("resize", o.resize);
  set("width", o.width || undefined); set("height", o.height || undefined); set("percent", o.percent || undefined);
  set("enlarge", o.enlarge);
  if (o.format && [...$("format").options].some((x) => x.value === o.format)) set("format", o.format);
  set("quality", o.quality || undefined);
  set("useTarget", o._useTarget); set("targetKb", o._targetKb || undefined);
  if (o.png_colors !== undefined) set("pngColors", String(o.png_colors));
  set("strip", o.strip_metadata); set("suffix", o.suffix);
  set("outDir", o._outDir); set("bgColor", o._color);
  if (o._dest) setRadio("dest", o._dest);
  if (o._fill) setRadio("bgFill", o._fill);
}

const PRESETS = {
  heic: { remove_bg: false, resize: "none", format: "jpg", quality: 90, _useTarget: false, strip_metadata: false, suffix: "" },
  web: { remove_bg: false, resize: "fit", width: 1920, height: 1920, enlarge: false, format: "webp", quality: 80, _useTarget: false, strip_metadata: true, suffix: "" },
  email: { remove_bg: false, resize: "fit", width: 1280, height: 1280, enlarge: false, format: "jpg", quality: 85, _useTarget: true, _targetKb: 300, strip_metadata: true, suffix: "-small" },
  cutout: { remove_bg: true, _fill: "transparent", trim: false, resize: "none", format: "png", png_colors: 0, _useTarget: false, suffix: "-cutout" },
};

function applyPreset(id) {
  if (!PRESETS[id]) return;
  S.applying = true;
  writeForm(PRESETS[id]);
  S.applying = false;
  sync();
}

// A preset stays selected only while the form still matches it.
function matchesPreset(id) {
  const p = PRESETS[id], f = readForm();
  return Object.entries(p).every(([k, v]) => f[k] === v);
}

function sync() {
  const o = readForm();
  if (!S.applying && o._preset && !matchesPreset(o._preset)) $("preset").value = "";

  $("bgOpts").hidden = !o.remove_bg;
  $("bgColor").disabled = o._fill !== "color";

  const r = o.resize;
  $("sizeRow").hidden = r === "none";
  $("wLbl").hidden = !["fit", "fill", "width"].includes(r);
  $("hLbl").hidden = !["fit", "fill", "height"].includes(r);
  $("pLbl").hidden = r !== "percent";
  $("enlargeRow").hidden = !["fit", "width", "height"].includes(r);

  const f = S.info?.formats.find((x) => x.id === o.format);
  const lossy = o.format === "same" || !!(f && f.lossy);
  $("qualityRow").hidden = !lossy;
  $("targetRow").hidden = !lossy;
  $("pngRow").hidden = !(o.format === "png" || o.format === "same");
  $("qualityVal").textContent = o.quality;
  $("targetKb").disabled = !o._useTarget;

  // Collapsed sections say what's set inside them.
  const fs = [];
  if (lossy && o._useTarget) fs.push(`under ${o._targetKb} KB`);
  if (o.png_colors && !$("pngRow").hidden) fs.push(`${o.png_colors} colours`);
  if (o.strip_metadata) fs.push("no metadata");
  $("formatSum").textContent = fs.join(", ");
  $("saveSum").textContent = o.suffix ? `adds “${o.suffix}”` : "";
  const ext = o.format === "same" ? "heic" : (f?.ext || "jpg");
  $("nameExample").textContent = `Photo${o.suffix}.${o.remove_bg && !o.background.startsWith("#") && ["jpg", "bmp"].includes(ext) ? "png" : ext}`;

  $("folderRow").hidden = o._dest !== "folder";
  updateRun();
  try { localStorage.setItem(KEY, JSON.stringify(o)); } catch {}
}

// ---- files -----------------------------------------------------------------------------------

function addFiles(list, skipped = []) {
  let added = 0;
  for (const f of list) {
    if (S.byId.has(f.id)) continue;
    const item = { ...f, status: f.error ? "unreadable" : "ready", showResult: true };
    S.files.push(item);
    S.byId.set(f.id, item);
    added++;
  }
  render();
  const parts = [];
  if (added) parts.push(`Added ${plural(added, "image")}`);
  if (list.length && !added) parts.push("Already in the list");
  if (skipped.length) parts.push(`skipped ${plural(skipped.length, "file")} that ${skipped.length === 1 ? "isn't an image" : "aren't images"}: ${skipped.slice(0, 3).join(", ")}${skipped.length > 3 ? "…" : ""}`);
  if (!list.length && !skipped.length) parts.push("No images found there");
  msg(parts.join("; ") + ".", skipped.length && !added ? "err" : "");
}

async function addPaths(paths) {
  if (!paths || !paths.length) return;
  msg("Reading…");
  try { const r = await api("/api/files", { paths }); addFiles(r.files, r.skipped); }
  catch (e) { msg(e.message, "err"); }
}

async function upload(fileList) {
  const files = [...fileList];
  if (!files.length) return;
  msg(`Uploading ${plural(files.length, "file")}…`);
  const fd = new FormData();
  for (const f of files) fd.append("files", f, f.name);
  try {
    const r = await fetch("/api/upload", { method: "POST", headers: { "X-Image-Tools": "1" }, body: fd });
    const data = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(data.detail || r.statusText);
    addFiles(data.files, data.skipped);
  } catch (e) { msg(e.message, "err"); }
}

async function pickFiles() {
  if (S.job) return;
  if (wb()) {
    const types = S.info ? S.info.read : ["jpg", "jpeg", "png", "heic", "webp"];
    try { addPaths(await wb().openFiles({ types, multiple: true, title: "Add images" })); } catch (e) { msg(e.message, "err"); }
  } else $("filePick").click();
}
async function pickFolder() {
  if (S.job || !wb()) return;
  try { const p = await wb().chooseFolder({ title: "Add the images in a folder" }); if (p) addPaths([p]); } catch (e) { msg(e.message, "err"); }
}

function removeFile(id) {
  const i = S.files.findIndex((f) => f.id === id);
  if (i < 0) return;
  const next = $("list").children[i + 1] || $("list").children[i - 1];
  S.files.splice(i, 1);
  S.byId.delete(id);
  render();
  next?.querySelector(".x")?.focus();     // keep keyboard users in the list
}

// ---- rendering -------------------------------------------------------------------------------

function render() {
  const n = S.files.length;
  $("empty").hidden = n > 0;
  $("list").hidden = n === 0;
  $("clear").hidden = n === 0;
  const total = S.files.reduce((s, f) => s + (f.size || 0), 0);
  $("count").replaceChildren(n ? plural(n, "image") : "No images");
  if (n) $("count").append(el("span", "faint", ` · ${fmtSize(total)}`));

  const list = $("list");
  const existing = new Map([...list.children].map((c) => [c.dataset.id, c]));
  S.files.forEach((f, i) => {
    const row = existing.get(f.id) || makeRow(f);
    existing.delete(f.id);
    updateRow(row, f);
    if (list.children[i] !== row) list.insertBefore(row, list.children[i] || null);
  });
  for (const c of existing.values()) c.remove();
  updateRun();
}

function makeRow(f) {
  const li = el("li", "file");
  li.dataset.id = f.id;
  const thumb = el("button", "thumb");
  const img = el("img");
  img.alt = ""; img.draggable = false; img.decoding = "async"; img.loading = "lazy";
  img.onload = () => img.classList.add("loaded");
  img.onerror = () => { img.hidden = true; thumb.querySelector(".none").hidden = false; };
  const none = el("span", "none", "?"); none.title = "No preview"; none.hidden = true;
  thumb.append(img, none, el("span", "tag"));
  thumb.onclick = () => { f.showResult = !f.showResult; updateRow(li, f); };

  const src = el("div", "src");
  src.append(el("span", "name"), el("span", "meta"));
  const out = el("div", "out");
  const link = el("button", "link name");
  link.onclick = () => f.out && reveal(f.out);
  out.append(link, el("span", "meta"), el("span", "state"));
  const x = el("button", "quiet x", "×");
  x.onclick = () => removeFile(f.id);
  li.append(thumb, src, out, el("span", "delta"), x, el("p", "msgline"));
  return li;
}

const STATE_TEXT = { ready: "", queued: "Waiting", working: "Processing…", done: "", failed: "", unreadable: "" };

function updateRow(li, f) {
  const showing = f.out && f.showResult ? "result" : "original";
  li.className = `file ${f.status}${f.status === "failed" || f.status === "unreadable" ? " failed" : ""}`;
  li.querySelector(".x").setAttribute("aria-label", `Remove ${f.name} from the list`);
  li.querySelector(".x").title = "Remove from the list";
  li.querySelector(".x").disabled = !!S.job;

  const thumb = li.querySelector(".thumb");
  const img = thumb.querySelector("img");
  const src = `/api/thumb/${showing === "result" ? f.out.id : f.id}?size=144`;
  if (f.status !== "unreadable" && img.getAttribute("src") !== src) {
    img.classList.remove("loaded"); img.hidden = false; thumb.querySelector(".none").hidden = true; img.src = src;
  } else if (f.status === "unreadable") { img.hidden = true; thumb.querySelector(".none").hidden = false; }
  thumb.disabled = !f.out;
  thumb.querySelector(".tag").hidden = !f.out;
  thumb.querySelector(".tag").textContent = showing === "result" ? "Result" : "Original";
  thumb.setAttribute("aria-label", f.out ? `Showing the ${showing} of ${f.name}. Switch to the ${showing === "result" ? "original" : "result"}` : `Preview of ${f.name}`);

  const name = li.querySelector(".src .name");
  name.textContent = f.name; name.title = f.path;
  li.querySelector(".src .meta").textContent =
    [f.width ? `${f.width} × ${f.height}` : "", (f.format || "").toUpperCase(), fmtSize(f.size)].filter(Boolean).join(" · ");

  const link = li.querySelector(".out .name"), meta = li.querySelector(".out .meta"), state = li.querySelector(".out .state");
  link.hidden = meta.hidden = !f.out;
  if (f.out) {
    link.textContent = f.out.name;
    link.title = `Show ${f.out.path} in ${S.info?.platform === "windows" ? "Explorer" : "Finder"}`;
    meta.textContent = `${f.out.width} × ${f.out.height} · ${fmtSize(f.out.size)}`;
  }
  state.textContent = STATE_TEXT[f.status] || "";
  state.hidden = !state.textContent;

  const delta = li.querySelector(".delta");
  if (f.out && f.size) {
    const pct = Math.round((1 - f.out.size / f.size) * 100);
    delta.textContent = pct > 0 ? `−${pct}%` : pct < 0 ? `+${-pct}%` : "0%";
    delta.className = `delta${pct < 0 ? " up" : ""}`;
    delta.title = pct < 0 ? "Larger than the original" : "Smaller than the original";
  } else { delta.textContent = ""; delta.title = ""; }

  const line = li.querySelector(".msgline");
  const text = f.error || (f.notes || []).join(" ");
  line.textContent = text;
  line.className = `msgline${f.error ? " err" : ""}`;
  line.hidden = !text;
}

async function reveal(o) {
  try {
    if (wb()) await wb().reveal(o.path);
    else await api("/api/reveal", { id: o.id });
  } catch (e) { msg(e.message, "err"); }
}

const runnable = () => S.files.filter((f) => f.status !== "unreadable");

function updateRun() {
  const n = runnable().length;
  const busy = !!S.job;
  const o = readOptions();
  const model = S.info?.model;
  const needModel = o.remove_bg && !model?.installed;
  const needFolder = radio("dest") === "folder" && !o.out_dir;
  const run = $("run");
  run.disabled = busy || n === 0 || needModel || needFolder;
  run.textContent = busy ? "Processing…" : n ? `Process ${plural(n, "image")}` : "Process";
  $("cancel").hidden = !busy;
  for (const id of ["addFiles", "addFolder", "clear", "emptyAdd", "emptyFolder"]) $(id).disabled = busy;
  for (const x of document.querySelectorAll(".file .x")) x.disabled = busy;
  if (!busy) {
    // Say why the button is disabled, in the place the user is looking.
    const why = n === 0 ? "" : needModel ? (model?.available === false ? "Background removal isn't available on this computer."
      : "Download the background-removal model first.") : needFolder ? "Choose a folder to save to." : "";
    if (why || !S.lastSummary) setStatus(why);
  }
}

function setStatus(text, failedId, isError = false) {
  const s = $("status");
  s.className = isError ? "err" : "";
  s.replaceChildren(text);
  if (failedId) {
    const b = el("button", "link", "Show the first failure");
    b.onclick = () => { const row = $("list").querySelector(`[data-id="${failedId}"]`); row?.scrollIntoView({ block: "center" }); row?.querySelector(".x")?.focus(); };
    s.append(" ", b);
  }
}

// ---- background-removal model ----------------------------------------------------------------

function renderModel() {
  const m = S.info?.model, box = $("model");
  box.replaceChildren();
  if (!m) return;
  if (!m.available) { box.append(el("p", "err", "Background removal isn't available on this computer (ONNX Runtime didn't load).")); return; }
  if (m.installed) { box.append(el("p", "", "Model ready. Runs on this computer; images aren't uploaded.")); return; }
  if (m.downloading) {
    const pct = m.total ? Math.floor((m.received / m.total) * 100) : 0;
    const meter = el("div", "meter"); const fill = el("div"); fill.style.width = `${pct}%`; meter.append(fill);
    meter.setAttribute("role", "progressbar"); meter.setAttribute("aria-valuenow", String(pct)); meter.setAttribute("aria-label", "Model download");
    const line = el("div", "line");
    const stop = el("button", "", "Cancel");
    stop.onclick = () => api("/api/model/cancel", {}).then(refreshInfo).catch((e) => msg(e.message, "err"));
    line.append(el("span", "num", `Downloading model: ${fmtSize(m.received)} of ${fmtSize(m.total)}`), stop);
    box.append(meter, line);
    return;
  }
  box.append(el("p", "", `Needs a one-time ${fmtSize(m.size)} model download. After that it works offline.`));
  if (m.error) box.append(el("p", "err", m.error));
  const go = el("button", "", m.error ? "Retry download" : "Download model");
  go.onclick = async () => {
    try { S.info.model = await api("/api/model/download", {}); renderModel(); watchModel(); } catch (e) { msg(e.message, "err"); }
  };
  const line = el("div", "line"); line.append(go);
  box.append(line);
}

function watchModel() {
  clearTimeout(S.modelTimer);
  S.modelTimer = setTimeout(async () => {
    await refreshInfo();
    if (S.info?.model.downloading) watchModel();
  }, 500);
}

async function refreshInfo() {
  try { S.info = await api("/api/info"); } catch (e) { msg(e.message, "err"); return; }
  $("addFiles").title = `Add images (${S.info.platform === "mac" ? "⌘O" : "Ctrl+O"})`;
  renderModel();
  updateRun();
}

// ---- running ---------------------------------------------------------------------------------

async function run() {
  const files = runnable();
  if (!files.length || S.job) return;
  for (const f of files) { f.status = "queued"; f.error = ""; f.notes = []; f.out = null; }
  S.lastSummary = "";
  render();
  try {
    const { id } = await api("/api/jobs", { ids: files.map((f) => f.id), options: readOptions() });
    S.job = { id };
    $("progress").hidden = false; $("fill").style.width = "0";
    setStatus(`0 of ${files.length}`);
    updateRun();
    poll();
  } catch (e) {
    for (const f of files) f.status = "ready";
    render();
    setStatus(e.message, null, true);
  }
}

async function poll() {
  if (!S.job) return;
  let v;
  try { v = await api(`/api/jobs/${S.job.id}`); }
  catch (e) {
    S.job = null; $("progress").hidden = true;
    for (const f of S.files) if (["queued", "working"].includes(f.status)) f.status = "ready";
    render(); setStatus(e.message, null, true);
    return;
  }
  for (const it of v.items) {
    const f = S.byId.get(it.id);
    if (!f) continue;
    f.status = it.status === "skipped" ? "ready" : it.status === "error" ? "failed" : it.status;
    if (it.out) { f.out = it.out; f.showResult = true; }
    f.error = it.error || "";
    f.notes = it.notes || [];
  }
  render();
  $("fill").style.width = `${v.total ? (v.done / v.total) * 100 : 0}%`;
  if (v.state !== "finished") {
    const failed = v.items.filter((i) => i.status === "error").length;
    setStatus(`${v.done} of ${v.total}${failed ? ` · ${failed} failed` : ""}${v.state === "cancelling" ? " · stopping" : ""}`);
    setTimeout(poll, 300);
    return;
  }
  S.job = null;
  $("progress").hidden = true;
  const ok = v.items.filter((i) => i.status === "done");
  const bad = v.items.filter((i) => i.status === "error");
  const skipped = v.items.filter((i) => i.status === "skipped").length;
  const before = ok.reduce((s, i) => s + (S.byId.get(i.id)?.size || 0), 0);
  const after = ok.reduce((s, i) => s + i.out.size, 0);
  const parts = [`${ok.length} saved`];
  if (before) parts.push(after <= before ? `${fmtSize(before - after)} smaller` : `${fmtSize(after - before)} larger`);
  if (skipped) parts.push(`${skipped} not processed (stopped)`);
  if (bad.length) parts.push(`${bad.length} failed`);
  S.lastSummary = parts.join(" · ");
  setStatus(S.lastSummary + ".", bad[0]?.id, bad.length > 0);
  msg("");
  updateRun();
}

// ---- wiring ----------------------------------------------------------------------------------

async function init() {
  await refreshInfo();
  if (S.info) for (const f of S.info.formats) $("format").append(new Option(FORMAT_NAMES[f.id] || f.id.toUpperCase(), f.id));
  try { const saved = JSON.parse(localStorage.getItem(KEY) || "null"); if (saved) { writeForm(saved); $("preset").value = saved._preset || ""; } } catch {}
  if (!wb()) {
    $("addFolder").hidden = $("emptyFolder").hidden = true;          // folders need Workbench's picker
    $("chooseFolder").hidden = true;
    $("outDir").placeholder = "Folder path (default: Downloads)";
  }
  sync();
  render();

  for (const e of document.querySelectorAll("#panel input, #panel select")) {
    if (e.id === "preset") continue;
    e.addEventListener("input", sync);
    e.addEventListener("change", sync);
  }
  $("preset").onchange = () => { applyPreset($("preset").value); sync(); };
  $("addFiles").onclick = pickFiles;
  $("emptyAdd").onclick = pickFiles;
  $("addFolder").onclick = pickFolder;
  $("emptyFolder").onclick = pickFolder;
  $("clear").onclick = () => { S.files = []; S.byId.clear(); S.lastSummary = ""; setStatus(""); render(); msg(""); $("addFiles").focus(); };
  $("filePick").onchange = (e) => { upload(e.target.files); e.target.value = ""; };
  $("chooseFolder").onclick = async () => {
    try { const p = await wb().chooseFolder({ title: "Save results in" }); if (p) { $("outDir").value = p; sync(); } } catch (e) { msg(e.message, "err"); }
  };
  $("run").onclick = run;
  $("cancel").onclick = () => { if (S.job) api(`/api/jobs/${S.job.id}/cancel`, {}).catch(() => {}); };
  document.addEventListener("keydown", (e) => {
    const mod = e.metaKey || e.ctrlKey;
    if (mod && e.key.toLowerCase() === "o") { e.preventDefault(); pickFiles(); }
    if (mod && e.key === "Enter" && !$("run").disabled) { e.preventDefault(); run(); }
  });

  // Drops: Workbench gives real paths; a plain browser gives File objects to upload.
  const drop = $("drop");
  if (wb()) {
    wb().onOpenFiles((paths) => addPaths(paths));
    wb().onDrag((s) => drop.classList.toggle("on", s === "enter"));
  } else {
    let depth = 0;
    const files = (e) => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
    document.addEventListener("dragenter", (e) => { if (files(e)) { depth++; drop.classList.add("on"); } });
    document.addEventListener("dragleave", (e) => { if (files(e) && --depth <= 0) { depth = 0; drop.classList.remove("on"); } });
    document.addEventListener("dragover", (e) => { if (files(e)) e.preventDefault(); });
    document.addEventListener("drop", (e) => {
      if (!files(e)) return;
      e.preventDefault(); depth = 0; drop.classList.remove("on");
      if (!S.job) upload(e.dataTransfer.files);
    });
  }
}

init();
