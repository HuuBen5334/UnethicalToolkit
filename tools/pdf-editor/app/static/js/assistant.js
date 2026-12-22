// AI Assistant: a collapsible sidebar on the right where you chat with the local model
// (Ollama) about the PDF in the active tab. Chats are saved by the server (/api/chats).
import { $, h, api, esc, basename, keyLabel, say, setVars } from "/static/js/util.js";

const LS = "pdfe.assistant", LEAST = 280, MOST = 720;
const saved = (() => { try { return JSON.parse(localStorage.getItem(LS) || "{}"); } catch { return {}; } })();
const persist = () => { try { localStorage.setItem(LS, JSON.stringify({ open: A.open, width: A.width })); } catch {} };
const narrow = matchMedia("(max-width: 46rem)");       // the sidebar covers the page (app.css)

const A = {
  host: null,                 // { activeTab(), openPaths(paths), onChatsChanged(), onOpen() }
  open: !!saved.open && !narrow.matches,
  width: Math.min(Math.max(saved.width || 360, LEAST), MOST),
  chat: null,                 // { id, title, messages: [{role, content, sources}] (null: not loaded), abort (while answering), error }
  chatFor: new Map(),         // doc id -> its chat ("" = no PDF)
  shownFor: undefined,        // doc id the sidebar is showing (null = no PDF)
  status: null,
  lost: false,                // the last status request failed
  poll: null,
  started: false,
};

export function initAssistant(host) {
  A.host = host;
  const side = $("assistant"), grip = h("div.as-resize", { role: "separator", tabindex: "0", "aria-orientation": "vertical", "aria-label": "Sidebar width", "aria-valuemin": LEAST, "aria-valuemax": MOST, title: "Drag, or use the left and right arrow keys" });
  const ta = h("textarea#asText", { rows: "1" });
  side.replaceChildren(grip,
    h("div.side-head", h("h2", "AI Assistant"), h("button.quiet.small", { onclick: newChat }, "New chat"),
      h("button.quiet", { title: keyLabel("Close (⌘J)"), "aria-label": "Close the AI Assistant", onclick: () => toggleAssistant(false) }, "×")),
    h("div#asAbout.cut"), h("div#asBanner", { hidden: true, role: "status" }), h("div#asLog", { tabindex: "0", role: "region", "aria-label": "Conversation" }),
    h("p#asError", { role: "alert", hidden: true }),
    h("form#asForm", ta, h("button#asSend", { type: "submit" }, "Send")));
  $("asForm").onsubmit = (e) => { e.preventDefault(); A.chat?.abort ? stop() : send(); };
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  });
  ta.addEventListener("input", () => { autosize(ta); renderInput(); });
  narrow.addEventListener("change", render);
  wireResize(grip, side);
  render();
}

export const assistantOpen = () => A.open;
export const assistantCovers = () => A.open && narrow.matches;

export function toggleAssistant(on = !A.open) {
  const held = $("assistant").contains(document.activeElement);
  A.open = on;
  persist();
  render();
  if (on) {
    A.host.onOpen?.();
    startModel();
    docChanged();
    setTimeout(() => $("asText").focus(), 0);
  } else {
    stopPolling();
    if (held) $("assistantBtn").focus();
  }
}

/** The active tab changed (or a document was replaced): show that PDF's chat. */
export function docChanged() {
  const t = A.host?.activeTab();
  const id = t ? t.doc.id : null;
  renderAbout();
  if (!A.open || id === A.shownFor) return;
  A.shownFor = id;
  A.chat = A.chatFor.get(id ?? "") || null;
  renderLog();
  renderInput();
  if (A.chat && !A.chat.messages) loadChat(A.chat, id ?? "");
}

/** Resume a saved chat (from the Start tab): open its PDF if it still exists. */
export async function resumeChat(c) {
  let t = null;
  if (c.doc_path) {
    try { t = await A.host.openPaths([c.doc_path]); } catch {}
  }
  const open = [...A.chatFor.values()].find((x) => x.id === c.id);
  A.chatFor.set(t ? t.doc.id : "", open || { id: c.id, title: c.title, messages: null });
  A.shownFor = undefined;
  toggleAssistant(true);
}

