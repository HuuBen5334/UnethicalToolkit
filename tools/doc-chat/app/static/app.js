"use strict";
const $ = (id) => document.getElementById(id);

/** Build an element: h("p", {class, text, onclick, ...attributes}, ...children). */
function h(tag, props = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "text") e.textContent = v;
    else if (k === "html") e.innerHTML = v;
    else if (k.startsWith("on")) e[k] = v;
    else e.setAttribute(k, v === true ? "" : v);
  }
  e.append(...children.filter((c) => c !== null && c !== undefined && c !== false));
  return e;
}

async function request(path, options) {
  try { return await fetch(path, options); }
  catch (e) { throw e.name === "AbortError" ? e : new Error("Doc Chat isn't answering. Is it still running?"); }
}
async function api(path, body) {
  const r = await request(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(await problem(r));
  return r.json();
}
async function problem(r) {
  const { detail } = await r.json().catch(() => ({}));
  return typeof detail === "string" ? detail : `Doc Chat refused the request (${r.status} ${r.statusText}).`;
}

const base = (p) => String(p).split(/[\\/]/).pop() || String(p);
const plural = (n, one, many = one + "s") => `${n.toLocaleString()} ${n === 1 ? one : many}`;
const size = (n) => n >= 1e9 ? (n / 1e9).toFixed(1) + " GB" : Math.round(n / 1e6) + " MB";
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const say = (text) => { $("live").textContent = text; };
const note = (text = "") => { $("note").textContent = text; };

function when(seconds) {
  const d = new Date(seconds * 1000), days = Math.round((new Date().setHours(0, 0, 0, 0) - new Date(d).setHours(0, 0, 0, 0)) / 864e5);
  if (days === 0) return d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  if (days === 1) return "Yesterday";
  return d.toLocaleDateString([], { day: "numeric", month: "short", year: d.getFullYear() === new Date().getFullYear() ? undefined : "numeric" });
}

/** Small, safe Markdown: escape first, then add a few tags. Citations link only to passages that exist. */
function md(text, sources) {
  const blocks = [], known = new Map(sources.map((s) => [String(s.n), s]));
  const s = esc(text.replace(/\u0000/g, "")).replace(/```[\w-]*\n?([\s\S]*?)(```|$)/g, (_, code) => {
    blocks.push(`<pre dir="ltr" tabindex="0"><code>${code}</code></pre>`); return `\n\u0000${blocks.length - 1}\u0000\n`;
  });
  const cite = (n) => known.has(n)
    ? `<button type="button" class="cite" data-n="${n}" aria-label="Source ${n}: ${esc(place(known.get(n)))}">${n}</button>` : `[${n}]`;
  const inline = (t) => t
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<b>$1</b>")
    .replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<i>$2</i>")
    .replace(/\[(\d{1,2}(?:\s*,\s*\d{1,2})*)\]/g, (_, ns) => ns.split(",").map((n) => cite(n.trim())).join(""));
  const out = []; let list = null;
  for (const line of s.split("\n")) {
    const block = line.match(/^\u0000(\d+)\u0000$/);
    const ul = line.match(/^\s*[-*•]\s+(.*)/), ol = line.match(/^\s*(\d+)[.)]\s+(.*)/), head = line.match(/^#{1,6}\s+(.*)/);
    const kind = ul ? "ul" : ol ? "ol" : null;
    if (list && list !== kind) { out.push(`</${list}>`); list = null; }
    if (kind) {
      if (!list) { out.push(ol ? `<ol dir="auto" start="${ol[1]}">` : `<ul dir="auto">`); list = kind; }
      out.push(`<li>${inline(ul ? ul[1] : ol[2])}</li>`);
    }
    else if (block) out.push(blocks[block[1]]);
    else if (head) out.push(`<h3 dir="auto">${inline(head[1])}</h3>`);
    else if (line.trim()) out.push(`<p dir="auto">${inline(line)}</p>`);
  }
  if (list) out.push(`</${list}>`);
  return out.join("");
}
const place = (s) => s.name + (s.page ? `, page ${s.page}` : "");

