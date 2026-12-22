// PDF Editor front end: tabs, toolbar/menus, file I/O, Workbench bridge, keyboard, status.
// Each document = backend Doc (versions, ops) + a pdf.js viewer iframe (reading, annotating, forms).
import { api, postBytes, $, h, fmtBytes, basename, isTyping, ask, promptText, debounce, modKey, keyLabel, pathText, FILE_MANAGER, IS_MAC } from "./js/util.js";
import { Viewer } from "./js/viewer.js";
import { Overlay } from "./js/overlay.js";
import { Organizer } from "./js/organize.js";
import { panel } from "./js/panel.js";
import { TOOLS, MENUS } from "./js/tools.js";
import { initAssistant, toggleAssistant, assistantOpen, docChanged, resumeChat, forgetChat, chatLabel } from "./js/assistant.js";

const wb = () => window.workbench || null;
const S = { tabs: [], active: null, health: null, busy: 0, organizing: false, mode: null, dirtySent: null, globalQ: Promise.resolve() };

// ---------------------------------------------------------------------------------------------
// Tabs
class Tab {
  constructor(doc) {
    this.doc = doc;
    this.id = doc.id;
    this.queue = Promise.resolve();
    this.busy = 0;
    this.text = new Map();
    this.viewer = new Viewer($("viewers"), doc, {
      onDirty: () => { renderTab(this); refreshState(); },
      onEditorState: () => { if (this === S.active) updateButtons(); },
      onPage: () => { if (this === S.active) renderStatus(); },
      onPagesInit: () => this.overlay.onPagesInit(),
      onRendered: (_, p) => this.overlay.onRendered(p),
      onGeometry: () => this.overlay.onGeometry(),
      onError: (_, m) => msg(`${this.doc.name}: ${m}`, "err"),
    });
    this.overlay = new Overlay(this.viewer);
    this.el = h("div.tab", { role: "tab", draggable: "true" });
  }
  get dirty() { return !!(this.doc.dirty || this.viewer.uncommitted); }
}
const tabOf = (id) => S.tabs.find((t) => t.id === id);

function renderTab(t) {
  const el = t.el;
  el.className = "tab" + (t === S.active ? " active" : "") + (t.dirty ? " dirty" : "");
  el.title = t.doc.path || `${t.doc.name} (not saved yet)`;
  el.replaceChildren(
    t.busy ? h("div.spin") : h("span.dot"),
    h("span.nm", t.doc.name),
    h("button.close", { title: "Close", onclick: (e) => { e.stopPropagation(); closeTab(t); } }, "×"));
}
// The Start tab: always first, can't be closed or moved; shown when no document tab is active.
const startTab = h("div.tab.start-tab", { role: "tab", title: "Start: open files, recent files and chats" }, h("span.nm", "Start"));
startTab.addEventListener("mousedown", (e) => { if (e.button === 0) activate(null); });
function renderTabs() {
  const strip = $("tabs");
  startTab.classList.toggle("active", !S.active);
  strip.replaceChildren(startTab, ...S.tabs.map((t) => { renderTab(t); return t.el; }));
}
function wireTabEl(t) {
  const el = t.el;
  el.addEventListener("mousedown", (e) => { if (e.button === 0 && !e.target.closest(".close")) activate(t); });
  el.addEventListener("auxclick", (e) => { if (e.button === 1) { e.preventDefault(); closeTab(t); } });
  el.addEventListener("dragstart", (e) => { e.dataTransfer.setData("application/x-pdfe-tab", t.id); e.dataTransfer.effectAllowed = "move"; });
  el.addEventListener("dragover", (e) => { if ([...e.dataTransfer.types].includes("application/x-pdfe-tab")) { e.preventDefault(); el.classList.add("dragover"); } });
  el.addEventListener("dragleave", () => el.classList.remove("dragover"));
  el.addEventListener("drop", (e) => {
    el.classList.remove("dragover");
    const from = tabOf(e.dataTransfer.getData("application/x-pdfe-tab"));
    if (!from || from === t) return;
    e.preventDefault();
    S.tabs.splice(S.tabs.indexOf(from), 1);
    S.tabs.splice(S.tabs.indexOf(t), 0, from);
    renderTabs();
  });
}