/** A saved chat was deleted: stop showing it. */
export function forgetChat(id) {
  for (const [key, chat] of A.chatFor) if (chat.id === id) { chat.abort?.abort(); A.chatFor.delete(key); }
  if (A.chat?.id === id) { A.chat = null; renderLog(); renderInput(); }
}

// ---- model status ---------------------------------------------------------------------------
async function startModel() {
  if (!A.started) {
    A.started = true;
    try { await api("/api/assistant/start", {}); } catch {}
  }
  refreshStatus();
}
function stopPolling() { clearTimeout(A.poll); A.poll = null; }
async function refreshStatus() {
  stopPolling();
  try { A.status = await api("/api/assistant/status"); A.lost = false; } catch { A.status = null; A.lost = true; }
  renderStatus();
  if (A.open && !A.status?.chat_ready) A.poll = setTimeout(refreshStatus, 1500);
}
const act = (text, path, cls = "link") => h("button", { type: "button", class: cls, onclick: async () => { try { await api(path, {}); } catch {} refreshStatus(); } }, text);

/** What the assistant needs before it can answer: [text, ...controls], or null when it is ready. */
function needs(s) {
  if (!s) return [A.lost ? "PDF Editor isn't answering. Trying again…" : "Checking the local model…"];
  if (s.chat_ready) return null;
  const retry = (cls) => act("Retry", "/api/assistant/start", cls);
  const download = h("a", { href: s.download_url || "https://ollama.com/download", target: "_blank", rel: "noopener" }, "Download Ollama yourself");
  const bar = (done, total) => h("progress", { max: "100", value: total ? Math.round((100 * done) / total) : 0, "aria-label": "Download progress" });
  const percent = (done, total) => (total ? ` ${Math.round((100 * done) / total)}%` : "");
  if (s.pull) return [`Downloading the AI model ${s.pull.model} (first use only)…${percent(s.pull.completed, s.pull.total)}`, bar(s.pull.completed, s.pull.total)];
  if (s.pull_error) return [s.pull_error, retry("primary")];
  const i = s.install;
  if (i?.state === "downloading") return [`Downloading Ollama (one time)…${percent(i.done, i.total)}`, bar(i.done, i.total)];
  if (i?.state === "verifying") return ["Checking the Ollama download…"];
  if (i?.state === "installing") return ["Installing Ollama…"];
  if (!s.installed && !s.running) {
    const why = "The assistant needs Ollama, a free app that runs the AI on this computer.";
    if (!s.can_install) return [why, download, retry()];
    return [i?.state === "error" ? `Ollama wasn't installed: ${i.error}` : why, act("Install Ollama", "/api/assistant/install-ollama", "primary"),
      h("details", h("summary", "More"), h("div.row", download, retry()))];
  }
  if (s.state === "error" || s.state === "missing") return [`Ollama isn't running${s.error ? `: ${s.error}` : "."}`, retry("primary")];
  if (s.state === "starting" || s.state === "checking") return ["Starting Ollama…"];
  return [`Getting the model ${s.chat_model || ""} ready…`, retry()];
}
let shown = null;
function renderStatus() {
  const list = needs(A.status), now = JSON.stringify(list?.map((x) => x.outerHTML || x));
  if (now === shown) return;                    // unchanged: keep focus and what is unfolded
  shown = now;
  $("asBanner").hidden = !list;
  $("asBanner").replaceChildren(...(list || []).map((x) => (typeof x === "string" ? h("p", x) : x)));
  renderInput();
}

// ---- chats ----------------------------------------------------------------------------------
function newChat() {
  stop();
  const t = A.host.activeTab();
  A.chatFor.delete(t ? t.doc.id : "");
  A.chat = null;
  renderLog();
  renderInput();
  $("asText").focus();
}
async function loadChat(chat, key) {
  try {
    const c = await api(`/api/chats/${chat.id}`);
    chat.title = c.title;
    chat.messages ||= c.messages || [];
  } catch (e) {
    if (A.chatFor.get(key) === chat) A.chatFor.delete(key);
    if (A.chat === chat) { A.chat = null; renderLog(); showError(`Couldn't open this chat: ${e.message}`); return; }
  }
  if (A.chat === chat) renderLog();
}

