// One pdf.js viewer (iframe) per open document. Same origin, so we drive PDFViewerApplication directly.
import { h, postBytes } from "./util.js";

const VIEWER = "/static/pdfjs/web/viewer.html";
const SidebarView = { NONE: 0, THUMBS: 1 };

/** Options applied in the iframe's "webviewerloaded" event, before pdf.js reads them. */
function baseOptions(doc) {
  return {
    disablePreferences: true,          // ignore localStorage prefs; we set everything here
    defaultUrl: "",
    disableHistory: true,
    supportsPrinting: false,           // printing/saving/opening belong to the parent app
    supportsDownloading: false,
    enableHWA: true,
    enableSignatureEditor: true,
    enableComment: true,
    enableHighlightFloatingButton: true,
    enableAltText: false,
    enableGuessAltText: false,
    enableAltTextModelDownload: false,
    enableNewAltTextWhenAddingImage: false,
    enableSplitMerge: false,           // page organization is done by the backend (Organize view)
    enableMerge: false,
    externalLinkTarget: 2,             // BLANK: never navigate the app itself away
    sidebarViewOnLoad: doc.page_count > 1 ? SidebarView.THUMBS : SidebarView.NONE,
    pdfBugEnabled: false,
  };
}

export class Viewer {
  /**
   * hooks: { onDirty(v), onPage(v), onEditorState(v), onPagesInit(v), onRendered(v, pageNumber), onGeometry(v), onError(v, msg) }
   */
  constructor(container, doc, hooks) {
    this.doc = doc;
    this.hooks = hooks;
    this.loadedUrl = doc.file_url;
    this.loadedVersion = doc.version;
    this.page = 1;
    this.edState = {};
    this._chain = Promise.resolve();
    this._pagesInit = null;
    this.ready = new Promise((r) => (this._ready = r));
    this.iframe = h("iframe", { src: `${VIEWER}?file=${encodeURIComponent(doc.file_url)}`, title: doc.name });
    this.iframe.__pdfeViewer = this;
    container.append(this.iframe);
  }

  get win() { return this.iframe.contentWindow; }
  get app() { try { return this.win?.PDFViewerApplication || null; } catch { return null; } }
  get pdfViewer() { return this.app?.pdfViewer || null; }
  get eventBus() { return this.app?.eventBus || null; }
  get ui() { return this.pdfViewer?._layerProperties?.annotationEditorUIManager || null; }
  get loaded() { return !!this.app?.pdfDocument; }
  get pageCount() { return this.pdfViewer?.pagesCount || this.doc.page_count; }
  get currentPage() { return this.pdfViewer?.currentPageNumber || this.page || 1; }
  pageView(n) { return this.pdfViewer?.getPageView(n - 1) || null; }

  /** True when pdf.js holds form/annotation changes that are not yet in a backend version. */
  get uncommitted() {
    const a = this.app;
    return !!(a?.pdfDocument && a._annotationStorageModified && a.pdfDocument.annotationStorage.size > 0);
  }
  get canUndoLocal() { return !!(this.edState.hasSomethingToUndo && this.ui); }
  get canRedoLocal() { return !!(this.edState.hasSomethingToRedo && this.ui); }

  /** Called from the parent's "webviewerloaded" listener (synchronously, before pdf.js runs). */
  configure(win) {
    const O = win.PDFViewerApplicationOptions;
    for (const [k, v] of Object.entries(baseOptions(this.doc))) O.set(k, v);
    const app = win.PDFViewerApplication;
    app.initializedPromise.then(() => this._bind(app));
  }

  _bind(app) {
    const eb = app.eventBus;
    eb.on("documentinit", () => this._wrapStorage());
    eb.on("pagesinit", () => {
      this.page = app.pdfViewer.currentPageNumber;
      this._pagesInit?.();
      this._pagesInit = null;
      this._ready();
      this.hooks.onPagesInit?.(this);
      this.hooks.onPage?.(this);
    });
    eb.on("pagechanging", (e) => { this.page = e.pageNumber; this.hooks.onPage?.(this); });
    eb.on("pagerendered", (e) => {
      if (this._freeze && !e.cssTransform) this._unfreezeSoon();
      this.hooks.onRendered?.(this, e.pageNumber);
    });
    eb.on("scalechanging", () => this.hooks.onGeometry?.(this));
    eb.on("rotationchanging", () => this.hooks.onGeometry?.(this));
    const onStates = (e) => {
      this.edState = { ...this.edState, ...e.details };
      this.hooks.onEditorState?.(this);
    };
    eb.on("editingstateschanged", onStates);            // pdf.js 6.x name
    eb.on("annotationeditorstateschanged", onStates);   // older name
    eb.on("documenterror", (e) => { this._ready(); this._pagesInit?.(); this.hooks.onError?.(this, e.message || "Could not display this PDF"); });
  }

  _wrapStorage() {
    const st = this.app?.pdfDocument?.annotationStorage;
    if (!st || st.__pdfe) return;
    st.__pdfe = true;
    const set = st.onSetModified, reset = st.onResetModified;
    st.onSetModified = () => { set?.(); this.hooks.onDirty?.(this); };
    st.onResetModified = () => { reset?.(); this.hooks.onDirty?.(this); };
    this.edState = {};
    this.hooks.onDirty?.(this);
    this.hooks.onEditorState?.(this);
  }

  /** Serialize pdf.js changes (forms + annotation editors) into a full PDF and POST it as a new version. */
  async commit(docId) {
    const a = this.app;
    if (!this.uncommitted) return null;
    this.ui?.endCurrentEditing?.();
    try { await a.pdfScriptingManager?.dispatchWillSave(); } catch {}
    const bytes = await a.pdfDocument.saveDocument();
    try { await a.pdfScriptingManager?.dispatchDidSave(); } catch {}
    const doc = await postBytes(`/api/docs/${docId}/commit`, bytes);
    this.hooks.onDirty?.(this);
    return doc;
  }