function addDoc(doc) {
  let t = tabOf(doc.id);
  if (!t) {
    t = new Tab(doc);
    wireTabEl(t);
    S.tabs.push(t);
    renderTabs();
  } else setDoc(t, doc);
  activate(t);
  return t;
}

function activate(t) {
  if (S.active === t) { renderAll(); return; }
  stopMode();
  if (S.active) S.active.viewer.hide();
  S.active = t;
  if (t) {
    if (S.organizing) organizer.show(t);
    else { t.viewer.show(); t.viewer.load(t.doc); }
  } else if (S.organizing) setOrganize(false);
  renderAll();
  docChanged();
}

function cycleTabs(dir) {
  const all = [null, ...S.tabs];               // the Start tab is part of the cycle
  const i = all.indexOf(S.active);
  activate(all[(i + dir + all.length) % all.length]);
}

async function closeTab(t) {
  if (!t) return false;
  flush(t);
  await t.queue;
  if (t.dirty) {
    const choice = await ask(`Save changes to “${t.doc.name}”?`, "Your changes will be lost if you don't save them.",
      [{ label: "Don't Save", value: "discard", left: true }, { label: "Cancel", value: null }, { label: "Save", value: "save", primary: true }]);
    if (!choice) return false;
    if (choice === "save" && !(await save(t))) return false;
  }
  if (S.active === t) stopMode();
  api(`/api/docs/${t.id}/close`, {}).catch(() => {});
  const i = S.tabs.indexOf(t);
  S.tabs.splice(i, 1);
  t.viewer.destroy();
  if (S.active === t) { S.active = null; activate(S.tabs[Math.min(i, S.tabs.length - 1)] || null); }
  renderTabs();
  refreshState();
  if (!S.tabs.length) showEmpty();
  return true;
}

// ---------------------------------------------------------------------------------------------
// Work queue: operations on one document run one at a time; the UI stays responsive.
function run(t, label, fn) {
  const q = t ? t.queue : S.globalQ;
  const p = q.then(async () => {
    S.busy++; if (t) { t.busy++; renderTab(t); }
    spinner();
    if (label) msg(label);
    try { return await fn(); }
    catch (e) { msg(e.message || String(e), "err"); throw e; }
    finally { S.busy--; if (t) { t.busy--; renderTab(t); } spinner(); }
  });
  const settled = p.catch(() => {});
  if (t) t.queue = settled; else S.globalQ = settled;
  return p;
}

/** Commit an open inline text edit first (it queues its own op ahead of what the caller queues). */
function flush(t) { if (t && S.active === t) S.mode?.flush?.(); }

/** pdf.js changes → new backend version. Must be called inside run(t). */
async function commitNow(t, reload = true) {
  if (!t.viewer.uncommitted) return false;
  const doc = await t.viewer.commit(t.id);
  if (doc) {
    t.doc = doc;
    if (reload) syncViewer(t);
    refreshState();
  }
  return true;
}

function syncViewer(t) {
  if (t === S.active && !S.organizing) t.viewer.load(t.doc);
}

/** A new Doc version arrived for tab t. */
function setDoc(t, doc) {
  const changed = doc.version !== t.doc.version || doc.file_url !== t.doc.file_url;
  t.doc = doc;
  if (changed) {
    t.text.clear();
    syncViewer(t);
    if (S.organizing && t === S.active) organizer.refresh();
  }
  renderTab(t);
  refreshState();
}

async function op(t, name, args, label, { quiet = false } = {}) {
  if (!t) throw new Error("No document open");
  flush(t);
  return run(t, label || "Working…", async () => {
    await commitNow(t, false);
    try {
      const r = await api(`/api/docs/${t.id}/op`, { op: name, args });
      setDoc(t, r.doc);
      if (!quiet) msg(r.doc.last_op || "Done", "ok");
      return r.result || {};
    } finally { syncViewer(t); }
  });
}

