// Overlay modes drawn inside the pdf.js iframe, one layer per rendered .page.
// Positions are stored in PDF user space and placed as percentages of the page box,
// so zooming needs no work; rotation and re-render re-place them.

const FINISHED = 3; // pdf.js RenderingStates.FINISHED

export class Overlay {
  constructor(viewer) {
    this.v = viewer;
    this.mode = null;
  }

  get doc() { return this.v.win.document; }

  start(mode) {
    this.stop();
    this.mode = mode;
    const body = this.doc.body;
    body.classList.add("pdfe-mode", `pdfe-mode-${mode.name}`);
    this.v.setEditorMode(0); // leave pdf.js annotation editing while an overlay mode owns the mouse
    mode.attach?.(this);
    this.refreshAll();
  }

  stop() {
    if (!this.mode) return;
    const m = this.mode;
    this.mode = null;
    m.detach?.(this);
    try {
      this.doc.body.classList.remove("pdfe-mode", `pdfe-mode-${m.name}`);
      for (const l of this.doc.querySelectorAll(".pdfe-layer")) l.remove();
    } catch {}
  }

  // ---- hooks from the viewer ------------------------------------------------
  onRendered(page) { if (this.mode) this.renderPage(page); }
  onGeometry() { if (this.mode) { this.mode.onGeometry?.(this); this.refreshAll(); } }
  onPagesInit() { if (this.mode) { this.mode.onReload?.(this); this.refreshAll(); } }

  refreshAll() {
    if (!this.mode || !this.v.pdfViewer) return;
    const n = this.v.pageCount;
    for (let p = 1; p <= n; p++) {
      const pv = this.v.pageView(p);
      if (pv && (pv.renderingState === FINISHED || pv.div.querySelector(":scope > .pdfe-layer"))) this.renderPage(p);
    }
  }
  refresh(page) { if (this.mode) this.renderPage(page); }

  renderPage(page) {
    const layer = this.layer(page);
    if (!layer) return;
    layer.replaceChildren();
    this.mode.render?.(this, page, layer);
  }

  layer(page) {
    const pv = this.v.pageView(page);
    if (!pv?.div) return null;
    let l = pv.div.querySelector(":scope > .pdfe-layer");
    if (!l) {
      l = this.doc.createElement("div");
      l.className = "pdfe-layer";
      l.dataset.page = page;
      l.addEventListener("pointerdown", (e) => this._down(e, +l.dataset.page, l));
      pv.div.append(l);
    }
    return l;
  }

  // ---- geometry -------------------------------------------------------------
  /** PDF rect → {left, top, width, height} in % of the page box. */
  pct(page, rect) {
    const vp = this.v.pageView(page).viewport;
    const [ax, ay] = vp.convertToViewportPoint(rect[0], rect[1]);
    const [bx, by] = vp.convertToViewportPoint(rect[2], rect[3]);
    return {
      left: (Math.min(ax, bx) / vp.width) * 100 + "%", top: (Math.min(ay, by) / vp.height) * 100 + "%",
      width: (Math.abs(bx - ax) / vp.width) * 100 + "%", height: (Math.abs(by - ay) / vp.height) * 100 + "%",
    };
  }
  /** Client point inside `layer` → PDF point. */
  toPdf(page, layer, cx, cy) {
    const r = layer.getBoundingClientRect(), vp = this.v.pageView(page).viewport;
    const fx = Math.max(0, Math.min(1, (cx - r.left) / r.width)), fy = Math.max(0, Math.min(1, (cy - r.top) / r.height));
    return vp.convertToPdfPoint(fx * vp.width, fy * vp.height);
  }
  /** CSS px per PDF point at the current zoom. */
  scale(page) { return this.v.pageView(page)?.viewport.scale || 1; }

  el(tag, cls, style) {
    const e = this.doc.createElement(tag);
    if (cls) e.className = cls;
    if (style) Object.assign(e.style, style);
    return e;
  }
  box(page, rect, cls) { return this.el("div", `pdfe-box ${cls}`, this.pct(page, rect)); }

  // ---- rectangle drawing ------------------------------------------------------
  _down(e, page, layer) {
    const m = this.mode;
    if (!m?.draw || e.button !== 0 || e.target !== layer) return;
    e.preventDefault();
    e.stopPropagation();
    const start = this.toPdf(page, layer, e.clientX, e.clientY);
    const sx = e.clientX, sy = e.clientY;
    const draft = this.el("div", "pdfe-box draft");
    layer.append(draft);
    layer.setPointerCapture(e.pointerId);
    let cur = start;
    const move = (ev) => {
      cur = this.toPdf(page, layer, ev.clientX, ev.clientY);
      Object.assign(draft.style, this.pct(page, norm(start, cur)));
    };
    const up = (ev) => {
      layer.removeEventListener("pointermove", move);
      layer.removeEventListener("pointerup", up);
      layer.removeEventListener("pointercancel", up);
      draft.remove();
      const click = Math.hypot(ev.clientX - sx, ev.clientY - sy) < 4;
      if (ev.type === "pointercancel") return;
      m.onRect?.(this, page, click ? null : norm(start, cur), { click, point: start });
    };
    layer.addEventListener("pointermove", move);
    layer.addEventListener("pointerup", up);
    layer.addEventListener("pointercancel", up);
  }
}

const norm = (a, b) => [Math.min(a[0], b[0]), Math.min(a[1], b[1]), Math.max(a[0], b[0]), Math.max(a[1], b[1])].map((x) => Math.round(x * 100) / 100);

/**
 * Rectangle modes (redact, crop, place text/image).
 * opts: { name, multi, removable, cls, items: [{page, rect, cls?, preview?}], onRect(page, rect, info), onChange(items) }
 */
