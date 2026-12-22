// Small shared helpers: fetch wrappers, DOM builder, page-range parsing, dialogs.

export class ApiError extends Error {
  constructor(status, detail, code) { super(detail || `HTTP ${status}`); this.status = status; this.code = code || null; }
}

async function check(r) {
  if (r.ok) return r.json();
  const j = await r.json().catch(() => ({}));
  const d = Array.isArray(j.detail) ? j.detail.map((x) => x.msg || JSON.stringify(x)).join("; ") : j.detail;
  throw new ApiError(r.status, d || r.statusText, j.code);
}

/** GET when body is undefined, else POST JSON. */
export async function api(path, body, opts = {}) {
  const init = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) };
  if (opts.signal) init.signal = opts.signal;
  return check(await fetch(path, init));
}

/** POST raw bytes to an endpoint that needs the X-PDF-Editor header. */
export async function postBytes(path, data, headers = {}) {
  return check(await fetch(path, { method: "POST", body: data,
    headers: { "Content-Type": "application/pdf", "X-PDF-Editor": "1", ...headers } }));
}

export const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
export const $ = (id) => document.getElementById(id);

const PROPS = new Set(["value", "checked", "selected", "disabled", "hidden", "textContent", "indeterminate", "multiple", "htmlFor"]);

/** h("div.cls#id", {attrs/props/on*, vars: {custom property: value}}, ...children). Strings become text nodes. */
export function h(sel, attrs, ...kids) {
  const m = sel.match(/^([a-z0-9]+)?((?:[.#][\w-]+)*)$/i);
  const el = document.createElement(m[1] || "div");
  for (const p of (m[2] || "").match(/[.#][\w-]+/g) || []) p[0] === "." ? el.classList.add(p.slice(1)) : (el.id = p.slice(1));
  if (attrs && (typeof attrs !== "object" || attrs instanceof Node || Array.isArray(attrs))) { kids.unshift(attrs); attrs = null; }
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "vars") setVars(el, v);
    else if (PROPS.has(k)) el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of kids.flat(Infinity)) if (c !== null && c !== undefined && c !== false) el.append(c instanceof Node ? c : String(c));
  return el;
}

/** Hand measured positions and sizes to the stylesheet. */
export function setVars(el, vars) { for (const [k, v] of Object.entries(vars)) el.style.setProperty(k, v); }
/** Tell a screen reader what changed. */
export function say(text) { $("live").textContent = text; }

export function fmtBytes(n) {
  if (n == null) return "";
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10240 ? 1 : 0)} KB`;
  return `${(n / 1048576).toFixed(n < 10485760 ? 2 : 1)} MB`;
}

export const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
/** A path for a box that is cut at its start (direction: rtl): kept left to right, folder by folder, whatever the script. */
export const pathText = (p) => h("bdi", { dir: "ltr" }, String(p).replace(/[\\/]/g, "$&\u200E"));
export const basename = (p) => String(p || "").split(/[\\/]/).pop();
// Shortcuts: ⌘ on macOS, Ctrl elsewhere (Workbench on Windows, browsers on Windows/Linux).
export const IS_MAC = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
export const modKey = (e) => (IS_MAC ? e.metaKey && !e.ctrlKey : e.ctrlKey && !e.metaKey);
/** "⌘Z" → "Ctrl+Z", "⇧⌘S" → "Ctrl+Shift+S" off the Mac. */
export const keyLabel = (s) => (IS_MAC ? s : String(s).replace(/⇧⌘(\w)/g, "Ctrl+Shift+$1").replace(/⌘(\w)/g, "Ctrl+$1"));
export const FILE_MANAGER = IS_MAC ? "Finder" : /Win/.test(navigator.platform || navigator.userAgent) ? "Explorer" : "folder";
export const stem = (name) => String(name || "document").replace(/\.[^.]+$/, "");
export const isTyping = (t) => !!t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName || "")) &&
  !(t.tagName === "INPUT" && /^(checkbox|radio|button|submit|range|color)$/.test(t.type));

/**
 * Parse "1-3, 7, 10-" into sorted unique 1-based page numbers.
 * Throws an Error with a readable message on bad input.
 */
export function parseRanges(spec, count) {
  const out = new Set();
  const s = String(spec || "").trim();
  if (!s) throw new Error("Enter pages, e.g. 1-3, 7, 10-");
  for (const part of s.split(/[,;\s]+/).filter(Boolean)) {
    const m = part.match(/^(\d*)\s*[-–]\s*(\d*)$/);
    let a, b;
    if (m) { a = m[1] ? +m[1] : 1; b = m[2] ? +m[2] : count; }
    else if (/^\d+$/.test(part)) a = b = +part;
    else throw new Error(`Bad page range "${part}"`);
    if (a < 1 || b > count || a > b) throw new Error(`Pages must be between 1 and ${count} ("${part}")`);
    for (let i = a; i <= b; i++) out.add(i);
  }
  return [...out].sort((x, y) => x - y);
}

/** Compact "1-3, 7" description of a sorted page list. */
export function describePages(pages) {
  if (!pages || !pages.length) return "";
  const out = []; let a = pages[0], b = a;
  for (const p of pages.slice(1)) { if (p === b + 1) b = p; else { out.push(a === b ? `${a}` : `${a}-${b}`); a = b = p; } }
  out.push(a === b ? `${a}` : `${a}-${b}`);
  return out.join(", ");
}

// ---- modal dialogs --------------------------------------------------------

function modal(build) {
  return new Promise((resolve) => {
    const dlg = h("dialog", { "aria-labelledby": "dialogTitle" });
    let done = false;
    const finish = (v) => { if (done) return; done = true; dlg.close(); dlg.remove(); resolve(v); };
    build(dlg, finish);
    dlg.addEventListener("cancel", (e) => { e.preventDefault(); finish(dlg._cancelValue ?? null); });
    document.body.append(dlg);
    dlg.showModal();
    (dlg.querySelector("input") || dlg.querySelector("button.primary"))?.focus();
  });
}

/** Buttons: [{label, value, primary?, danger?, left?}]. Resolves to the chosen value (Esc = cancelValue). */
export function ask(title, text, buttons, cancelValue = null) {
  return modal((dlg, finish) => {
    dlg._cancelValue = cancelValue;
    dlg.append(...[h("h2#dialogTitle", title), text ? h("p", text) : null,
      h("div.btns", buttons.map((b) => h("button", { class: [b.primary && "primary", b.danger && "danger", b.left && "left"].filter(Boolean).join(" "), onclick: () => finish(b.value) }, b.label)))].filter(Boolean));
  });
}

export function promptText(title, text, { value = "", password = false, okLabel = "OK", error = "" } = {}) {
  return modal((dlg, finish) => {
    const input = h("input", { type: password ? "password" : "text", value, autocomplete: "off", "aria-label": title });
    const ok = () => finish(input.value);
    input.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); ok(); } });
    dlg.append(...[h("h2#dialogTitle", title), text ? h("p", text) : null, error ? h("p.err", { role: "alert" }, error) : null, input,
      h("div.btns", h("button", { onclick: () => finish(null) }, "Cancel"), h("button.primary", { onclick: ok }, okLabel))].filter(Boolean));
  });
}