/** Run a request that needs committed state (extract/split/export…) on the active doc. */
function call(label, fn) {
  const t = S.active;
  flush(t);
  return run(t, label, async () => {
    if (t) await commitNow(t, true);
    return fn(t?.id);
  });
}

async function newDoc(label, fn, { global = false } = {}) {
  const t = global ? null : S.active;
  flush(t);
  const doc = await run(t, label, async () => {
    if (t) await commitNow(t, true);
    return fn(t?.id);
  });
  addDoc(doc);
  msg(`Opened ${doc.name} (not saved yet)`, "ok");
  return doc;
}

async function commitDocs(ids) {
  await Promise.all(ids.map((id) => { const t = tabOf(id); return t ? (flush(t), run(t, null, () => commitNow(t, true))) : null; }));
}

// ---------------------------------------------------------------------------------------------
// Open / save / print / undo
// Pickers: Workbench's native ones (window.workbench), else the server's (macOS only),
// else — a plain browser on Windows/Linux — uploads for opening and typed paths for the rest.
const platform = () => S.health?.platform || {};
const noPicker = (e) => e?.code === "picker_unavailable";
const join = (dir, name) => (dir ? dir.replace(/[\\/]+$/, "") + (platform().sep || "/") + name : name);

async function typedPath(title, value) {
  const p = await promptText(title, "Type the full path (no file picker in this browser; Workbench has one).", { value, okLabel: "OK" });
  return p && p.trim() ? p.trim() : null;
}
async function pickOpen({ types = ["pdf"], multiple = true, title } = {}) {
  try {
    if (wb()) return (await wb().openFiles({ types, multiple, title })) || [];
    return (await api("/api/pick", { kind: "open", types, multiple, prompt: title })).paths || [];
  } catch (e) {
    if (noPicker(e)) { const p = await typedPath(title || "Choose a file", join(platform().downloads, "")); return p ? [p] : []; }
    msg(e.message, "err"); return [];
  }
}
async function pickSave(suggestedName, types = ["pdf"]) {
  if (wb()) return wb().saveFile({ suggestedName, types });
  try { return (await api("/api/pick", { kind: "save", types, suggested_name: suggestedName })).paths?.[0] || null; }
  catch (e) { if (noPicker(e)) return typedPath("Save as", join(platform().downloads, suggestedName)); throw e; }
}
async function pickFolder(title) {
  if (wb()) return wb().chooseFolder({ title });
  try { return (await api("/api/pick", { kind: "folder", prompt: title })).paths?.[0] || null; }
  catch (e) { if (noPicker(e)) return typedPath(title || "Choose a folder", platform().downloads || ""); throw e; }
}

function chooseUploads() {
  const inp = document.createElement("input");
  inp.type = "file"; inp.multiple = true; inp.accept = ".pdf,application/pdf";
  inp.onchange = () => { if (inp.files.length) uploadFiles([...inp.files]); };
  inp.click();
}
async function openDialog() {
  if (!wb() && S.health && !platform().native_picker) return chooseUploads();
  const paths = await pickOpen({ types: ["pdf"], multiple: true, title: "Open PDF" });
  await openPaths(paths);
}

/** Resolves to the tab of the last one opened. */
async function openPaths(paths) {
  dropOn(false);
  let tab = null;
  for (const p of paths || []) {
    if (!/\.pdf$/i.test(p)) { msg(`Skipped ${basename(p)}: not a PDF`, "err"); continue; }
    tab = await openPath(p) || tab;
  }
  return tab;
}

async function openPath(path, password) {
  try {
    const doc = await run(null, `Opening ${basename(path)}…`, () => api("/api/docs/open", password != null ? { path, password } : { path }));
    const tab = addDoc(doc);
    msg("");
    return tab;
  } catch (e) {
    if (e.code !== "password_required") return null;
    const pw = await promptText(`“${basename(path)}” is password-protected`, "Enter the password to open it.",
      { password: true, okLabel: "Open", error: password != null ? "Wrong password. Try again." : "" });
    if (pw !== null) return openPath(path, pw);
    msg("");
    return null;
  }
}

