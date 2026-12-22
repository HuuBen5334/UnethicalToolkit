// AI Assistant: a collapsible sidebar on the right where you chat with the local model
// (Ollama) about the PDF in the active tab. Chats are saved by the server (/api/chats).
import { $, h, api, esc, basename } from "/static/js/util.js";

const LS = "pdfe.assistant";
const saved = (() => { try { return JSON.parse(localStorage.getItem(LS) || "{}"); } catch { return {}; } })();
const persist = () => { try { localStorage.setItem(LS, JSON.stringify({ open: A.open, width: A.width })); } catch {} };

const A = {
  host: null,                 // { activeTab(), openPaths(paths), onChatsChanged() }
  open: !!saved.open,
  width: Math.min(Math.max(saved.width || 360, 280), 720),
  chat: null,                 // { id, title, messages: [{role, content, sources}] (null: not loaded), abort (while answering) }
  chatFor: new Map(),         // doc id -> its chat ("" = no PDF)
  shownFor: undefined,        // doc id the sidebar is showing (null = no PDF)
  status: null,
  poll: null,
  started: false,
};

export function initAssistant(host) {
  A.host = host;
  const side = $("assistant");
  side.style.width = A.width + "px";
  side.innerHTML = `
    <div class="as-resize" title="Drag to resize"></div>
    <div class="as-head">
      <span class="as-title">AI Assistant</span>
      <span class="as-model" id="asModel"></span>
      <span class="spacer"></span>
      <button class="ghost small" id="asNew" title="New chat">New chat</button>
      <button class="ghost" id="asCollapse" title="Hide (⌘J)">»</button>
    </div>
    <div class="as-about" id="asAbout"></div>
    <div class="as-banner" id="asBanner" hidden></div>
    <div class="as-log" id="asLog"></div>
    <form class="as-input" id="asForm">
      <textarea id="asText" rows="1" placeholder="Ask about this PDF…"></textarea>
      <button type="submit" class="primary" id="asSend">Send</button>
    </form>`;
  $("asCollapse").onclick = () => toggleAssistant(false);
  $("asNew").onclick = () => newChat();
  $("asForm").onsubmit = (e) => { e.preventDefault(); A.chat?.abort ? stop() : send(); };
  const ta = $("asText");
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); send(); }
  });
  ta.addEventListener("input", () => autosize(ta));
  wireResize(side.querySelector(".as-resize"), side);
  render();
}

export const assistantOpen = () => A.open;

export function toggleAssistant(on = !A.open) {
  A.open = on;
  persist();
  render();
  if (on) {
    startModel();
    docChanged();
    setTimeout(() => $("asText").focus(), 0);
  } else stopPolling();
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
  try { A.status = await api("/api/assistant/status"); } catch { A.status = null; }
  renderStatus();
  const ready = A.status?.chat_ready;
  if (A.open && !ready) A.poll = setTimeout(refreshStatus, 1500);
}
function renderStatus() {
  const s = A.status, b = $("asBanner"), m = $("asModel");
  m.textContent = s?.chat_model || "";
  m.className = "as-model" + (s?.chat_ready ? " ok" : "");
  let html = "";
  if (!s) html = "Checking the local model…";
  else if (s.chat_ready) html = "";
  else if (s.pull) {
    const pct = s.pull.total ? Math.round((100 * s.pull.completed) / s.pull.total) : 0;
    html = `Downloading ${esc(s.pull.model)} (first use only)… ${pct}%<div class="as-bar"><i style="width:${pct}%"></i></div>`;
  } else if (s.pull_error) html = `${esc(s.pull_error)} <a data-retry>Retry</a>`;
  else if (["downloading", "verifying", "installing"].includes(s.install?.state)) {
    const i = s.install, pct = i.total ? Math.round((100 * i.done) / i.total) : 0;
    html = i.state === "verifying" ? "Checking Ollama's download…" : i.state === "installing" ? "Installing Ollama…" :
      `Downloading Ollama (one time)… ${pct}%<div class="as-bar"><i style="width:${pct}%"></i></div>`;
  } else if (!s.installed && !s.running && s.can_install) {
    html = `The assistant runs on Ollama (free), which isn't installed. <a data-install>Install Ollama</a> · <a data-dl>Download it yourself</a> · <a data-retry>Retry</a>` +
      (s.install?.state === "error" ? `<div>${esc(s.install.error)}</div>` : "");
  } else if (s.state === "missing" || (!s.installed && !s.running)) {
    html = `The assistant runs on Ollama, which isn't installed. <a data-dl>Download Ollama</a> · <a data-retry>Retry</a>`;
  } else if (s.state === "error") html = `${esc(s.error || "Ollama didn't start.")} <a data-retry>Retry</a>`;
  else if (s.state === "starting" || s.state === "checking") html = "Starting Ollama…";
  else html = `Getting the model ready… <a data-retry>Retry</a>`;
  b.hidden = !html;
  if (b.dataset.html === html) return;   // unchanged: keep the links (a redraw can eat a click)
  b.dataset.html = html;
  b.innerHTML = html;
  b.querySelector("[data-retry]")?.addEventListener("click", async () => { try { await api("/api/assistant/start", {}); } catch {} refreshStatus(); });
  b.querySelector("[data-install]")?.addEventListener("click", async () => {
    try { await api("/api/assistant/install-ollama", {}); } catch {} refreshStatus();
  });
  b.querySelector("[data-dl]")?.addEventListener("click", () => {
    window.open(s.download_url || "https://ollama.com/download", "_blank");   // Workbench opens it in the browser
  });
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
  } catch {
    if (A.chatFor.get(key) === chat) A.chatFor.delete(key);
    if (A.chat === chat) A.chat = null;
  }
  if (A.chat === chat || !A.chat) renderLog();
}