// ---- state -----------------------------------------------------------------------------------
// chat: {id, title, files: [{name, path?, pending, error?}], messages, draft, answering: AbortController | null}
// message: as saved by the server; `fresh` marks a failed answer that was never saved.
const newChat = () => ({ id: null, title: null, files: [], messages: [], draft: "", answering: null });
let state = null, chat = newChat();
const live = new Map();       // chats being answered, by id: they go on while another chat is open
const visited = new Map();    // chats opened since the page loaded, by id: their drafts and attachments stay
let unsent = null;            // the chat without an id that was left with something in it
const drawer = { view: null, opener: null, message: null, n: null };

const hasSources = () => !!state?.sources?.length;
const ready = (c) => c.files.filter((f) => f.path && !f.pending && !f.error);
/** The local AI needs an action first: its button is the view's main one. */
const needsAI = () => !!state && (!state.ollama.running || !!state.ollama.pull_error);

// ---- conversation ----------------------------------------------------------------------------
const atEnd = () => { const m = $("main"); return m.scrollHeight - m.scrollTop - m.clientHeight < 48; };
const toEnd = () => { $("main").scrollTop = $("main").scrollHeight; };

function render() {
  $("title").textContent = chat.title || "Doc Chat";
  document.title = chat.title ? `${chat.title} · Doc Chat` : "Doc Chat";
  const turns = [];
  for (let i = 0; i < chat.messages.length; i += 2) turns.push(turn(chat.messages[i], chat.messages[i + 1]));
  $("thread").replaceChildren(...(turns.length ? turns : [emptyChat()]));
  renderFiles(); renderInput();
}

function turn(q, a) {
  const t = h("article", { class: "turn" },
    h("div", {},
      q.files?.length ? h("p", { class: "muted about wrap", dir: "auto", text: "About " + q.files.join(", ") }) : null,
      h("h2", { class: "asked", dir: "auto", text: q.content })),
    h("div", { class: "answer" }), h("div", { class: "after" }));
  t.message = a;
  fillAnswer(t);
  return t;
}
function fillAnswer(t) {
  const a = t.message, answering = !!a.phase;
  t.querySelector(".answer").innerHTML = a.content ? md(a.content, a.sources) : "";
  const after = [];
  if (answering && !a.content) after.push(h("span", { class: "spin" }), h("span", { class: "muted", text: a.phase }));
  if (!answering && a.sources.length && a.content) {
    after.push(h("button", { type: "button", class: "link", text: plural(a.sources.length, "source passage"), onclick: (e) => openDrawer("passages", e.currentTarget, a) }));
  }
  if (!answering && a.incomplete) after.push(h("span", { class: a.fresh ? "err wrap" : "muted wrap", text: a.incomplete }));
  if (a.fresh) after.push(h("button", { type: "button", class: "link", text: "Try again", onclick: () => retry(a) }));
  t.querySelector(".after").replaceChildren(...after);
}
const turnOf = (a) => [...$("thread").children].find((t) => t.message === a);

function emptyChat() {
  const box = h("div", { class: "empty" });
  const suggest = (...qs) => h("ul", {}, ...qs.map((q) => h("li", {}, h("button", { type: "button", class: "link", text: q, onclick: () => ask(q) }))));
  if (chat.files.length) {
    const one = chat.files.length === 1;
    box.append(h("h2", { class: "wrap", dir: "auto", text: one ? `Ask about ${chat.files[0].name}` : `Ask about ${chat.files.length} files` }),
      h("p", { text: `Answers come from ${one ? "this file" : "these files"} only.` }),
      suggest("Summarize this", "What are the key points?", "List any dates, deadlines or amounts"));
  } else if (!state) {
    box.append(h("p", { text: "Loading…" }));
  } else if (!hasSources()) {
    box.append(h("h2", { text: "Ask questions about your documents" }),
      h("p", { text: "PDF, Word, Markdown and text. They stay on this computer." }),
      h("div", { class: "row" },
        h("button", { type: "button", id: "addDocs", class: needsAI() ? "" : "primary", text: "Add documents", onclick: attachFiles }),
        h("button", { type: "button", class: "quiet", text: "Add a folder", onclick: addFolder })));
  } else {
    box.append(h("h2", { text: "Ask about your documents" }),
      h("p", { text: `Searches ${plural(state.index.files, "file")}. Attach files to ask about only those. Answers can be wrong: check the passages they cite.` }),
      suggest("Summarize what these documents are about", "What are the key dates and deadlines?", "List any amounts of money mentioned"));
  }
  return box;
}

