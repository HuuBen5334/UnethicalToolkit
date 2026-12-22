// PDF Editor front end: tabs, toolbar/menus, file I/O, Workbench bridge, keyboard, status.
// Each document = backend Doc (versions, ops) + a pdf.js viewer iframe (reading, annotating, forms).
import { api, postBytes, $, h, fmtBytes, basename, isTyping, ask, promptText, debounce, modKey, keyLabel, pathText, setVars, FILE_MANAGER, IS_MAC } from "./js/util.js";
import { Viewer } from "./js/viewer.js";
import { Overlay } from "./js/overlay.js";
import { Organizer } from "./js/organize.js";
import { panel } from "./js/panel.js";
import { TOOLS, MENUS } from "./js/tools.js";
import { initAssistant, toggleAssistant, assistantOpen, assistantCovers, docChanged, resumeChat, forgetChat, chatLabel } from "./js/assistant.js";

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
    this.nm = tabName();
    this.mark = h("span.mark");
    this.close = h("button.quiet.close", { tabindex: "-1", title: "Close", "aria-label": `Close ${doc.name}` }, "×");       // keyboard: Delete on the tab
    this.el = h("div.tab", { role: "presentation", draggable: "true" }, this.mark, this.nm, this.close);
  }
  get dirty() { return !!(this.doc.dirty || this.viewer.uncommitted); }
}
const tabOf = (id) => S.tabs.find((t) => t.id === id);

const tabName = (...text) => h("div.nm.cut", { role: "tab", tabindex: "-1", "aria-controls": "main" }, ...text);
function selectTab(el, nm, on) {
  el.classList.toggle("active", on);
  nm.setAttribute("aria-selected", on);
  nm.tabIndex = on ? 0 : -1;
}
function renderTab(t) {
  selectTab(t.el, t.nm, t === S.active);
  t.el.title = t.doc.path || `${t.doc.name} (not saved yet)`;
  t.mark.className = "mark" + (t.busy ? " spin" : t.dirty ? " dot" : "");
  t.mark.hidden = !t.busy && !t.dirty;
  t.nm.textContent = t.doc.name;
  t.nm.setAttribute("aria-label", t.doc.name + (t.dirty ? ", unsaved changes" : ""));
  t.close.setAttribute("aria-label", `Close ${t.doc.name}`);
}
// The Start tab: always first, can't be closed or moved; shown when no document tab is active.
const startName = tabName("Start");
const startTab = h("div.tab.start-tab", { role: "presentation", title: "Open files, recent files and chats" }, startName);
startTab.addEventListener("mousedown", (e) => { if (e.button === 0) activate(null); });
const nameOf = (t) => (t ? t.nm : startName);
function renderTabs() {
  const strip = $("tabs"), els = [startTab, ...S.tabs.map((t) => t.el)];
  selectTab(startTab, startName, !S.active);
  S.tabs.forEach(renderTab);
  if (els.length !== strip.children.length || els.some((el, i) => el !== strip.children[i])) strip.replaceChildren(...els);
}
function wireTabEl(t) {
  const el = t.el;
  t.close.addEventListener("click", () => closeTab(t));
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
    moveTab(from, S.tabs.indexOf(t) - (S.tabs.indexOf(from) < S.tabs.indexOf(t) ? 1 : 0));
  });
}
function moveTab(t, to) {
  if (to < 0 || to >= S.tabs.length) return;
  S.tabs.splice(S.tabs.indexOf(t), 1);
  S.tabs.splice(to, 0, t);
  renderTabs();
}
/** Arrows go from tab to tab, with Ctrl/⌘+Shift they move this one; Delete closes it. */
$("tabs").addEventListener("keydown", (e) => {
  const all = [null, ...S.tabs], i = all.findIndex((t) => nameOf(t) === e.target);
  if (i < 0) return;
  const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key], t = all[i];
  if (step && modKey(e) && e.shiftKey) { if (t) { moveTab(t, i - 1 + step); t.nm.focus(); } }
  else if (step || e.key === "Home" || e.key === "End") {
    const next = step ? all[(i + step + all.length) % all.length] : e.key === "Home" ? null : all.at(-1);
    activate(next);
    nameOf(next).focus();
  } else if (e.key === "Delete" && t) closeTab(t);
  else return;
  e.preventDefault();
});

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
  nameOf(t).scrollIntoView({ block: "nearest", inline: "nearest" });
  docChanged();
}