async function uploadFiles(files) {
  for (const f of files) {
    if (!/\.pdf$/i.test(f.name) && f.type !== "application/pdf") { msg(`Skipped ${f.name}: not a PDF`, "err"); continue; }
    let password = null;
    for (;;) {
      try {
        const headers = { "X-Filename": encodeURIComponent(f.name), ...(password != null ? { "X-Password": password } : {}) };
        const doc = await run(null, `Opening ${f.name}…`, () => postBytes("/api/docs/upload", f, headers));
        addDoc(doc);
        msg("");
      } catch (e) {
        if (e.code === "password_required") {
          const pw = await promptText(`“${f.name}” is password-protected`, "Enter the password to open it.",
            { password: true, okLabel: "Open", error: password != null ? "Wrong password. Try again." : "" });
          if (pw !== null) { password = pw; continue; }
          msg("");
        }
      }
      break;
    }
  }
}

async function save(t = S.active, as = false) {
  if (!t) return false;
  flush(t);
  try {
    return await run(t, "Saving…", async () => {
      await commitNow(t, true);
      let path = null;
      const pick = async () => {
        let p = await pickSave(t.doc.name, ["pdf"]);
        if (p && !/\.pdf$/i.test(p)) p += ".pdf";
        return p;
      };
      if (as || !t.doc.path) { path = await pick(); if (!path) { msg(""); return false; } }
      let doc, overwrite = false;
      while (!doc) {
        try { doc = await api(`/api/docs/${t.id}/save`, { path, overwrite }); }
        catch (e) {
          if (e.code === "changed_on_disk") {
            const choice = await ask(`“${t.doc.name}” changed on disk`, e.message,
              [{ label: "Cancel", value: null }, { label: "Save As…", value: "as" }, { label: "Overwrite", value: "overwrite", danger: true }]);
            if (choice === "overwrite") { overwrite = true; continue; }
            path = choice && await pick();
          } else if (e.code === "needs_path" && !path) path = await pick();
          else throw e;
          if (!path) { msg(""); return false; }
        }
      }
      setDoc(t, doc);
      msg(`Saved ${doc.name}`, "ok", doc.path);
      return true;
    });
  } catch { return false; }
}

async function print() {
  const t = S.active;
  if (!t) return;
  if (!wb()) { msg("Printing works in Workbench (it uses the system print dialog)."); return; }
  flush(t);
  await run(t, "Preparing to print…", async () => {
    await commitNow(t, true);
    await wb().printPDF(t.doc.current_file);
    msg("");
  }).catch(() => {});
}

async function undo() {
  const t = S.active;
  if (!t) return;
  flush(t);
  if (!S.organizing && t.viewer.canUndoLocal) { t.viewer.ui.undo(); return; }
  await run(t, "Undoing…", async () => {
    await commitNow(t, false);
    if (!t.doc.can_undo) { msg("Nothing to undo"); return; }
    const what = t.doc.last_op;
    try { setDoc(t, await api(`/api/docs/${t.id}/undo`, {})); }
    catch (e) { if (e.code === "nothing_to_undo") { msg("Nothing to undo"); return; } throw e; }
    msg(what ? `Undid: ${what}` : "Undone", "ok");
  }).catch(() => {}).finally(() => syncViewer(t));
}

async function redo() {
  const t = S.active;
  if (!t) return;
  flush(t);
  if (!S.organizing && t.viewer.canRedoLocal) { t.viewer.ui.redo(); return; }
  if (t.viewer.uncommitted || !t.doc.can_redo) { msg("Nothing to redo"); return; }
  await run(t, "Redoing…", async () => {
    let doc;
    try { doc = await api(`/api/docs/${t.id}/redo`, {}); }
    catch (e) { if (e.code === "nothing_to_redo") { msg("Nothing to redo"); return; } throw e; }
    setDoc(t, doc);
    msg(doc.last_op ? `Redid: ${doc.last_op}` : "Redone", "ok");
  }).catch(() => {});
}