$("thread").addEventListener("click", (e) => {
  const c = e.target.closest(".cite");
  if (c) openDrawer("passages", c, c.closest(".turn").message, Number(c.dataset.n));
});

function show(c) {
  chat.draft = $("q").value;
  if (!chat.id && !chat.answering && (chat.draft.trim() || chat.files.length || chat.messages.length)) unsent = chat;
  if (c === unsent) unsent = null;
  chat = c;
  if (c.id) visited.set(c.id, c);
  $("q").value = c.draft;
  if (drawer.view === "passages") closeDrawer(false);
  note(); render(); autosize(); toEnd();
  if (drawer.view) renderDrawer();
}

async function openChat(id) {
  if (!live.has(id)) {
    try {
      const saved = await api(`/api/chats/${id}`), c = visited.get(id);
      if (c?.answering) { /* asked while it was loading */ }
      else if (c) {
        for (const f of c.files) f.error ||= saved.files.find((x) => x.path === f.path)?.error;
        const failed = c.messages.filter((m, i) => m.fresh || c.messages[i + 1]?.fresh);
        Object.assign(c, { title: saved.title, messages: [...saved.messages, ...failed] });
        show(c);
      } else show({ ...newChat(), id, title: saved.title, files: saved.files, messages: saved.messages });
    } catch (e) { note(e.message); loadChats(); return; }
  }
  if (live.has(id)) show(live.get(id));
  if (narrow.matches) closeDrawer(false);
  $("q").focus();
}

// ---- asking ----------------------------------------------------------------------------------
/** Why this question can't be asked now, or "". */
function refusal(c, question) {
  const scope = ready(c);
  if (question.length > 4000) return `A question can have up to 4,000 characters. This one has ${question.length.toLocaleString()}.`;
  if (c.files.some((f) => f.pending)) return "Still reading the attached files. Ask again in a moment.";
  if (c.files.length && !scope.length) return "None of the attached files can be read. Remove them to search your sources instead.";
  if (scope.length > 50) return `A chat can ask about up to 50 files. ${scope.length} are attached.`;
  return scope.length || hasSources() ? "" : "Add documents first.";
}

