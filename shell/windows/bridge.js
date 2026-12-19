// window.workbench for Windows (WebView2). Same API as the Mac shell (version 1).
// Injected before the page's own scripts; Workbench replaces __WB_ORIGIN__ and
// __WB_FILE_DROPS__. Only the tool's own origin, in the top frame, gets it.
(() => {
  const ORIGIN = __WB_ORIGIN__;
  const FILE_DROPS = __WB_FILE_DROPS__;
  if (window.top !== window || window.workbench) return;
  const want = new URL(ORIGIN);
  const local = (h) => h === "localhost" || h === "127.0.0.1";
  if (location.protocol !== want.protocol || location.port !== want.port ||
      !(location.hostname === want.hostname || (local(location.hostname) && local(want.hostname)))) return;
  const wv = window.chrome && window.chrome.webview;
  if (!wv) return;

  // Replies are addressed to this document only.
  const doc = Math.random().toString(36).slice(2) + Date.now().toString(36);
  let seq = 0;
  const pending = new Map();
  wv.addEventListener("message", (ev) => {
    const m = ev.data;
    if (!m || typeof m !== "object" || m.__wb !== doc || !pending.has(m.id)) return;
    const p = pending.get(m.id);
    pending.delete(m.id);
    if (m.ok) p.resolve(m.value === undefined ? null : m.value);
    else p.reject(new Error(m.error || "Workbench: failed."));
  });
  const send = (m) => wv.postMessage(Object.assign({}, m, { __wb: doc, id: 0 }));
  const post = (m) => new Promise((resolve, reject) => {
    const id = ++seq;
    pending.set(id, { resolve, reject });
    try { wv.postMessage(Object.assign({}, m, { __wb: doc, id })); }
    catch (e) { pending.delete(id); reject(e); }
  });

  const str = (v) => (v == null ? "" : String(v));
  const list = (v) => (Array.isArray(v) ? v.map(String) : []);
  const callbacks = { openFiles: [], close: [], drag: [] };
  const listen = (what, cb) => {
    if (typeof cb !== "function") throw new TypeError("workbench: the callback must be a function");
    callbacks[what].push(cb);
    if (what !== "drag" && callbacks[what].length === 1) post({ cmd: "listen", what }).catch(() => {});
  };
  const report = (e) => setTimeout(() => { throw e; });
  const fireDrag = (state) => {
    for (const cb of callbacks.drag) { try { cb(state); } catch (e) { report(e); } }
  };
  const wb = {
    version: 1,
    openFiles: (o) => { o = o || {}; return post({ cmd: "openFiles", types: list(o.types), multiple: !!o.multiple, title: str(o.title) }); },
    chooseFolder: (o) => { o = o || {}; return post({ cmd: "chooseFolder", title: str(o.title) }); },
    saveFile: (o) => { o = o || {}; return post({ cmd: "saveFile", suggestedName: str(o.suggestedName), types: list(o.types), directory: str(o.directory) }); },
    reveal: (path) => post({ cmd: "reveal", path: str(path) }).then(() => {}),
    printPDF: (path) => post({ cmd: "printPDF", path: str(path) }).then(() => {}),
    setDirty: (dirty) => { post({ cmd: "setDirty", dirty: !!dirty }).catch(() => {}); },
    onOpenFiles: (cb) => listen("openFiles", cb),
    onCloseRequest: (cb) => listen("close", cb),
    onDrag: (cb) => listen("drag", cb),
  };
  // Called by Workbench; not part of the API.
  const internal = {
    __deliverOpenFiles(paths) {
      if (!callbacks.openFiles.length) return false;
      for (const cb of callbacks.openFiles) { try { cb(paths.slice()); } catch (e) { report(e); } }
      return true;
    },
    __drag(state) { fireDrag(state); },
    async __closeRequest(token) {
      let handled = false;
      try { for (const cb of callbacks.close) { if (await cb()) { handled = true; break; } } }
      catch (e) { report(e); }
      send({ cmd: "closeResult", token, handled });
    },
  };
  for (const [k, v] of Object.entries(internal)) Object.defineProperty(wb, k, { value: v });
  Object.defineProperty(window, "workbench", { value: Object.freeze(wb), enumerable: true, configurable: true, writable: false });

  // "fileDrops": Workbench takes file drags from Explorer itself. The page gets real
  // paths through onOpenFiles, and HTML5 drag events don't reach it for them (text,
  // link and in-page drags still do).
  if (!FILE_DROPS || typeof wv.postMessageWithAdditionalObjects !== "function") return;
  let inPage = false;   // a drag that started in this page
  let inside = false, depth = 0, timer = 0;
  const isFileDrag = (e) => !inPage && !!e.dataTransfer &&
    Array.prototype.indexOf.call(e.dataTransfer.types || [], "Files") >= 0;
  const leave = () => {
    clearTimeout(timer);
    depth = 0;
    if (inside) { inside = false; fireDrag("leave"); }
  };
  const keep = () => {   // a drag cancelled outside the window sends no dragleave
    clearTimeout(timer);
    timer = setTimeout(leave, 400);
    if (!inside) { inside = true; fireDrag("enter"); }
  };
  const take = (e) => {
    e.preventDefault();
    e.stopImmediatePropagation();
    e.dataTransfer.dropEffect = "copy";
  };
  window.addEventListener("dragstart", () => { inPage = true; }, true);
  window.addEventListener("dragend", () => { inPage = false; }, true);
  window.addEventListener("dragenter", (e) => { if (isFileDrag(e)) { take(e); depth++; keep(); } }, true);
  window.addEventListener("dragover", (e) => { if (isFileDrag(e)) { take(e); keep(); } }, true);
  window.addEventListener("dragleave", (e) => {
    if (!isFileDrag(e)) return;
    e.stopImmediatePropagation();
    if (--depth <= 0) leave();
  }, true);
  window.addEventListener("drop", (e) => {
    if (!isFileDrag(e)) return;
    take(e);
    leave();
    const files = e.dataTransfer.files;
    if (files && files.length) {
      try { wv.postMessageWithAdditionalObjects({ cmd: "drop", __wb: doc, id: 0 }, files); } catch (err) { report(err); }
    }
  }, true);
})();