// ---------------------------------------------------------------------------------------------
// Overlay modes (edit text, redact, crop, place) — one at a time, on the active tab.
function startMode(mode, { label, hint, onExit } = {}) {
  const t = S.active;
  if (!t || S.organizing) return;
  stopMode();
  S.mode = mode;
  S.modeExit = onExit;
  t.overlay.start(mode);
  const bar = $("modebar");
  bar.replaceChildren(h("b", label || mode.name), h("span", hint || ""), h("span.note", "Esc to exit"), h("button.small", { onclick: () => stopMode() }, "Done"));
  bar.hidden = false;
}
function stopMode(name) {
  if (!S.mode || (name && S.mode.name !== name)) return;
  const exit = S.modeExit;
  S.mode = null;
  S.modeExit = null;
  for (const t of S.tabs) t.overlay.stop();
  $("modebar").hidden = true;
  exit?.();
}

async function getText(t, page) {
  const key = `${t.doc.version}:${page}`;
  if (!t.text.has(key)) t.text.set(key, api(`/api/docs/${t.id}/text/${page}`).catch((e) => { t.text.delete(key); throw e; }));
  return t.text.get(key);
}

// ---------------------------------------------------------------------------------------------
// Organize view
const organizer = new Organizer($("organize"), {
  op: async (name, args, label, newSel) => {
    try {
      const r = await op(S.active, name, args, label);
      if (newSel) organizer.refresh(newSel);
      return r;
    } catch { return null; }
  },
  action: (name) => runTool(name),
  openPage: (n) => { setOrganize(false); S.active?.viewer.ready.then(() => S.active?.viewer.goToPage(n)); },
  exit: () => setOrganize(false),
  msg: (...a) => msg(...a),
});

async function setOrganize(on) {
  const t = S.active;
  if (on === S.organizing) return;
  if (on) {
    if (!t) return;
    stopMode();
    flush(t);
    await run(t, null, () => commitNow(t, false)).catch(() => {});
    S.organizing = true;
    $("main").classList.add("organizing");
    organizer.show(t);
  } else {
    S.organizing = false;
    $("main").classList.remove("organizing");
    organizer.hide();
    if (t) { t.viewer.show(); t.viewer.load(t.doc); t.viewer.focus(); }
  }
  $("organizeBtn").classList.toggle("on", S.organizing);
  renderStatus();
}

// ---------------------------------------------------------------------------------------------
// Tools & menus
const ctx = {
  tab: () => S.active,
  doc: () => S.active?.doc || null,
  docs: () => S.tabs.map((t) => t.doc),
  current: () => S.active?.viewer.currentPage || 1,
  selection: () => (S.organizing && organizer.visible ? organizer.selection() : null),
  organizing: () => S.organizing,
  modeName: () => S.mode?.name || null,
  op: (name, args, label, o) => op(S.active, name, args, label, o),
  opOn: (t, name, args, label, o) => op(t, name, args, label, o),
  call, newDoc, commitDocs, getText,
  pickOpen, pickSave, pickFolder,
  msg: (...a) => msg(...a),
  startMode, stopMode,
  overlay: () => S.active?.overlay,
  goToPage: (n) => S.active?.viewer.goToPage(n),
  health: () => S.health,
};

function runTool(name, arg) {
  if (name === "organize") return setOrganize(!S.organizing);
  const fn = TOOLS[name];
  if (!fn) return;
  try { const r = fn(ctx, arg); if (r?.catch) r.catch((e) => msg(e.message, "err")); }
  catch (e) { msg(e.message, "err"); }
}