async function ask(question) {
  const c = chat, scope = ready(c);
  question = question.trim();
  if (!question || c.answering) return;
  const why = refusal(c, question);
  note(why);
  if (why) return;

  const q = { role: "user", content: question, files: scope.map((f) => f.name) };
  const a = { role: "assistant", content: "", sources: [], incomplete: null, phase: scope.length ? "Reading the attached files…" : "Searching your documents…" };
  c.messages.push(q, a);
  c.answering = new AbortController();
  if ($("q").value.trim() === question) { $("q").value = ""; autosize(); }
  if (!c.title) c.title = question.replace(/\s+/g, " ").slice(0, 60);
  render(); toEnd(); say(a.phase);
  let id = c.id;
  if (id) live.set(id, c);
  try {
    const r = await request("/api/chat", {
      method: "POST", headers: { "Content-Type": "application/json" }, signal: c.answering.signal,
      body: JSON.stringify({ question, chat_id: c.id, paths: scope.length ? scope.map((f) => f.path) : null }),
    });
    if (!r.ok) throw new Error(await problem(r));
    const reader = r.body.getReader(), dec = new TextDecoder();
    for (let buf = "", ended = false; !ended;) {
      const { value, done } = await reader.read();
      if (done) throw new Error("Doc Chat stopped before the answer was finished.");
      buf += dec.decode(value, { stream: true });
      for (let nl; (nl = buf.indexOf("\n")) >= 0; buf = buf.slice(nl + 1)) {
        const ev = JSON.parse(buf.slice(0, nl));
        if (ev.type === "chat") { id = ev.id; c.title = ev.title; live.set(id, c); if (drawer.view === "chats") renderDrawer(); }
        else if (ev.type === "sources") { a.sources = ev.sources; a.phase = "Thinking…"; }
        else if (ev.type === "token") { a.content += ev.text; }
        else if (ev.type === "saved") { c.id = id; visited.set(id, c); }
        else if (ev.type === "error") a.incomplete = ev.error;
        else if (ev.type === "unsaved") note(ev.error);
        else if (ev.type === "done") ended = true;
      }
      update(c, a);
    }
  } catch (e) {
    a.incomplete = e.name === "AbortError" ? "Stopped before it finished." : e.message;
  }
  a.phase = null;
  a.fresh = !a.content;
  c.answering = null;
  live.delete(id);
  if (!c.id && c !== chat) unsent ??= c;
  update(c, a);
  if (chat === c) { $("title").textContent = c.title; renderInput(); }
  say(a.content ? `Answer ready: ${c.title}` : a.incomplete);
  loadChats();
}
function update(c, a) {
  if (chat !== c) return;
  const follow = atEnd(), t = turnOf(a);
  if (t) fillAnswer(t);
  if (follow) toEnd();
}
function retry(a) {
  const i = chat.messages.indexOf(a);
  if (i < 1 || chat.answering) return;
  const why = refusal(chat, chat.messages[i - 1].content);
  if (why) return note(why);
  const [q] = chat.messages.splice(i - 1, 2);
  render(); ask(q.content); $("q").focus();
}

function autosize() {
  const t = $("q");
  t.style.height = "auto";
  t.style.height = t.scrollHeight + "px";
}
function renderInput() {
  const b = $("send"), busy = !!chat.answering, text = !!$("q").value.trim();
  b.textContent = busy ? "Stop" : "Send";
  b.disabled = !busy && !text;
  b.className = !busy && text && !needsAI() && (hasSources() || chat.files.length) ? "primary" : "";
  $("q").placeholder = chat.files.length ? "Ask about the attached files" : "Ask about your documents";
}
$("q").addEventListener("input", () => { autosize(); renderInput(); });
$("q").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); ask($("q").value); } });
$("form").addEventListener("submit", (e) => { e.preventDefault(); chat.answering ? chat.answering.abort() : ask($("q").value); $("q").focus(); });
window.addEventListener("resize", autosize);

// ---- attached files ---------------------------------------------------------------------------
const wb = window.workbench;    // inside Workbench: native pickers, and real paths for dropped files
const DOC_TYPES = ["pdf", "md", "markdown", "txt", "text", "docx", "rst", "org"];

function renderFiles() {
  $("files").replaceChildren(...chat.files.map((f) => h("li", { title: f.path || f.name },
    f.pending ? h("span", { class: "spin" }) : null,
    h("span", { class: "item" }, h("span", { class: "cut", dir: "auto", text: f.name }), f.error ? h("span", { class: "err", text: f.error }) : null),
    h("button", { type: "button", class: "quiet", text: "✕", "aria-label": `Remove ${f.name} from this chat`,
      onclick: () => { chat.files = chat.files.filter((x) => x !== f); filesChanged(chat); $("q").focus(); } }))));
}
function filesChanged(c) {
  if (c !== chat) return;
  renderFiles(); renderInput();
  if (!c.messages.length) $("thread").replaceChildren(emptyChat());
}