async function send() {
  const ta = $("asText"), q = ta.value.trim();
  if (!q || A.chat?.abort || (A.chat && !A.chat.messages)) return;
  const t = A.host.activeTab();
  const key = t ? t.doc.id : "";
  if (!A.chat) A.chatFor.set(key, A.chat = { id: null, title: q, messages: [] });
  const chat = A.chat;
  chat.error = null;
  chat.messages.push({ role: "user", content: q });
  const reply = { role: "assistant", content: "", sources: [], pending: true };
  chat.messages.push(reply);
  ta.value = ""; autosize(ta);
  renderLog();
  chat.abort = new AbortController();
  const { signal } = chat.abort;
  renderInput();
  say("Thinking…");
  try {
    const r = await fetch("/api/assistant/ask", {
      method: "POST", headers: { "Content-Type": "application/json" }, signal,
      body: JSON.stringify({ question: q, chat_id: chat.id, doc_id: t ? t.doc.id : null }),
    });
    if (!r.ok) {
      let detail = `Error ${r.status}`;
      try { detail = (await r.json()).detail || detail; } catch {}
      throw new Error(detail);
    }
    const reader = r.body.getReader(), dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let nl;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, nl).trim(); buf = buf.slice(nl + 1);
        if (!line) continue;
        const ev = JSON.parse(line);
        if (ev.type === "chat") { chat.id = ev.id; chat.title = ev.title; }
        else if (ev.type === "sources") reply.sources = ev.sources;
        else if (ev.type === "token") { reply.content += ev.text; if (A.chat === chat) renderLast(); }
        else if (ev.type === "error") reply.error = ev.error;
      }
    }
  } catch (e) {
    if (e.name !== "AbortError") reply.error = e instanceof TypeError ? "PDF Editor isn't answering. Is it still running?" : e.message || String(e);
  } finally {
    reply.pending = false;
    chat.abort = null;
    if (!reply.content && reply.error && !chat.id) {
      // Nothing was saved: keep the question in the box to try again.
      chat.messages.splice(-2, 2);
      chat.error = reply.error;
      if (A.chat === chat && !ta.value.trim()) { ta.value = q; autosize(ta); }
    }
    if (A.chat === chat) { renderLog(); if (!reply.error) say(signal.aborted ? "Stopped" : "Answer ready"); }
    renderInput();
    A.host.onChatsChanged?.();
  }
}
function stop() { A.chat?.abort?.abort(); }