let openMenu = null;
function closeMenu() { openMenu?.el.remove(); openMenu?.btn.classList.remove("on"); openMenu = null; }
function showMenu(btn) {
  const key = btn.dataset.menu;
  if (openMenu?.key === key) { closeMenu(); return; }
  closeMenu();
  const el = h("div.menu", { role: "menu" });
  for (const it of MENUS[key]) {
    if (it === "-") { el.append(h("div.sep")); continue; }
    const [label, tool, o = {}] = it;
    const needsDoc = o.needsDoc !== false;
    const enabled = (!needsDoc || !!S.active) && (!o.enabled || o.enabled(ctx));
    const row = h("div.item", { class: "item" + (enabled ? "" : " disabled") + (o.check?.(ctx) ? " checked" : "") }, h("span", label));
    if (enabled) row.addEventListener("click", () => { closeMenu(); runTool(tool, o.arg); });
    el.append(row);
  }
  const r = btn.getBoundingClientRect();
  Object.assign(el.style, { left: r.left + "px", top: r.bottom + 2 + "px" });
  $("menuHost").append(el);
  btn.classList.add("on");
  openMenu = { key, el, btn };
}

// ---------------------------------------------------------------------------------------------
// Rendering: toolbar state, status bar, empty state, messages
function msg(text, kind = "", path = null) {
  const m = $("msg");
  m.className = kind;
  m.replaceChildren(text || "");
  m.title = path || text || "";
  if (path) {
    if (wb()) m.append(h("a", { onclick: () => wb().reveal(path) }, `Show in ${FILE_MANAGER}`));
    else m.append(h("span.note", ` — ${path}`));
  }
  if (text && kind === "err") m.append(h("span.x", { title: "Dismiss", onclick: () => msg("") }, "×"));
}
function spinner() { $("spinner").hidden = S.busy <= 0; }

function updateButtons() {
  const t = S.active, has = !!t;
  const q = (c) => document.querySelector(`#toolbar [data-cmd="${c}"]`);
  for (const c of ["save", "saveAs", "print", "organize"]) q(c).disabled = !has;
  for (const b of document.querySelectorAll(".menu-btn")) b.disabled = false;
  q("undo").disabled = !has || !(t.doc.can_undo || t.viewer.canUndoLocal || t.viewer.uncommitted);
  q("redo").disabled = !has || !(t.doc.can_redo || t.viewer.canRedoLocal);
  q("print").title = wb() ? keyLabel("Print (⌘P)") : "Printing works in Workbench";
}

function renderStatus() {
  const t = S.active;
  const set = (id, text, cls = "") => { const e = $(id); e.textContent = text || ""; e.className = cls; };
  if (!t) { for (const id of ["stPages", "stSize", "stFile", "stVer", "stSaved", "stPath"]) set(id, ""); return; }
  const d = t.doc, n = Math.min(t.viewer.currentPage, d.page_count), pg = d.pages[n - 1];
  set("stPages", `Page ${n} of ${d.page_count}`);
  set("stSize", pg ? `${(pg.w / 72).toFixed(2)} × ${(pg.h / 72).toFixed(2)} in · ${Math.round((pg.w / 72) * 25.4)} × ${Math.round((pg.h / 72) * 25.4)} mm` : "");
  set("stFile", fmtBytes(d.size_bytes));
  set("stVer", `v${d.version}${d.last_op ? ` · ${d.last_op}` : ""}`);
  const pending = t.viewer.uncommitted;
  set("stSaved", t.dirty ? (pending ? "Unsaved changes (annotations/forms)" : "Unsaved changes") : "Saved", t.dirty ? "unsaved" : "");
  set("stPath", "", "grow");
  $("stPath").append(pathText((d.security?.on_save ? "[password on save] " : "") + (d.path || "Not saved yet — use Save As")));
  $("stPath").title = d.path || "";
}