/** Attach to the chat `c`, whichever is open by now or when `load` is done. */
async function attach(c, names, load) {
  const waiting = names.map((name) => ({ name, pending: true }));
  c.files.push(...waiting); note(); filesChanged(c);
  await Promise.all(load(waiting).map(async ([mine, result]) => {
    try {
      const files = (await result).files || [];
      mine.forEach((w, i) => {
        const f = files[i];
        if (!c.files.includes(w)) return;                                   // removed meanwhile
        if (f) c.files = c.files.filter((x) => x === w || x.path !== f.path || !x.error);     // attached again
        if (!f || f.folder || c.files.some((x) => x !== w && x.path === f.path)) c.files = c.files.filter((x) => x !== w);
        else Object.assign(w, { name: f.name, path: f.path, error: f.error, pending: false });
      });
    } catch (e) { for (const w of mine) Object.assign(w, { pending: false, error: e.message }); }
    filesChanged(c);
  }));
  refreshNow().catch(() => {});
}
const attachPaths = (paths, c = chat) => paths.length && attach(c, paths.map(base), (all) => [[all, api("/api/sources/files", { paths })]]);
const uploadFiles = (files, c = chat) => files.length && attach(c, files.map((f) => f.name), (all) => all.map((w, i) => [[w], upload(files[i])]));

async function upload(f) {
  const r = await request("/api/upload", { method: "POST", body: f,
    headers: { "X-Doc-Chat": "1", "X-Filename": encodeURIComponent(f.name), "Content-Type": "application/octet-stream" } });
  if (!r.ok) throw new Error(await problem(r));
  return r.json();
}

async function attachFiles() {
  note();
  const c = chat;
  try {
    if (wb) {
      const paths = await wb.openFiles({ types: DOC_TYPES, multiple: true, title: "Choose documents to attach" });
      attachPaths(paths || [], c);
    } else if (state?.native_picker) {
      const r = await api("/api/sources/files", {});
      if (!r.cancelled) attach(c, r.files.map((f) => f.name), (all) => [[all, r]]);
    } else {
      const input = h("input", { type: "file", multiple: true, accept: DOC_TYPES.map((t) => "." + t).join(",") });
      input.onchange = () => uploadFiles([...input.files], c);
      input.click();
    }
  } catch (e) { note(e.message); }
  $("q").focus();
}

async function addFolder() {
  note();
  try {
    let paths = null;
    if (wb) paths = [await wb.chooseFolder({ title: "Choose a folder of documents" })];
    else if (!state?.native_picker) paths = [prompt("Full path of a folder of documents to search:")?.trim()];
    if (paths === null) await api("/api/sources/folder", {});
    else if (paths[0]) await api("/api/sources/folder", { paths });
    await refreshNow();
  } catch (e) { note(e.message); }
}

// Dropped files: Workbench hands over paths; a browser only gives their bytes, so those are uploaded.
const dropping = (on) => $("drop").classList.toggle("on", on);
if (wb) {
  wb.onOpenFiles((paths) => attachPaths(paths));
  wb.onDrag((s) => dropping(s === "enter"));
}
let depth = 0;
const isFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
window.addEventListener("dragenter", (e) => { if (isFiles(e)) { e.preventDefault(); depth++; dropping(true); } });
window.addEventListener("dragover", (e) => { if (isFiles(e)) e.preventDefault(); });
window.addEventListener("dragleave", (e) => { if (isFiles(e) && --depth <= 0) { depth = 0; dropping(false); } });
window.addEventListener("drop", (e) => { if (isFiles(e)) { e.preventDefault(); depth = 0; dropping(false); uploadFiles([...e.dataTransfer.files]); } });

// ---- side drawer -----------------------------------------------------------------------------
const narrow = matchMedia("(max-width: 46rem)");
const TITLES = { chats: "Chats", sources: "Sources", passages: "Source passages" };
let chats = null, chatsError = "", deleting = null;

function openDrawer(view, opener, message = null, n = null) {
  note();
  Object.assign(drawer, { view, opener, message, n });
  renderDrawer(); covering();
  if (view === "chats") loadChats();
  const target = n && $("drawerBody").querySelector(`[data-n="${n}"]`);
  (target || $("drawerTitle")).focus();
  target?.scrollIntoView({ block: "nearest" });
}
function closeDrawer(focus = true) {
  const { opener } = drawer;
  Object.assign(drawer, { view: null, opener: null, message: null, n: null });
  deleting = null;
  renderDrawer(); covering();
  if (focus) (opener?.isConnected ? opener : $("q")).focus();
}
/** Where the drawer covers the conversation, keep the keyboard out of what is behind it. */
function covering() { $("conv").inert = narrow.matches && !!drawer.view; }
narrow.addEventListener("change", covering);