// ---- rendering ------------------------------------------------------------------------------
function render() {
  $("assistant").hidden = !A.open;
  $("assistantBtn").setAttribute("aria-expanded", A.open);
  $("main").inert = A.open && narrow.matches;      // covered: keep the keyboard out of it
  renderAbout();
  renderInput();
}
function renderAbout() {
  const t = A.host?.activeTab();
  $("asAbout").textContent = t ? `About ${t.doc.name}` : "No PDF open: general questions";
  $("asAbout").title = t ? t.doc.path || t.doc.name : "Open a PDF to ask about it";
  const what = t ? "Ask about this PDF" : "Ask anything";
  $("asText").placeholder = what;
  $("asText").setAttribute("aria-label", what);
}
function renderInput() {
  const b = $("asSend"), busy = !!A.chat?.abort, text = !!$("asText").value.trim();
  b.textContent = busy ? "Stop" : "Send";
  b.setAttribute("aria-disabled", !busy && !text);      // not `disabled`: that drops the keyboard focus
  b.className = !busy && text && A.status?.chat_ready ? "primary" : "";
}
function showError(text) { $("asError").hidden = !text; $("asError").textContent = text || ""; }
function renderLog() {
  const log = $("asLog"), msgs = A.chat?.messages;
  showError(A.chat?.error);
  if (A.chat && !msgs) return log.replaceChildren(h("div.as-wait", h("span.spin"), "Loading the chat…"));
  if (!msgs?.length) {
    return log.replaceChildren(h("div.as-empty", A.host?.activeTab()
      ? [h("p", "Summarize it, find a clause, explain a table."), h("p.note", "Answers cite pages. Click one to go there.")]
      : h("p", "Questions go to the AI model on this computer. Nothing is uploaded.")));
  }
  log.replaceChildren(...msgs.map(msgEl));
  log.scrollTop = log.scrollHeight;
}
function renderLast() {
  const log = $("asLog"), msgs = A.chat?.messages || [];
  const last = log.lastElementChild;
  const near = log.scrollHeight - log.scrollTop - log.clientHeight < 60;
  if (last && msgs.length) last.replaceWith(msgEl(msgs.at(-1)));
  if (near) log.scrollTop = log.scrollHeight;
}
function msgEl(m) {
  if (m.role === "user") return h("h3.as-q", { dir: "auto" }, m.content);
  const el = h("div.as-a");
  el.innerHTML = md(m.content || "");
  if (m.pending && !m.content) el.append(h("div.as-wait", h("span.spin"), "Thinking…"));
  const pages = new Map((m.sources || []).map((s) => [String(s.n), s]));
  for (const b of el.querySelectorAll(".cite")) {
    const s = pages.get(b.dataset.n);
    if (!s) { b.replaceWith(document.createTextNode(`[${b.dataset.n}]`)); continue; }
    b.title = `Page ${s.page}: ${s.snippet}`;
    b.setAttribute("aria-label", `Go to page ${s.page}`);
    b.textContent = `p.${s.page}`;
    b.onclick = () => { A.host.activeTab()?.viewer.goToPage(s.page); if (narrow.matches) toggleAssistant(false); };
  }
  if (m.error) el.append(h("p.err", m.error));
  return el;
}

/** Small, safe Markdown: escape first, then bold/italic/code/lists/paragraphs and [n] citations. */
function md(src) {
  let s = esc(src);
  s = s.replace(/```([\s\S]*?)```/g, (_, c) => `<pre>${c.replace(/^\n/, "")}</pre>`);
  s = s.replace(/`([^`\n]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>").replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<i>$2</i>");
  s = s.replace(/\[(\d{1,2})\]/g, '<button type="button" class="cite" data-n="$1">[$1]</button>');
  const out = [];
  let list = null;
  for (const line of s.split("\n")) {
    const li = line.match(/^\s*(?:[-*•]|\d+[.)])\s+(.*)/);
    if (li) { if (!list) { list = []; } list.push(`<li>${li[1]}</li>`); continue; }
    if (list) { out.push(`<ul dir="auto">${list.join("")}</ul>`); list = null; }
    const hd = line.match(/^#{1,4}\s+(.*)/);
    if (hd) out.push(`<p dir="auto"><b>${hd[1]}</b></p>`);
    else if (line.trim()) out.push(`<p dir="auto">${line}</p>`);
  }
  if (list) out.push(`<ul dir="auto">${list.join("")}</ul>`);
  return out.join("");
}

function autosize(ta) { ta.style.height = "auto"; ta.style.height = ta.scrollHeight + 2 + "px"; }

function wireResize(grip, side) {
  const set = (w) => {
    A.width = Math.round(Math.min(Math.max(w, LEAST), MOST));
    setVars(side, { "--js-width": A.width + "px" });
    grip.setAttribute("aria-valuenow", A.width);
  };
  set(A.width);
  grip.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    grip.setPointerCapture(e.pointerId);
    const x0 = e.clientX, w0 = side.offsetWidth;
    document.body.classList.add("resizing");
    const move = (ev) => set(w0 + (x0 - ev.clientX));
    grip.addEventListener("pointermove", move);
    grip.addEventListener("lostpointercapture", () => { grip.removeEventListener("pointermove", move); document.body.classList.remove("resizing"); persist(); }, { once: true });
  });
  grip.addEventListener("keydown", (e) => {
    const step = { ArrowLeft: 20, ArrowRight: -20 }[e.key];
    if (!step) return;
    e.preventDefault();
    set(A.width + step); persist();
  });
}

export const chatLabel = (c) => c.doc_name ? basename(c.doc_name) : "No PDF";