async function send() {
  const ta = $("asText"), q = ta.value.trim();
  if (!q || A.chat?.abort || (A.chat && !A.chat.messages)) return;
  const t = A.host.activeTab();
  const key = t ? t.doc.id : "";
  if (!A.chat) A.chatFor.set(key, A.chat = { id: null, title: q, messages: [] });
  const chat = A.chat;
  chat.messages.push({ role: "user", content: q });
  const reply = { role: "assistant", content: "", sources: [], pending: true };
  chat.messages.push(reply);
  ta.value = ""; autosize(ta);
  renderLog();
  chat.abort = new AbortController();
  renderInput();
  try {
    const r = await fetch("/api/assistant/ask", {
      method: "POST", headers: { "Content-Type": "application/json" }, signal: chat.abort.signal,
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
    if (e.name !== "AbortError") reply.error = e.message || String(e);
  } finally {
    reply.pending = false;
    chat.abort = null;
    if (!reply.content && reply.error && !chat.id && A.chat === chat) {
      // Nothing was saved: keep the question in the box to try again.
      chat.messages.splice(-2, 2);
      ta.value = q; autosize(ta);
      reply.error && flash(reply.error);
    }
    if (A.chat === chat) renderLog();
    renderInput();
    A.host.onChatsChanged?.();
  }
}
function stop() { A.chat?.abort?.abort(); }

// ---- rendering ------------------------------------------------------------------------------
function render() {
  $("assistant").hidden = !A.open;
  document.querySelector('[data-cmd="assistant"]')?.classList.toggle("on", A.open);
  renderAbout();
  renderInput();
}
function renderAbout() {
  const t = A.host?.activeTab();
  $("asAbout").innerHTML = t ? `About <b title="${esc(t.doc.path || t.doc.name)}">${esc(t.doc.name)}</b>`
    : "No PDF open: general questions. Open a PDF to ask about it.";
  $("asText").placeholder = t ? `Ask about ${t.doc.name}…` : "Ask anything…";
}
function renderInput() {
  const b = $("asSend");
  b.textContent = A.chat?.abort ? "Stop" : "Send";
  b.classList.toggle("primary", !A.chat?.abort);
}
function renderLog() {
  const log = $("asLog");
  const msgs = A.chat?.messages || [];
  if (!msgs.length) {
    const t = A.host?.activeTab();
    log.innerHTML = `<div class="as-empty">${t
      ? `Ask a question about <b>${esc(t.doc.name)}</b>: summarize it, find a clause, explain a table…<br><span>Answers cite pages like [1]; click one to jump there.</span>`
      : "Ask the local model anything. Nothing leaves this computer."}</div>`;
    return;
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
  if (m.role === "user") return h("div.as-msg.user", m.content);
  const el = h("div.as-msg.bot");
  el.innerHTML = md(m.content || "") + (m.pending && !m.content ? `<span class="as-dots"><i></i><i></i><i></i></span>` : "");
  const pages = new Map((m.sources || []).map((s) => [String(s.n), s]));
  for (const a of el.querySelectorAll("a.cite")) {
    const s = pages.get(a.dataset.n);
    if (!s) { a.replaceWith(document.createTextNode(`[${a.dataset.n}]`)); continue; }
    a.title = `Page ${s.page}: ${s.snippet}`;
    a.textContent = `p.${s.page}`;
    a.onclick = () => A.host.activeTab()?.viewer.goToPage(s.page);
  }
  if (m.error) el.append(h("div.as-err", m.error));
  return el;
}
function flash(text) { const b = $("asBanner"); b.hidden = false; b.textContent = text; setTimeout(renderStatus, 6000); }

/** Small, safe Markdown: escape first, then bold/italic/code/lists/paragraphs and [n] citations. */
function md(src) {
  let s = esc(src);
  s = s.replace(/```([\s\S]*?)```/g, (_, c) => `<pre>${c.replace(/^\n/, "")}</pre>`);
  s = s.replace(/`([^`\n]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*\n]+)\*\*/g, "<b>$1</b>").replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<i>$2</i>");
  s = s.replace(/\[(\d{1,2})\]/g, '<a class="cite" data-n="$1">[$1]</a>');
  const out = [];
  let list = null;
  for (const line of s.split("\n")) {
    const li = line.match(/^\s*(?:[-*•]|\d+[.)])\s+(.*)/);
    if (li) { if (!list) { list = []; } list.push(`<li>${li[1]}</li>`); continue; }
    if (list) { out.push(`<ul>${list.join("")}</ul>`); list = null; }
    const hd = line.match(/^#{1,4}\s+(.*)/);
    if (hd) out.push(`<p><b>${hd[1]}</b></p>`);
    else if (line.trim()) out.push(`<p>${line}</p>`);
  }
  if (list) out.push(`<ul>${list.join("")}</ul>`);
  return out.join("");
}

function autosize(ta) { ta.style.height = "auto"; ta.style.height = Math.min(ta.scrollHeight, 160) + "px"; }

function wireResize(grip, side) {
  grip.addEventListener("mousedown", (e) => {
    e.preventDefault();
    const x0 = e.clientX, w0 = side.offsetWidth;
    document.body.classList.add("resizing");
    const move = (ev) => { A.width = Math.min(Math.max(w0 + (x0 - ev.clientX), 280), 720); side.style.width = A.width + "px"; };
    const up = () => { document.removeEventListener("mousemove", move); document.removeEventListener("mouseup", up); document.body.classList.remove("resizing"); persist(); };
    document.addEventListener("mousemove", move);
    document.addEventListener("mouseup", up);
  });
}

export const chatLabel = (c) => c.doc_name ? basename(c.doc_name) : "No PDF";