function cycleTabs(dir) {
  const all = [null, ...S.tabs];               // the Start tab is part of the cycle
  const i = all.indexOf(S.active);
  activate(all[(i + dir + all.length) % all.length]);
}

/** Asked again while it is closing (key repeat, a double click): the same close, not a second one. */
async function closeTab(t) {
  if (!S.tabs.includes(t)) return false;
  t.closing ||= closeNow(t).finally(() => { t.closing = null; });
  return t.closing;
}
async function closeNow(t) {
  const held = t.el.contains(document.activeElement);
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
  if (held) nameOf(S.active).focus();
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
    try {
      const r = await fn();
      if (label && $("msg").textContent === label) msg("");
      return r;
    } catch (e) { msg(e.message || String(e), "err"); throw e; }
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
  if (assistantCovers()) toggleAssistant(false);
  stopMode();
  S.mode = mode;
  S.modeExit = onExit;
  t.overlay.start(mode);
  const bar = $("modebar");
  bar.replaceChildren(...[h("h2", label || mode.name), h("span.note", hint || ""),
    mode.place && mode.draw ? h("button.quiet.small", { title: "Without a mouse: arrows move the box, Shift+arrows size it, Enter goes on, Delete removes it", onclick: () => mode.place(t.overlay) }, "Place a box") : null,
    h("button.small", { title: "Exit (Esc)", onclick: () => stopMode() }, "Done")].filter(Boolean));
  bar.hidden = false;
}
function stopMode(name) {
  if (!S.mode || (name && S.mode.name !== name)) return;
  const exit = S.modeExit, held = $("modebar").contains(document.activeElement);
  S.mode = null;
  S.modeExit = null;
  for (const t of S.tabs) t.overlay.stop();
  $("modebar").hidden = true;
  exit?.();
  if (held) focusPage();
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
    if (assistantCovers()) toggleAssistant(false);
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
  $("organizeBtn").setAttribute("aria-pressed", S.organizing);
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

const cmdButton = (c) => document.querySelector(`#toolbar [data-cmd="${c}"]`);
const enable = (b, on) => b.setAttribute("aria-disabled", !on);        // not `disabled`: that drops the keyboard focus
const isOn = (b) => b.getAttribute("aria-disabled") !== "true";

let openMenu = null;        // {key, el, btn}
function closeMenu(refocus = false) {
  if (!openMenu) return;
  const { el, btn } = openMenu;
  openMenu = null;
  el.remove();
  btn.setAttribute("aria-expanded", "false");
  if (refocus) btn.focus();
}
function menuRow([label, what, o = {}]) {
  const on = o.menu || (o.cmd ? isOn(cmdButton(what)) : (o.needsDoc === false || !!S.active) && (!o.enabled || o.enabled(ctx)));
  return h("button", { type: "button", tabindex: "-1", role: o.check ? "menuitemcheckbox" : "menuitem", "aria-checked": o.check ? String(!!o.check(ctx)) : null,
    "aria-disabled": on ? null : "true", "aria-haspopup": o.menu ? "menu" : null, onclick: (e) => {
      e.stopPropagation();
      if (!on) return;
      if (o.menu) { showMenu(openMenu.btn, what, "first"); return; }
      closeMenu(true);
      if (o.cmd) CMDS[what](); else runTool(what, o.arg);
    } }, h("span", label), o.menu ? h("span.kb", { "aria-hidden": "true" }, "›") : o.kb ? h("span.kb", keyLabel(o.kb)) : null);
}
/** `focus`: "first" or "last" item, else the menu itself. */
function showMenu(btn, key = btn.dataset.menu, focus = null) {
  if (openMenu?.btn === btn && openMenu.key === key) { closeMenu(true); return; }
  closeMenu();
  const el = h("div.menu", { role: "menu", tabindex: "-1", "aria-label": key[0].toUpperCase() + key.slice(1) },
    MENUS[key].map((it) => (it === "-" ? h("div.sep", { role: "separator" }) : menuRow(it))));
  const r = btn.getBoundingClientRect();
  setVars(el, { "--js-top": r.bottom + "px", "--js-left": "0px" });
  $("menuHost").append(el);
  setVars(el, { "--js-left": Math.max(0, Math.min(r.left, innerWidth - el.offsetWidth - 4)) + "px" });
  btn.setAttribute("aria-expanded", "true");
  openMenu = { key, el, btn };
  const rows = el.querySelectorAll("button");
  ({ first: rows[0], last: rows[rows.length - 1] }[focus] || el).focus();
}
const menuButtons = () => [...document.querySelectorAll("#toolbar [data-menu]")].filter((b) => b.offsetParent);
$("menuHost").addEventListener("keydown", (e) => {
  if (!openMenu || modKey(e) || e.altKey) return;
  const { el, btn, key } = openMenu, rows = [...el.querySelectorAll("button")], i = rows.indexOf(document.activeElement);
  const go = (n) => rows[(n + rows.length) % rows.length].focus();
  const nested = key !== btn.dataset.menu, buttons = menuButtons(), beside = (d) => buttons[(buttons.indexOf(btn) + d + buttons.length) % buttons.length];
  if (e.key === "ArrowDown") go(i + 1);
  else if (e.key === "ArrowUp") go(i < 0 ? -1 : i - 1);
  else if (e.key === "Home") go(0);
  else if (e.key === "End") go(-1);
  else if (e.key === "ArrowRight" && rows[i]?.getAttribute("aria-haspopup")) rows[i].click();
  else if (e.key === "ArrowLeft" && nested) showMenu(btn, btn.dataset.menu, "first");
  else if (e.key === "ArrowRight" || e.key === "ArrowLeft") { if (buttons.length > 1) showMenu(beside(e.key === "ArrowRight" ? 1 : -1), undefined, "first"); }
  else if (e.key === "Tab") closeMenu(true);
  else if (e.key.length === 1 && e.key !== " ") {
    const from = [...rows.slice(i + 1), ...rows.slice(0, i + 1)];
    from.find((r) => r.textContent.toLowerCase().startsWith(e.key.toLowerCase()))?.focus();
  } else return;
  if (e.key !== "Tab") e.preventDefault();
});
$("toolbar").addEventListener("keydown", (e) => {
  const m = e.target.closest("[data-menu]");
  if (!m || (e.key !== "ArrowDown" && e.key !== "ArrowUp")) return;
  e.preventDefault();
  showMenu(m, undefined, e.key === "ArrowDown" ? "first" : "last");
});

// ---------------------------------------------------------------------------------------------
// Rendering: toolbar state, status bar, empty state, messages
function msg(text, kind = "", path = null) {
  const m = $("msg");
  m.className = kind;
  m.setAttribute("role", kind === "err" ? "alert" : "status");
  m.replaceChildren(text ? h("span", { dir: "auto" }, text) : "");
  if (path) m.append(wb() ? h("button.link", { title: path, onclick: () => wb().reveal(path) }, `Show in ${FILE_MANAGER}`) : h("span.note", path));
  if (text && kind === "err") m.append(h("button.quiet.small", { "aria-label": "Dismiss this message", title: "Dismiss", onclick: () => { msg(""); if (panel.isOpen) $("panelTitle").focus(); else focusPage(); } }, "×"));
}
function spinner() { $("spinner").hidden = S.busy <= 0; }

function updateButtons() {
  const t = S.active, has = !!t;
  for (const c of ["save", "saveAs", "print", "organize"]) enable(cmdButton(c), has);
  enable(cmdButton("undo"), has && !!(t.doc.can_undo || t.viewer.canUndoLocal || t.viewer.uncommitted));
  enable(cmdButton("redo"), has && !!(t.doc.can_redo || t.viewer.canRedoLocal));
  cmdButton("print").title = wb() ? keyLabel("Print (⌘P)") : "Printing works in Workbench";
}

function renderStatus() {
  const t = S.active, d = t?.doc;
  $("detailsBtn").hidden = !t;
  if (!t) showDetails(false);
  $("stPages").textContent = t ? `Page ${Math.min(t.viewer.currentPage, d.page_count)} of ${d.page_count}` : "";
  $("stSaved").textContent = !t ? "" : t.dirty ? "Unsaved changes" : "Saved";
  $("stSaved").className = t?.dirty ? "unsaved" : "";
  $("stLock").textContent = d?.security?.on_save ? "Password on save" : "";
  if (!$("details").hidden) renderDetails();
}
function renderDetails() {
  const t = S.active, d = t.doc, pg = d.pages[Math.min(t.viewer.currentPage, d.page_count) - 1];
  const rows = [["File", d.path || "Not saved yet"], ["File size", fmtBytes(d.size_bytes)],
    ["Page size", pg && `${(pg.w / 72).toFixed(2)} × ${(pg.h / 72).toFixed(2)} in, ${Math.round((pg.w / 72) * 25.4)} × ${Math.round((pg.h / 72) * 25.4)} mm`],
    ["Version", String(d.version)], ["Last change", d.last_op],
    ["Not saved", t.viewer.uncommitted && "Annotations or form fields"]];
  $("details").replaceChildren(h("dl", rows.filter(([, v]) => v).map(([k, v]) => [h("dt", k), h("dd", v)])));
}
function showDetails(on, refocus = false) {
  const el = $("details");
  if (on === !el.hidden) return;
  if (on) { if ($("main").inert) toggleAssistant(false); renderDetails(); }
  el.hidden = !on;
  $("detailsBtn").setAttribute("aria-expanded", on);
  if (on) el.focus(); else if (refocus) $("detailsBtn").focus();
}

const ago = (t) => {
  const s = Math.max(0, Date.now() / 1000 - (t || 0));
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(t * 1000).toLocaleDateString();
};
const FEW = 8, whole = new Set(), drawn = {};        // lists shown in full; what each list shows now
function fillList(id, items, row, none) {
  const now = JSON.stringify([items, whole.has(id), Math.floor(Date.now() / 60000)]);
  if (drawn[id] === now) return;                       // unchanged: keep the keyboard where it is
  drawn[id] = now;
  const some = whole.has(id) ? items : items.slice(0, FEW);
  $(id).replaceChildren(items.length ? h("ul", some.map((x) => h("li", row(x)))) : h("p.note", none));
  if (some.length < items.length) $(id).append(h("button.link.all", { onclick: () => {
    whole.add(id);
    fillList(id, items, row, none);
    $(id).querySelectorAll(".open")[FEW]?.focus();
  } }, `Show all ${items.length}`));
}
const failed = (id, what, e) => { drawn[id] = null; $(id).replaceChildren(h("p.err", `Couldn't load ${what}: ${e.message}`)); };
async function deleteChat(c) {
  if (!await ask("Delete this chat?", c.title || "", [{ label: "Cancel", value: null }, { label: "Delete", value: true, danger: true }])) return;
  try { await api(`/api/chats/${c.id}/delete`, {}); } catch (e) { msg(`Couldn't delete the chat: ${e.message}`, "err"); return; }
  forgetChat(c.id);
  await loadRecentNow();
  ($("chats").querySelector(".open") || $("startNewChat")).focus();
}
async function loadRecentNow() {
  await Promise.all([
    api("/api/recent").then(({ files }) => fillList("recent", files || [], (f) =>
      h("button.open", { title: f.path, onclick: () => openPaths([f.path]) }, h("span.cut", { dir: "auto" }, f.name), h("span.note.cut.path", pathText(f.path))),
    "Files you open are listed here."), (e) => failed("recent", "recent files", e)),
    api("/api/chats").then(({ chats }) => fillList("chats", (chats || []).slice(0, 30), (c) => [
      h("button.open", { title: c.doc_path || c.doc_name || "", onclick: () => resumeChat(c) }, h("span.cut", { dir: "auto" }, c.title || "Chat"), h("span.note.cut", `${chatLabel(c)} · ${ago(c.updated)}`)),
      h("button.quiet.small.close", { title: "Delete", "aria-label": `Delete the chat ${c.title || ""}`, onclick: () => deleteChat(c) }, "×")],
    "No chats yet."), (e) => failed("chats", "chats", e)),
  ]);
}
const loadRecent = debounce(loadRecentNow, 50);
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
  $("organizeBtn").setAttribute("aria-pressed", S.organizing);
}