export function rectMode(opts) {
  const mode = {
    name: opts.name,
    draw: true,
    items: opts.items || [],
    render(ov, page, layer) {
      for (const it of mode.items) {
        if (it.page !== page) continue;
        const b = ov.box(page, it.rect, it.cls || opts.cls);
        if (opts.removable && !it.preview) {
          const x = ov.el("button", "pdfe-x");
          x.textContent = "×";
          x.title = "Remove";
          x.addEventListener("pointerdown", (e) => e.stopPropagation());
          x.addEventListener("click", (e) => {
            e.stopPropagation();
            mode.items = mode.items.filter((i) => i !== it);
            ov.refresh(page);
            opts.onChange?.(mode.items);
          });
          b.append(x);
        }
        layer.append(b);
      }
    },
    onRect(ov, page, rect, info) {
      if (!rect && opts.clickRect) rect = opts.clickRect(info.point);
      if (opts.onRect) return opts.onRect(page, rect, info);
      if (!rect) return;
      const old = mode.items.filter((i) => !i.preview).map((i) => i.page);
      if (!opts.multi) mode.items = mode.items.filter((i) => i.preview);
      mode.items.push({ page, rect });
      for (const p of new Set([...old, page])) ov.refresh(p);
      opts.onChange?.(mode.items);
    },
    setItems(ov, items) {
      const pages = new Set([...mode.items, ...items].map((i) => i.page));
      mode.items = items;
      for (const p of pages) ov.refresh(p);
    },
  };
  return mode;
}

// ---- Edit text (Foxit-like line editing) ----------------------------------------

function cssFont(span) {
  const f = (span?.font || "").replace(/^[A-Z]{6}\+/, "");
  const fam = /courier|mono|consol|menlo|cour/i.test(f) ? "Courier, monospace"
    : /sans|helv|arial|calibri|verdana|segoe|roboto|inter|gothic/i.test(f) ? "Helvetica, Arial, sans-serif"
    : /times|serif|roman|georgia|garamond|cambria|tiro|minion|book/i.test(f) ? "'Times New Roman', Times, serif"
    : "Helvetica, Arial, sans-serif";
  const bold = span?.bold || /bold|black|heavy|semibold/i.test(f);
  const italic = span?.italic || /italic|oblique/i.test(f);
  return { fontFamily: fam, fontWeight: bold ? "700" : "400", fontStyle: italic ? "italic" : "normal" };
}

/**
 * opts: { getText(page) → Promise<{lines}>, onCommit(page, line, text) → Promise }
 */
export function editTextMode(opts) {
  let editing = null; // {page, line, input, done}
  const mode = {
    name: "edittext",
    draw: false,
    render(ov, page, layer) {
      if (editing?.page === page) { layer.append(editing.input); editing.input.focus({ preventScroll: true }); }
      opts.getText(page).then((data) => {
        if (ov.mode !== mode || !layer.isConnected) return;
        const frag = ov.doc.createDocumentFragment();
        for (const line of data.lines || []) {
          if (!line.text?.trim()) continue;
          const el = ov.box(page, line.bbox, "");
          el.className = "pdfe-line";
          el.title = "Click to edit this line";
          if (editing?.page === page && editing.line === line) el.classList.add("busy"), (editing.el = el);
          el.addEventListener("pointerdown", (e) => { e.stopPropagation(); });
          el.addEventListener("click", (e) => { e.stopPropagation(); mode.edit(ov, page, line, el); });
          frag.append(el);
        }
        layer.prepend(frag);
      }).catch(() => {});
    },
    edit(ov, page, line, el) {
      if (editing) mode.finish(true);
      const span = (line.spans || []).find((s) => s.text?.trim()) || line.spans?.[0];
      const size = span?.size || Math.abs(line.bbox[3] - line.bbox[1]) * 0.8;
      const input = ov.el("input", "pdfe-edit");
      input.type = "text";
      input.value = line.text;
      input.spellcheck = false;
      const pos = ov.pct(page, line.bbox);
      Object.assign(input.style, pos, cssFont(span), { color: span?.color || "#000", height: pos.height, minWidth: pos.width, width: "auto" });
      const setSize = () => {
        const s = ov.scale(page);
        input.style.fontSize = size * s + "px";
        input.style.width = Math.max(parseFloat(pos.width) / 100 * ov.layer(page).clientWidth, (input.value.length + 2) * size * s * 0.55) + "px";
      };
      editing = { page, line, input, el, setSize, done: false };
      el.classList.add("busy");
      ov.layer(page).append(input);
      setSize();
      input.addEventListener("input", setSize);
      input.addEventListener("pointerdown", (e) => e.stopPropagation());
      input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") { e.preventDefault(); mode.finish(true); }
        else if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); mode.finish(false); }
      });
      // Click-away commits. A blur caused by pdf.js re-rendering the page (zoom) is not a click-away.
      input.addEventListener("blur", () => setTimeout(() => {
        if (editing?.input !== input || !input.isConnected || ov.doc.activeElement === input) return;
        mode.finish(true);
      }, 0));
      input.focus();
      input.select();
    },
    finish(commit) {
      const e = editing;
      if (!e || e.done) return;
      e.done = true;
      editing = null;
      const text = e.input.value;
      e.input.remove();
      if (commit && text !== e.line.text) {
        opts.onCommit(e.page, e.line, text).finally(() => e.el.classList.remove("busy"));
      } else e.el.classList.remove("busy");
    },
    get isEditing() { return !!editing; },
    /** Commit an open inline edit (queues its op before whatever the caller queues next). */
    flush() { mode.finish(true); },
    onGeometry() { editing?.setSize(); },
    onReload() { if (editing) { editing.done = true; editing.input.remove(); editing = null; } },
    detach() { mode.finish(true); },
  };
  return mode;
}