function renderDrawer() {
  const { view } = drawer;
  $("drawer").hidden = !view;
  $("chatsBtn").setAttribute("aria-expanded", view === "chats");
  $("sourcesBtn").setAttribute("aria-expanded", view === "sources");
  if (!view) return;
  $("drawerTitle").textContent = TITLES[view];
  const body = $("drawerBody"), key = document.activeElement?.closest?.("#drawerBody [data-key]")?.dataset.key;
  body.replaceChildren(...{ chats: chatList, sources: sourceList, passages: passageList }[view]());
  if (key) ([...body.querySelectorAll("[data-key]")].find((e) => e.dataset.key === key) || $("drawerTitle")).focus();
}

async function loadChats() {
  try { chats = (await api("/api/chats")).chats; chatsError = ""; }
  catch (e) { chatsError = `Couldn't load your chats: ${e.message}`; }
  if (drawer.view === "chats") renderDrawer();
}
function chatList() {
  if (chatsError) return [h("p", { class: "err", text: chatsError })];
  if (!chats) return [h("p", { class: "muted", text: "Loading…" })];
  const waiting = [...live].filter(([id]) => !chats.some((c) => c.id === id)).map(([id, c]) => ({ id, title: c.title, files: [] }));
  const all = [...waiting, ...chats];
  if (!all.length) return [h("p", { class: "muted", text: "No saved chats. A chat is saved here with its first answer." })];
  return [h("ul", { class: "list" }, ...all.map((c) => c.id === deleting ? confirmDelete(c) : h("li", { class: c.id === chat.id ? "on" : "" },
    h("button", { type: "button", class: "item", "data-key": "open " + c.id, "aria-current": c.id === chat.id && "true", onclick: () => openChat(c.id) },
      h("span", { class: "cut", dir: "auto", text: c.title }),
      h("span", { class: "muted cut", dir: "auto", text: live.has(c.id) ? "Answering…" : c.error || [when(c.updated), ...c.files].join(" · ") })),
    h("button", { type: "button", class: "quiet", text: "Delete", "data-key": "delete " + c.id, "aria-label": `Delete ${c.title}`,
      onclick: () => { deleting = c.id; renderDrawer(); $("drawerBody").querySelector("[data-key^=keep]").focus(); } }))))];
}
function confirmDelete(c) {
  const close = () => { deleting = null; renderDrawer(); };
  return h("li", {}, h("span", { class: "item" }, h("span", { class: "cut", dir: "auto", text: c.title }), h("span", { class: "muted", text: "Delete this chat for good?" })),
    h("button", { type: "button", text: "Keep", "data-key": "keep " + c.id, onclick: () => { close(); $("drawerTitle").focus(); } }),
    h("button", { type: "button", class: "err", text: "Delete", "data-key": "sure " + c.id, onclick: async () => {
      try {
        await api(`/api/chats/${c.id}/delete`, {});
        live.get(c.id)?.answering?.abort();
        visited.delete(c.id);
        if (chat.id === c.id || live.get(c.id) === chat) { chat.messages = []; show(newChat()); visited.delete(c.id); }
        say(`Deleted ${c.title}`);
      } catch (e) { note(e.message); }
      close(); $("drawerTitle").focus(); loadChats();
    } }));
}