// ---------------------------------------------------------------------------------------------
// Keyboard. Shared by the parent page and (forwarded) the viewer iframes.
function handleKey(e, fromViewer) {
  if (document.querySelector("dialog[open]")) return false;   // modal dialogs handle their own keys
  const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  const typing = isTyping(e.target);
  if (k === "Escape") {
    if (openMenu) { closeMenu(true); return true; }
    if (!$("details").hidden) { showDetails(false, true); return true; }
    if (typing && fromViewer) return false;         // let an inline editor / form field handle Esc
    if (S.mode) { stopMode(); return true; }
    if (!fromViewer && panel.isOpen) { panel.close(); return true; }
    if (!fromViewer && S.organizing) { setOrganize(false); return true; }
    if (assistantOpen() && $("assistant").contains(document.activeElement)) { toggleAssistant(false); return true; }
    return false;
  }
  if (k === "F6") { nextArea(e.shiftKey ? -1 : 1); return true; }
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

function focusPage() {
  if (S.organizing) $("organize").querySelector(".org-grid").focus();
  else if (S.active) { S.active.viewer.iframe.focus(); S.active.viewer.focus(); }
  else $("startOpen").focus();
}
/** F6: go round the toolbar, tabs, page, tool panel, assistant and status bar. */
function nextArea(dir) {
  closeMenu(true);
  showDetails(false, true);
  const areas = [[$("toolbar"), () => cmdButton("open").focus()], [$("tabs"), () => nameOf(S.active).focus()], [$("main"), focusPage],
    [$("panel"), () => $("panelTitle").focus()], [$("assistant"), () => $("asText").focus()], [$("status"), () => $("detailsBtn").focus()]]
    .filter(([el]) => !el.hidden && !el.inert && (el.id !== "status" || S.active));
  const at = areas.findIndex(([el]) => el.contains(document.activeElement));
  areas[at < 0 ? 0 : (at + dir + areas.length) % areas.length][1]();
}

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
  if (!$("details").hidden && !e.target.closest("#details, #detailsBtn")) showDetails(false);
  const b = e.target.closest("[data-cmd]");
  if (b && isOn(b)) { CMDS[b.dataset.cmd]?.(); return; }
  const m = e.target.closest("[data-menu]");
  if (m) { showMenu(m); return; }
  if (openMenu && !openMenu.el.contains(e.target)) closeMenu();
});
$("detailsBtn").onclick = () => showDetails($("details").hidden, true);
document.addEventListener("mouseover", (e) => {
  const m = e.target.closest?.("#toolbar [data-menu]");
  if (m && openMenu && openMenu.btn !== m) showMenu(m);
});
window.addEventListener("blur", () => setTimeout(() => { if (document.activeElement?.tagName === "IFRAME") { closeMenu(); showDetails(false); } }, 0));
new ResizeObserver(() => nameOf(S.active).scrollIntoView({ block: "nearest", inline: "nearest" })).observe($("tabs"));
const cramped = matchMedia("(max-width: 68rem)");      // no room for the page, a tool panel and the assistant at once
panel.onOpen = () => { if (cramped.matches && assistantOpen()) toggleAssistant(false); };
cramped.addEventListener("change", () => { if (panel.isOpen) panel.onOpen(); });

async function init() {
  if (wb()) {
    const w = wb();
    w.onOpenFiles((paths) => openPaths(paths));
    w.onDrag((s) => { clearTimeout(dragTimer); wbDrag = s === "enter"; dropOn(wbDrag); });
    w.onCloseRequest(() => closeRequest());
  }
  initAssistant({ activeTab: () => S.active, openPaths, onOpen: () => { if (cramped.matches) panel.close(); }, onChatsChanged: () => { if (!S.active) loadRecent(); } });
  $("startNewChat").onclick = () => { activate(null); toggleAssistant(true); };
  for (const el of document.querySelectorAll("[title]")) el.title = keyLabel(el.title);
  for (const b of document.querySelectorAll("[data-menu]")) { b.setAttribute("aria-haspopup", "menu"); b.setAttribute("aria-expanded", "false"); }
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
