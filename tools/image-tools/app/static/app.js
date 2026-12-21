// Image Tools page. Inside Workbench, files come as real paths (pickers, drops,
// "Open With"); in a plain browser they are uploaded and results go to Downloads.
const $ = (id) => document.getElementById(id);
const wb = () => window.workbench || null;
const S = { files: [], byId: new Map(), job: null, info: null, polling: null, modelTimer: null };
const KEY = "image-tools.options.v1";

// ---- helpers ---------------------------------------------------------------------------------

async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `${r.status} ${r.statusText}`);
  return data;
}
function msg(text, kind = "") { const m = $("msg"); m.textContent = text || ""; m.className = kind; m.title = text || ""; }
function fmtSize(n) {
  if (n == null) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / 1048576).toFixed(n < 10 * 1048576 ? 1 : 0)} MB`;
}
function el(tag, cls, text) { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; }
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;

// ---- options ---------------------------------------------------------------------------------

function readOptions() {
  const dest = document.querySelector("input[name=dest]:checked").value;
  const fill = document.querySelector("input[name=bgFill]:checked").value;
  return {
    remove_bg: $("removeBg").checked,
    background: fill === "color" ? $("bgColor").value : "transparent",
    trim: $("trim").checked,
    resize: $("resize").value,
    width: +$("width").value || 0, height: +$("height").value || 0, percent: +$("percent").value || 0,
    enlarge: $("enlarge").checked,
    format: $("format").value,
    quality: +$("quality").value,
    target_kb: $("useTarget").checked ? (+$("targetKb").value || 0) : 0,
    png_colors: +$("pngColors").value,
    strip_metadata: $("strip").checked,
    out_dir: dest === "folder" ? $("outDir").value.trim() : "",
    suffix: $("suffix").value,
    _dest: dest, _outDir: $("outDir").value, _fill: fill, _useTarget: $("useTarget").checked,
    _targetKb: +$("targetKb").value,
  };
}

function writeOptions(o) {
  const set = (id, v) => { if (v !== undefined && v !== null) $(id)[typeof v === "boolean" ? "checked" : "value"] = v; };
  set("removeBg", o.remove_bg); set("trim", o.trim); set("resize", o.resize);
  if (o.width) set("width", o.width); if (o.height) set("height", o.height); if (o.percent) set("percent", o.percent);
  set("enlarge", o.enlarge);
  if (o.format && [...$("format").options].some((x) => x.value === o.format)) set("format", o.format);
  if (o.quality) set("quality", o.quality);
  if (o._useTarget !== undefined) set("useTarget", o._useTarget);
  if (o._targetKb) set("targetKb", o._targetKb);
  if (o.png_colors !== undefined) set("pngColors", String(o.png_colors));
  set("strip", o.strip_metadata); set("suffix", o.suffix);
  if (o._outDir !== undefined) set("outDir", o._outDir);
  if (o._dest) document.querySelector(`input[name=dest][value=${o._dest}]`).checked = true;
  if (o._fill) document.querySelector(`input[name=bgFill][value=${o._fill}]`).checked = true;
  if (o.background && o.background.startsWith("#")) set("bgColor", o.background);
  sync();
}

function save() { try { localStorage.setItem(KEY, JSON.stringify(readOptions())); } catch {} }

const PRESETS = {
  heic: { remove_bg: false, resize: "none", format: "jpg", quality: 90, _useTarget: false, strip_metadata: false, suffix: "" },
  web: { remove_bg: false, resize: "fit", width: 1920, height: 1920, enlarge: false, format: "webp", quality: 80, _useTarget: false, strip_metadata: true, suffix: "" },
  email: { remove_bg: false, resize: "fit", width: 1280, height: 1280, enlarge: false, format: "jpg", quality: 80, _useTarget: true, _targetKb: 300, strip_metadata: true, suffix: "-small" },
  cutout: { remove_bg: true, _fill: "transparent", trim: false, resize: "none", format: "png", png_colors: 0, _useTarget: false, suffix: "-cutout" },
};

function sync() {
  const o = readOptions();
  $("bgOpts").classList.toggle("off", !o.remove_bg);
  $("bgColor").disabled = o._fill !== "color";
  $("trim").closest("label").hidden = false;
  const r = o.resize;
  $("sizeRow").hidden = r === "none";
  $("enlargeRow").hidden = !["fit", "width", "height"].includes(r);
  $("wLbl").hidden = !["fit", "fill", "width"].includes(r);
  $("hLbl").hidden = !["fit", "fill", "height"].includes(r);
  $("pLbl").hidden = r !== "percent";
  $("pxNote").hidden = r === "percent";
  const f = S.info?.formats.find((x) => x.id === o.format);
  const lossyPossible = o.format === "same" || (f && f.lossy);
  $("lossyOpts").hidden = !lossyPossible;
  $("pngOpts").hidden = !(o.format === "png" || o.format === "same");
  $("qualityVal").textContent = $("quality").value;
  $("targetKb").disabled = !$("useTarget").checked;
  $("outDir").hidden = o._dest !== "folder";
  $("chooseFolder").disabled = o._dest !== "folder";
  updateRun();
  save();
}

// ---- files -----------------------------------------------------------------------------------

function addFiles(list, skipped = []) {
  let added = 0;
  for (const f of list) {
    if (S.byId.has(f.id)) continue;
    const item = { ...f, status: f.error ? "error" : "ready", showAfter: true };
    S.files.push(item);
    S.byId.set(f.id, item);
    added++;
  }
  render();
  const parts = [];
  if (added) parts.push(`Added ${plural(added, "image")}`);
  if (skipped.length) parts.push(`skipped ${plural(skipped.length, "file")} that ${skipped.length === 1 ? "isn't an image" : "aren't images"}`);
  if (!added && !skipped.length && list.length) parts.push("Those images are already in the list");
  if (parts.length) msg(parts.join(", ") + ".", skipped.length && !added ? "err" : "");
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
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || r.statusText);
    addFiles(data.files, data.skipped);
  } catch (e) { msg(e.message, "err"); }
}

async function pickFiles() {
  if (wb()) {
    const types = S.info ? S.info.read : ["jpg", "jpeg", "png", "heic", "webp"];
    addPaths(await wb().openFiles({ types, multiple: true, title: "Add images" }));
  } else $("filePick").click();
}
async function pickFolder() {
  if (wb()) { const p = await wb().chooseFolder({ title: "Add the images in a folder" }); if (p) addPaths([p]); }
  else msg("Adding folders needs Workbench: drop the images here instead.", "err");
}

function removeFile(id) {
  const i = S.files.findIndex((f) => f.id === id);
  if (i >= 0) { S.files.splice(i, 1); S.byId.delete(id); }
  render();
}

// ---- rendering -------------------------------------------------------------------------------

function render() {
  $("empty").hidden = S.files.length > 0;
  $("list").hidden = S.files.length === 0;
  const list = $("list");
  const existing = new Map([...list.children].map((c) => [c.dataset.id, c]));
  const order = [];
  for (const f of S.files) {
    let card = existing.get(f.id);
    if (!card) card = makeCard(f);
    updateCard(card, f);
    order.push(card);
    existing.delete(f.id);
  }
  for (const c of existing.values()) c.remove();
  order.forEach((c, i) => { if (list.children[i] !== c) list.insertBefore(c, list.children[i] || null); });
  updateRun();
}

function makeCard(f) {
  const c = el("div", "card");
  c.dataset.id = f.id;
  const thumb = el("div", "thumb");
  const img = el("img");
  img.loading = "lazy"; img.alt = ""; img.draggable = false;
  thumb.append(img);
  const x = el("button", "x", "×");
  x.title = "Remove from the list";
  x.onclick = () => removeFile(f.id);
  const ba = el("button", "ba");
  ba.onclick = () => { f.showAfter = !f.showAfter; updateCard(c, f); };
  const meta = el("div", "meta");
  meta.append(el("div", "name"), el("div", "info"), el("div", "res"), el("div", "err"), el("div", "note"));
  c.append(thumb, el("span", "state"), x, ba, meta);
  return c;
}

function updateCard(c, f) {
  c.className = `card ${f.status}`;
  const after = f.out && f.showAfter;
  const src = `/api/thumb/${after ? f.out.id : f.id}?size=360`;
  const img = c.querySelector("img");
  if (f.error && !f.out && f.status === "error" && !f.width) img.removeAttribute("src");
  else if (img.getAttribute("src") !== src) img.src = src;
  c.querySelector(".name").textContent = f.name;
  c.querySelector(".name").title = f.path;
  const dims = f.width ? `${f.width}×${f.height}` : "";
  c.querySelector(".info").textContent = [dims, (f.format || "").toUpperCase(), fmtSize(f.size)].filter(Boolean).join(" · ");
  const ba = c.querySelector(".ba");
  ba.hidden = !f.out;
  ba.textContent = f.showAfter ? "After" : "Before";
  ba.title = "Switch between the original and the result";
  const state = c.querySelector(".state");
  state.hidden = !["queued", "working"].includes(f.status);
  state.textContent = f.status === "working" ? "Working…" : "Waiting";
  const res = c.querySelector(".res");
  res.replaceChildren();
  if (f.out) {
    const o = f.out;
    const pct = f.size ? Math.round((1 - o.size / f.size) * 100) : 0;
    const link = el("a", "", o.name);
    link.title = `Show ${o.path}`;
    link.onclick = () => reveal(o);
    res.append(link, ` · ${o.width}×${o.height} · ${fmtSize(o.size)} `);
    if (pct > 0) res.append(el("span", "gain", `−${pct}%`));
    else if (pct < 0) res.append(el("span", "loss", `+${-pct}%`));
  }
  c.querySelector(".err").textContent = f.error || "";
  c.querySelector(".note").textContent = (f.notes || []).join(" ");
}

async function reveal(o) {
  try {
    if (wb()) await wb().reveal(o.path);
    else await api("/api/reveal", { id: o.id });
  } catch (e) { msg(e.message, "err"); }
}

function runnable() { return S.files.filter((f) => !(f.error && !f.width)); }

function updateRun() {
  const n = runnable().length;
  const busy = !!S.job;
  const o = readOptions();
  const needModel = o.remove_bg && !(S.info?.model?.installed);
  const run = $("run");
  run.disabled = busy || n === 0 || needModel;
  run.textContent = n ? `Process ${plural(n, "image")}` : "Process";
  run.title = needModel ? "Download the background-removal model first" : "";
  $("cancel").hidden = !busy;
  $("addFiles").disabled = $("addFolder").disabled = $("clear").disabled = busy;
}

// ---- background-removal model ----------------------------------------------------------------

function renderModel() {
  const m = S.info?.model;
  const box = $("model");
  box.replaceChildren();
  box.className = "model";
  if (!m) return;
  if (!m.available) { box.append(el("div", "", "Background removal isn't available on this computer.")); return; }
  if (m.installed) {
    box.classList.add("ready");
    box.append(el("div", "", "Runs on this computer: images are never uploaded."));
    return;
  }
  if (m.downloading) {
    const pct = m.total ? Math.floor((m.received / m.total) * 100) : 0;
    const meter = el("div", "meter"); const fill = el("div"); fill.style.width = pct + "%"; meter.append(fill);
    const row = el("div", "row");
    const stop = el("button", "small", "Cancel");
    stop.onclick = () => api("/api/model/cancel", {}).then(refreshInfo);
    row.append(el("span", "", `Downloading the model… ${fmtSize(m.received)} of ${fmtSize(m.total)}`), stop);
    box.append(meter, row);
    return;
  }
  box.append(el("div", "", `Needs a one-time download of the AI model (${fmtSize(m.size)}). It then works offline, and images never leave this computer.`));
  if (m.error) box.append(el("div", "err", m.error));
  const row = el("div", "row");
  const go = el("button", "small primary", "Download model");
  go.onclick = async () => { try { S.info.model = await api("/api/model/download", {}); renderModel(); watchModel(); } catch (e) { msg(e.message, "err"); } };
  row.append(go);
  box.append(row);
}

function watchModel() {
  clearTimeout(S.modelTimer);
  S.modelTimer = setTimeout(async () => {
    await refreshInfo();
    if (S.info.model.downloading) watchModel();
    else if (S.info.model.installed) msg("Background removal is ready.", "ok");
  }, 500);
}

async function refreshInfo() {
  try { S.info = await api("/api/info"); } catch (e) { msg(e.message, "err"); return; }
  renderModel();
  updateRun();
}

// ---- running ---------------------------------------------------------------------------------

async function run() {
  const o = readOptions();
  if (o._dest === "folder" && !o.out_dir) { msg("Choose a folder to save to.", "err"); return; }
  const files = runnable();
  const opts = Object.fromEntries(Object.entries(o).filter(([k]) => !k.startsWith("_")));
  for (const f of files) { f.status = "queued"; f.error = ""; f.notes = []; f.out = null; }
  render();
  try {
    const { id } = await api("/api/jobs", { ids: files.map((f) => f.id), options: opts });
    S.job = { id, started: Date.now() };
    $("progress").hidden = false; $("bar").style.width = "0";
    msg("Working…");
    updateRun();
    poll();
  } catch (e) {
    for (const f of files) f.status = f.width ? "ready" : "error";
    render();
    msg(e.message, "err");
  }
}

async function poll() {
  if (!S.job) return;
  let v;
  try { v = await api(`/api/jobs/${S.job.id}`); }
  catch (e) { msg(e.message, "err"); S.job = null; updateRun(); return; }
  for (const it of v.items) {
    const f = S.byId.get(it.id);
    if (!f) continue;
    f.status = it.status === "skipped" ? "ready" : it.status;
    if (it.out) { f.out = it.out; f.showAfter = true; }
    f.error = it.error || (f.out ? "" : f.error);
    f.notes = it.notes || [];
  }
  render();
  $("bar").style.width = `${v.total ? (v.done / v.total) * 100 : 0}%`;
  $("summary").textContent = `${v.done} of ${v.total}`;
  if (v.state !== "finished") { S.polling = setTimeout(poll, 300); return; }
  S.job = null;
  $("progress").hidden = true;
  const ok = v.items.filter((i) => i.status === "done");
  const bad = v.items.filter((i) => i.status === "error").length;
  const before = ok.reduce((s, i) => s + (S.byId.get(i.id)?.size || 0), 0);
  const after = ok.reduce((s, i) => s + i.out.size, 0);
  const saved = before && after < before ? ` (${fmtSize(before - after)} smaller)` : "";
  $("summary").textContent = "";
  const stopped = v.items.some((i) => i.status === "skipped");
  msg(`${stopped ? "Stopped: " : "Done: "}${plural(ok.length, "image")} saved${saved}${bad ? `, ${bad} failed` : ""}.`, bad ? "err" : "ok");
  updateRun();
}

// ---- wiring ----------------------------------------------------------------------------------

async function init() {
  await refreshInfo();
  if (S.info) {
    const sel = $("format");
    const names = { jpg: "JPG", png: "PNG", webp: "WebP", heic: "HEIC", avif: "AVIF", gif: "GIF", tiff: "TIFF", bmp: "BMP" };
    for (const f of S.info.formats) sel.append(new Option(names[f.id] || f.id.toUpperCase(), f.id));
  }
  try { const saved = JSON.parse(localStorage.getItem(KEY) || "null"); if (saved) writeOptions(saved); } catch {}
  if (!wb()) {
    $("addFolder").title = "Needs Workbench";
    $("outDir").placeholder = "Folder path (results go to Downloads otherwise)";
  }
  sync();

  for (const id of ["removeBg", "trim", "resize", "width", "height", "percent", "enlarge", "format", "quality", "useTarget",
                    "targetKb", "pngColors", "strip", "outDir", "suffix", "bgColor"]) {
    $(id).addEventListener("input", sync);
    $(id).addEventListener("change", sync);
  }
  for (const r of document.querySelectorAll("input[name=dest], input[name=bgFill]")) r.addEventListener("change", sync);
  $("addFiles").onclick = pickFiles;
  $("emptyAdd").onclick = pickFiles;
  $("addFolder").onclick = pickFolder;
  $("clear").onclick = () => { S.files = []; S.byId.clear(); render(); msg(""); };
  $("filePick").onchange = (e) => { upload(e.target.files); e.target.value = ""; };
  $("chooseFolder").onclick = async () => {
    if (!wb()) { $("outDir").focus(); return; }
    const p = await wb().chooseFolder({ title: "Save the results in" });
    if (p) { $("outDir").value = p; sync(); }
  };
  $("run").onclick = run;
  $("cancel").onclick = () => { if (S.job) { api(`/api/jobs/${S.job.id}/cancel`, {}).catch(() => {}); msg("Stopping…"); } };
  for (const b of document.querySelectorAll("[data-preset]")) {
    b.onclick = () => {
      writeOptions(PRESETS[b.dataset.preset]);
      msg(`Settings: ${b.textContent}.`);
    };
  }
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "o") { e.preventDefault(); pickFiles(); }
    if ((e.metaKey || e.ctrlKey) && e.key === "Enter" && !$("run").disabled) { e.preventDefault(); run(); }
  });

  // Drops: Workbench gives real paths; a plain browser gives File objects to upload.
  const hint = $("dropHint");
  if (wb()) {
    wb().onOpenFiles((paths) => addPaths(paths));
    wb().onDrag((s) => { hint.hidden = s !== "enter"; });
  } else {
    let depth = 0;
    document.addEventListener("dragenter", (e) => { if (e.dataTransfer?.types.includes("Files")) { depth++; hint.hidden = false; } });
    document.addEventListener("dragleave", () => { if (--depth <= 0) { depth = 0; hint.hidden = true; } });
    document.addEventListener("dragover", (e) => e.preventDefault());
    document.addEventListener("drop", (e) => { e.preventDefault(); depth = 0; hint.hidden = true; upload(e.dataTransfer.files); });
  }
}

init();