function sourceList() {
  if (!state) return [h("p", { class: "muted", text: "Loading…" })];
  const busy = ["scanning", "indexing"].includes(state.progress.state), failed = state.index.failed;
  const row = (s) => h("li", { title: s.path },
    h("span", { class: "item" }, h("span", { class: "cut", dir: "auto", text: s.name }),
      s.error ? h("span", { class: "err", text: s.error }) : h("span", { class: "muted", text: s.kind === "folder" ? `Folder · ${plural(s.files, "file")}` : "File" })),
    h("button", { type: "button", class: "quiet", text: "Remove", "data-key": "remove " + s.path, "aria-label": `Stop searching ${s.name}`, onclick: () => removeSource(s) }));
  return [
    h("p", { class: "muted", text: hasSources() ? "Every chat without attached files searches these." : "No sources yet. Every chat searches the folders and files you add here." }),
    h("div", { class: "row" },
      h("button", { type: "button", text: "Add folder…", "data-key": "folder", onclick: addFolder }),
      h("button", { type: "button", text: "Add files…", "data-key": "files", onclick: attachFiles }),
      hasSources() ? h("button", { type: "button", class: "quiet", text: busy ? "Refreshing…" : "Refresh", "aria-disabled": busy && "true", "data-key": "refresh", title: "Look for new or changed files", onclick: () => busy || reindex() }) : null),
    state.progress.state === "error" ? h("p", { class: "err wrap", text: `Reading files failed: ${state.progress.error}` }) : null,
    hasSources() ? h("ul", { class: "list" }, ...state.sources.map(row)) : null,
    ...(failed.length ? [h("h3", { text: `${plural(failed.length, "file")} not searchable` }),
      h("ul", { class: "list" }, ...failed.map((f) => h("li", { title: f.path }, h("span", { class: "item" },
        h("span", { class: "cut", dir: "auto", text: base(f.path) }),
        h("span", { class: "muted wrap", text: f.ai_unavailable ? "Waiting for the local AI. Retried automatically." : f.error })))))] : []),
  ].filter(Boolean);
}
async function removeSource(s) {
  try {
    await api("/api/sources/remove", { path: s.path });
    chat.files = chat.files.filter((f) => f.path !== s.path); filesChanged(chat);
    say(`Removed ${s.name}`);
    await refreshNow();
  } catch (e) { note(e.message); }
}
async function reindex() {
  try { await api("/api/reindex", {}); await refreshNow(); } catch (e) { note(e.message); }
}

function passageList() {
  const a = drawer.message;
  return [h("p", { class: "muted", text: "What the answer was written from. Answers can be wrong: check them here." }),
    ...a.sources.map((s) => h("section", { class: "passage" + (s.n === drawer.n ? " on" : ""), "data-n": s.n, "data-key": "passage " + s.n, tabindex: "-1" },
      h("h3", { dir: "auto", text: `${s.n}. ${place(s)}` }),
      h("p", { dir: "auto", text: s.snippet }),
      h("button", { type: "button", class: "link", text: "Open file", "data-key": "file " + s.n, "aria-label": `Open ${s.name}`, title: s.path,
        onclick: () => api("/api/open", { path: s.path }).catch((e) => note(`${s.name}: ${e.message}`)) })))];
}

/** From a saved chat, back to the unsaved one if there is one; from that one, start over. Typed text moves along. */
function startNew() {
  if (!chat.messages.length && !chat.files.length) return;
  const old = chat, typed = $("q").value, next = (old.id || old.answering) && unsent || newChat();
  if (!next.draft) { next.draft = typed; $("q").value = ""; }
  if (!old.id && !old.answering) Object.assign(old, { files: [], messages: [] });
  show(next);
}

const toggle = (view) => (e) => drawer.view === view ? closeDrawer() : openDrawer(view, e.currentTarget);
$("chatsBtn").onclick = toggle("chats");
$("sourcesBtn").onclick = toggle("sources");
$("status").onclick = (e) => openDrawer("sources", e.currentTarget);
$("drawerClose").onclick = () => closeDrawer();
$("newBtn").onclick = () => { startNew(); if (narrow.matches) closeDrawer(false); $("q").focus(); };
$("attachBtn").onclick = attachFiles;
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.isComposing || !drawer.view) return;
  e.preventDefault();
  if (deleting) { deleting = null; renderDrawer(); $("drawerTitle").focus(); } else closeDrawer();
});