  /** Current view so a reload can put it back exactly. */
  captureState() {
    const a = this.app, v = a?.pdfViewer;
    if (!v || !a.pdfDocument) return null;
    try { v.update(); } catch {} // refresh _location now (pdf.js updates it on the next animation frame after a scroll)
    const loc = v._location;
    return {
      bookmark: (loc?.pdfOpenParams || `#page=${v.currentPageNumber}`).replace(/^#/, ""),
      page: v.currentPageNumber,
      rotation: v.pagesRotation,
      scrollMode: v.scrollMode,
      spreadMode: v.spreadMode,
      sidebarView: a.viewsManager ? a.viewsManager.visibleView : SidebarView.NONE,
    };
  }

  /** Show `doc` (a newer version). Keeps page, zoom, scroll, rotation, sidebar, scroll/spread mode. */
  load(doc, { force = false } = {}) {
    this.doc = doc;
    this._chain = this._chain.then(() => this._load(force)).catch((e) => this.hooks.onError?.(this, e.message));
    return this._chain;
  }

  async _load(force) {
    const doc = this.doc;
    if (!force && doc.file_url === this.loadedUrl) return;
    await this.ready;
    const a = this.app;
    if (!a) return;
    const st = this.captureState();
    const O = this.win.PDFViewerApplicationOptions;
    if (st) {
      O.set("sidebarViewOnLoad", st.sidebarView);
      O.set("scrollModeOnLoad", st.scrollMode);
      O.set("spreadModeOnLoad", st.spreadMode);
      a.initialBookmark = clampBookmark(st.bookmark, doc.page_count);
      a.initialRotation = st.rotation;
      if (this.visible) this._freezeFrame();
    }
    a.pdfDocument?.annotationStorage.resetModified();
    this.loadedUrl = doc.file_url;
    this.loadedVersion = doc.version;
    this.edState = {};
    const inited = new Promise((r) => (this._pagesInit = r));
    await a.open({ url: doc.file_url });
    await Promise.race([inited, new Promise((r) => setTimeout(r, 15000))]);
  }

  get visible() { return this.iframe.classList.contains("active") && this.iframe.checkVisibility?.() !== false; }

  // ---- freeze frame: paint the old pages over the viewer while the new version renders ----
  _freezeFrame() {
    this._unfreeze();
    try {
      const d = this.win.document, cont = this.app.appConfig.mainContainer;
      const cr = cont.getBoundingClientRect();
      if (!cr.width || !cr.height) return;
      const f = d.createElement("div");
      Object.assign(f.style, { position: "absolute", left: cont.offsetLeft + "px", top: cont.offsetTop + "px", width: cr.width + "px",
        height: cr.height + "px", overflow: "hidden", zIndex: "50", pointerEvents: "none", background: this.win.getComputedStyle(cont).backgroundColor });
      let n = 0;
      for (const pg of cont.querySelectorAll(".page")) {
        const r = pg.getBoundingClientRect();
        if (r.bottom < cr.top || r.top > cr.bottom || r.right < cr.left || r.left > cr.right) continue;
        const bg = d.createElement("div");
        Object.assign(bg.style, { position: "absolute", left: r.left - cr.left + "px", top: r.top - cr.top + "px", width: r.width + "px", height: r.height + "px" });
        f.append(bg);
        for (const c of pg.querySelectorAll(".canvasWrapper canvas")) {
          const rc = c.getBoundingClientRect();
          if (!rc.width || !c.width) continue;
          const nc = d.createElement("canvas");
          nc.width = c.width; nc.height = c.height;
          try { nc.getContext("2d").drawImage(c, 0, 0); } catch { continue; }
          Object.assign(nc.style, { position: "absolute", left: rc.left - cr.left + "px", top: rc.top - cr.top + "px", width: rc.width + "px", height: rc.height + "px" });
          f.append(nc); n++;
        }
      }
      if (!n) return;
      cont.parentNode.append(f);
      this._freeze = f;
      this._freezeTimer = setTimeout(() => this._unfreeze(), 3000);
    } catch { this._unfreeze(); }
  }
  _unfreezeSoon() {
    clearTimeout(this._freezeSoon);
    this._freezeSoon = setTimeout(() => this._unfreeze(), 60);
  }
  _unfreeze() {
    clearTimeout(this._freezeTimer);
    this._freeze?.remove();
    this._freeze = null;
  }

  show() {
    this.iframe.classList.add("active");
    // Layout may have changed while hidden (window resized): let pdf.js recompute named zooms.
    try { this.win.dispatchEvent(new this.win.Event("resize")); this.pdfViewer?.update(); } catch {}
  }
  hide() { this.iframe.classList.remove("active"); }
  focus() { try { this.app?.appConfig?.mainContainer?.focus({ preventScroll: true }); } catch {} }

  goToPage(n) { if (this.pdfViewer) this.pdfViewer.currentPageNumber = Math.max(1, Math.min(n, this.pageCount)); }
  setEditorMode(mode) { this.eventBus?.dispatch("switchannotationeditormode", { source: null, mode }); }

  destroy() {
    try { this.app?.pdfDocument?.annotationStorage.resetModified(); } catch {}
    this._unfreeze();
    this.iframe.remove();
  }
}

/** Keep "page=N&zoom=…" valid when the new version has fewer pages. */
function clampBookmark(bm, count) {
  return bm.replace(/page=(\d+)/, (_, n) => `page=${Math.min(+n, Math.max(1, count))}`);
}