const ago = (t) => {
  const s = Math.max(0, Date.now() / 1000 - (t || 0));
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(t * 1000).toLocaleDateString();
};
const loadRecent = debounce(async () => {
  try {
    const r = await api("/api/recent");
    $("recent").replaceChildren(...(r.files?.length ? r.files.map((f) => h("div.r", { title: f.path, onclick: () => openPaths([f.path]) },
      h("span", f.name), h("span.p", pathText(f.path)))) : [h("div.none", "Files you open appear here.")]));
  } catch {}
  try {
    const { chats } = await api("/api/chats");
    $("chats").replaceChildren(...(chats?.length ? chats.slice(0, 30).map((c) => h("div.r", { title: c.doc_path || c.doc_name || "", onclick: () => resumeChat(c) },
      h("span", c.title || "Chat"), h("span.p.ltr", `${chatLabel(c)} · ${ago(c.updated)}`),
      h("button.close", { title: "Delete chat", onclick: async (e) => {
        e.stopPropagation();
        if (await ask("Delete this chat?", c.title || "", [{ label: "Cancel", value: null }, { label: "Delete", value: true, danger: true }])) {
          forgetChat(c.id);
          await api(`/api/chats/${c.id}/delete`, {}).catch(() => {});
          loadRecent();
        }
      } }, "×"))) : [h("div.none", "Your AI Assistant chats appear here.")]));
  } catch {}
}, 50);
function showEmpty() { $("empty").hidden = !!S.active; if (!S.active) loadRecent(); }

function refreshState() {
  const any = S.tabs.some((t) => t.dirty);
  if (wb() && any !== S.dirtySent) { S.dirtySent = any; try { wb().setDirty(any); } catch {} }
  renderStatus();
  updateButtons();
}
function renderAll() {
  renderTabs();
  showEmpty();
  refreshState();
  $("organizeBtn").classList.toggle("on", S.organizing);
}

// ---------------------------------------------------------------------------------------------
// Keyboard. Shared by the parent page and (forwarded) the viewer iframes.
function handleKey(e, fromViewer) {
  if (document.querySelector("dialog[open]")) return false;   // modal dialogs handle their own keys
  const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  const typing = isTyping(e.target);
  if (k === "Escape") {
    if (openMenu) { closeMenu(); return true; }
    if (typing && fromViewer) return false;         // let an inline editor / form field handle Esc
    if (S.mode) { stopMode(); return true; }
    if (!fromViewer && panel.isOpen) { panel.close(); return true; }
    if (!fromViewer && S.organizing) { setOrganize(false); return true; }
    return false;
  }
  if (e.ctrlKey && !e.metaKey && k === "Tab") { cycleTabs(e.shiftKey ? -1 : 1); return true; }
  if (!modKey(e) || e.altKey) return false;      // ⌘ on macOS, Ctrl on Windows
  switch (k) {
    case "o": if (e.shiftKey) return false; openDialog(); return true;
    case "j": if (e.shiftKey) return false; toggleAssistant(); return true;
    case "s": if (!S.active) return true; save(S.active, e.shiftKey); return true;
    case "p": if (e.shiftKey) return false; print(); return true;
    case "z": if (typing) return false; e.shiftKey ? redo() : undo(); return true;
    case "y": if (IS_MAC || typing || e.shiftKey) return false; redo(); return true;   // Ctrl+Y (Windows)
    case "w": return false;   // ⌘W reaches us through workbench.onCloseRequest (never handled here: no double close)
  }
  if (fromViewer || typing) return false;
  // Parent has focus: forward viewer shortcuts to the active pdf.js viewer.
  const a = S.active && !S.organizing ? S.active.viewer.app : null;
  if (!a) return false;
  switch (k) {
    case "f": a.findBar?.open(); return true;
    case "g": a.eventBus.dispatch("find", { ...(a.findController.state || {}), source: window, type: "again", findPrevious: e.shiftKey }); return true;
    case "=": case "+": a.zoomIn(); return true;
    case "-": a.zoomOut(); return true;
    case "0": a.zoomReset(); return true;
  }
  return false;
}
window.addEventListener("keydown", (e) => { if (handleKey(e, false)) { e.preventDefault(); e.stopPropagation(); } }, true);

async function closeRequest() {
  if (!S.active) return false;
  await closeTab(S.active);
  return true;
}