// ---- the local AI and the index ----------------------------------------------------------------
const act = (label, path, cls = "") => h("button", { type: "button", class: cls, text: label, onclick: async () => {
  try { await api(path, {}); await refreshNow(); } catch (e) { note(e.message); }
} });
const retryAI = (cls) => act("Retry", "/api/ollama/retry", cls);
const download = (o) => h("a", { href: o.download_url, target: "_blank", rel: "noopener", text: "Download Ollama yourself" });
const bar = (done, total) => h("progress", { max: 100, value: total ? Math.floor((100 * done) / total) : null, "aria-label": "Download progress" });
const amount = (done, total) => total ? `: ${size(done)} of ${size(total)}` : "…";

/** What the local AI needs: [text, ...controls], or null when it is ready. */
function aiNeeds(o) {
  if (!o.running) {
    const i = o.install;
    if (["checking", "starting"].includes(o.state)) return ["Starting Ollama, the local AI…"];
    if (i?.state === "downloading") return [`Downloading Ollama${amount(i.done, i.total)}`, bar(i.done, i.total)];
    if (i?.state === "verifying") return ["Checking the Ollama download…"];
    if (i?.state === "installing") return ["Installing Ollama…"];
    if (o.installed) return [`Ollama isn't running${o.error ? ": " + o.error : "."}`, retryAI("primary")];
    const why = "Doc Chat needs Ollama, a free app that runs the AI on this computer.";
    if (!o.can_install) return [why, h("div", { class: "row" }, download(o), retryAI())];
    return [i?.state === "error" ? `Ollama wasn't installed: ${i.error}` : why, act("Install Ollama", "/api/ollama/install", "primary"),
      h("details", {}, h("summary", { text: "More" }), h("div", { class: "row" }, download(o), retryAI()))];
  }
  if (o.pull) return [`Downloading the AI model ${o.pull.model}${amount(o.pull.completed, o.pull.total)}`, bar(o.pull.completed, o.pull.total)];
  if (o.pull_error) return [o.pull_error, retryAI("primary")];
  if (!o.embed_ready || !o.chat_ready) return [`Getting the AI models ready (${o.chat_model}, ${o.embed_model})…`];
  return null;
}

let shown = null, phase = "";
function renderBanner(needs, lost = false) {
  const now = JSON.stringify(needs?.map((x) => typeof x === "string" ? x : x.outerHTML));
  if (now === shown) return;                    // unchanged: keep focus and what is unfolded
  shown = now;
  $("banner").hidden = !needs;
  $("banner").replaceChildren(...(needs || []).map((x) => typeof x === "string" ? h("p", { class: "wrap" + (lost ? " err" : ""), text: x }) : x));
  const p = needs?.[0].replace(/[:…].*/s, "") || "";
  if (p !== phase) { say(p); phase = p; }
}

function renderStatus() {
  const p = state.progress, failed = state.index.failed.length;
  renderBanner(aiNeeds(state.ollama));
  $("status").textContent = p.state === "scanning" ? "Looking for changed files…"
    : p.state === "indexing" ? `Reading ${p.done + 1} of ${p.total}: ${p.current || ""}`
    : p.state === "error" ? `Reading files failed: ${p.error}`
    : failed ? `${plural(failed, "file")} not searchable` : "";
  $("status").classList.toggle("err", p.state === "error");
  $("sourcesBtn").textContent = hasSources() ? `Sources (${state.sources.length})` : "Sources";
  renderInput();
  if (drawer.view === "sources") renderDrawer();
  if (!chat.messages.length && !$("thread").contains(document.activeElement)) $("thread").replaceChildren(emptyChat());
}

async function refreshNow() { state = await api("/api/status"); renderStatus(); }
async function refresh() {
  let wait = 8000;
  try {
    await refreshNow();
    if (!state.ollama.chat_ready || ["scanning", "indexing"].includes(state.progress.state)) wait = 1500;
  } catch {
    renderBanner(["Doc Chat isn't answering. Trying again…"], true);
    wait = 1500;
  }
  setTimeout(refresh, wait);
}

render(); refresh(); $("q").focus();