// Host object the iframes talk to (see pdfe-embed.js).
let dragTimer = null, wbDrag = false;       // wbDrag: Workbench is following a file drag over this page
/** `grab`: the drop area takes the drag itself instead of letting it through to what is under it. */
function dropOn(on, grab = false) {
  const c = $("drop").classList;
  c.toggle("on", on);
  c.toggle("grab", on && (grab || c.contains("grab")));
}
function dragPing(grab) { dropOn(true, grab); clearTimeout(dragTimer); dragTimer = setTimeout(() => dropOn(false), 250); }
window.__pdfeHost = {
  viewerKey: (win, e) => { try { return handleKey(e, true); } catch { return false; } },
  viewerDrag: (win, type, e) => {
    if (wb()) {        // Workbench delivers file drops (onOpenFiles); on Windows only those over this page, not the iframe
      if (!IS_MAC && !wbDrag && (type === "dragenter" || type === "dragover")) dragPing(true);
      return;
    }
    if (type === "drop") { clearTimeout(dragTimer); dropOn(false); uploadFiles([...e.dataTransfer.files]); }
    else if (type !== "dragleave") dragPing();
  },
};

// pdf.js announces each viewer here (on the parent document) before it reads its options.
document.addEventListener("webviewerloaded", (e) => {
  const win = e.detail?.source;
  const t = S.tabs.find((x) => x.viewer.iframe.contentWindow === win);
  if (t) t.viewer.configure(win);
});

// Browser drag & drop (outside Workbench).
const isFileDrag = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
window.addEventListener("dragover", (e) => { if (!isFileDrag(e)) return; e.preventDefault(); if (!wb()) dragPing(); });
window.addEventListener("drop", (e) => {
  if (!isFileDrag(e)) return;
  e.preventDefault();
  if (wb()) return;
  clearTimeout(dragTimer); dropOn(false);
  uploadFiles([...e.dataTransfer.files]);
});

window.addEventListener("beforeunload", (e) => {
  if (!wb() && S.tabs.some((t) => t.dirty)) { e.preventDefault(); e.returnValue = ""; }
});

// ---------------------------------------------------------------------------------------------
// Wiring
const CMDS = { assistant: () => toggleAssistant(), open: openDialog, save: () => save(), saveAs: () => save(S.active, true), print, undo, redo, organize: () => setOrganize(!S.organizing) };
document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-cmd]");
  if (b && !b.disabled) { CMDS[b.dataset.cmd]?.(); return; }
  const m = e.target.closest(".menu-btn");
  if (m) { showMenu(m); return; }
  if (openMenu && !openMenu.el.contains(e.target)) closeMenu();
});
document.addEventListener("mouseover", (e) => {
  const m = e.target.closest?.(".menu-btn");
  if (m && openMenu && openMenu.key !== m.dataset.menu) showMenu(m);
});
window.addEventListener("blur", () => setTimeout(() => { if (document.activeElement?.tagName === "IFRAME") closeMenu(); }, 0));

async function init() {
  if (wb()) {
    const w = wb();
    w.onOpenFiles((paths) => openPaths(paths));
    w.onDrag((s) => { clearTimeout(dragTimer); wbDrag = s === "enter"; dropOn(wbDrag); });
    w.onCloseRequest(() => closeRequest());
  }
  initAssistant({ activeTab: () => S.active, openPaths, onChatsChanged: () => { if (!S.active) loadRecent(); } });
  $("startNewChat").onclick = () => { activate(null); toggleAssistant(true); };
  for (const el of document.querySelectorAll("[title]")) el.title = keyLabel(el.title);
  renderAll();
  if (assistantOpen()) toggleAssistant(true);
  api("/api/health").then((hl) => { S.health = hl; }).catch(() => {});
  // Re-attach to docs the backend still has open (e.g. after a reload of this page).
  try {
    const { docs } = await api("/api/docs");
    for (const d of docs || []) addDoc(d);
  } catch {}
  const open = new URLSearchParams(location.search).getAll("open");
  for (const p of open) await openPath(p);
}
init();

// For tests and debugging in a browser console.
window.__pdfe = { S, ctx, op, save, undo, redo, openPaths, setOrganize, closeTab, organizer };
