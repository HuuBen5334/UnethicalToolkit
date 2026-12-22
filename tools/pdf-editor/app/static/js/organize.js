// Organize view: thumbnail grid with multi-select, drag-to-reorder and page actions.
import { h, describePages, debounce, modKey } from "./util.js";

export class Organizer {
  /** ctx: { op(name, args, label), action(name), openPage(n), exit() } */
  constructor(root, ctx) {
    this.root = root;
    this.ctx = ctx;
    this.tab = null;
    this.sel = new Set();
    this.anchor = null;
    this.size = +(localStorage.getItem("pdfe.thumbSize") || 160);
    this.dragging = null;
    this.queue = Promise.resolve();

    const b = (label, title, fn, cls = "quiet") => h("button", { title, onclick: fn, class: cls }, label);
    this.countEl = h("span.count", { role: "status" });
    const slider = h("input", { type: "range", min: "80", max: "360", step: "20", value: String(this.size), title: "Thumbnail size", "aria-label": "Thumbnail size" });
    slider.addEventListener("input", debounce(() => { this.size = +slider.value; localStorage.setItem("pdfe.thumbSize", this.size); this.render(true); }, 120));
    this.bar = h("div.org-bar",
      b("Rotate Left", "Rotate selected pages left", () => this.act("rotate", -90)),
      b("Rotate Right", "Rotate selected pages right", () => this.act("rotate", 90)),
      b("Delete", "Delete selected pages (⌫)", () => this.act("delete")),
      b("Duplicate", "Duplicate selected pages", () => this.act("duplicate")),
      b("Insert Blank", "Insert a blank page after the selection", () => this.act("insert_blank")),
      b("Insert File…", "Insert pages from a PDF after the selection", () => ctx.action("insertFile")),
      b("Extract…", "Extract selected pages to a new document", () => ctx.action("extractSelection")),
      this.countEl, h("div.spacer"),
      h("span.size", h("span.note", "Size"), slider),
      b("Done", "Back to the viewer (Esc)", () => ctx.exit(), ""));
    this.grid = h("div.org-grid", { tabindex: "0", role: "listbox", "aria-multiselectable": "true", "aria-label": "Pages",
      title: "Arrows choose a page · Shift adds · Alt+arrows move · Delete removes · Enter opens" });
    root.append(this.bar, this.grid);

    this.io = new IntersectionObserver((entries) => {
      for (const e of entries) if (e.isIntersecting) { this.load(e.target); this.io.unobserve(e.target); }
    }, { root: this.grid, rootMargin: "600px 0px" });

    this.grid.addEventListener("click", (e) => this.onClick(e));
    this.grid.addEventListener("dblclick", (e) => { const c = e.target.closest(".cell"); if (c) ctx.openPage(+c.dataset.page); });
    this.grid.addEventListener("keydown", (e) => this.onKey(e));
    this.grid.addEventListener("dragstart", (e) => this.onDragStart(e));
    this.grid.addEventListener("dragover", (e) => this.onDragOver(e));
    this.grid.addEventListener("drop", (e) => this.onDrop(e));
    this.grid.addEventListener("dragend", () => { this.clearMarks(); this.dragging = null; });
    this.grid.addEventListener("dragleave", (e) => { if (!this.grid.contains(e.relatedTarget)) this.clearMarks(); });
  }

  get visible() { return !this.root.hidden; }
  selection() { return [...this.sel].sort((a, b) => a - b); }

  show(tab) {
    this.tab = tab;
    this.root.hidden = false;
    this.sel = new Set([tab.viewer.currentPage]);
    this.anchor = tab.viewer.currentPage;
    this.render();
    this.grid.focus({ preventScroll: true });
    this.grid.querySelector(".cell.sel")?.scrollIntoView({ block: "center" });
  }
  hide() { this.root.hidden = true; this.tab = null; this.io.disconnect(); this.grid.replaceChildren(); }

  /** Doc changed (new version): rebuild, keep selection (clamped) and scroll. */
  refresh(newSel) {
    if (!this.visible || !this.tab) return;
    const n = this.tab.doc.page_count;
    if (newSel) { this.sel = new Set(newSel); this.anchor = newSel[0]; }
    this.anchor = Math.min(this.anchor || 1, n);
    this.sel = new Set([...this.sel].filter((p) => p >= 1 && p <= n));
    if (!this.sel.size) this.sel.add(this.anchor);
    this.render(true);
  }

  render(keepScroll) {
    const d = this.tab.doc, top = this.grid.scrollTop;
    this.io.disconnect();
    const s = this.size, frag = document.createDocumentFragment();
    d.pages.forEach((pg, i) => {
      const p = i + 1, r = pg.h / pg.w;
      const w = r >= 1 ? s / r : s, hh = r >= 1 ? s : s * r;
      const cell = h("div.cell", { draggable: "true", role: "option", id: `page-${p}`, "aria-label": `Page ${p}`, "data-page": String(p), title: `Page ${p} · ${Math.round(pg.w)}×${Math.round(pg.h)} pt` },
        h("div.pg", { vars: { "--js-w": w + "px", "--js-h": hh + "px" } }, h("img", { alt: "", draggable: "false" })),
        h("div.lbl", String(p)));
      if (this.sel.has(p)) cell.classList.add("sel");
      if (p === this.tab.viewer.currentPage) cell.classList.add("cur");
      frag.append(cell);
    });
    this.grid.replaceChildren(frag);
    for (const c of this.grid.children) this.io.observe(c);
    if (keepScroll) this.grid.scrollTop = top;
    this.updateCount();
  }

  load(cell) {
    const d = this.tab?.doc;
    if (!d) return;
    const dpr = window.devicePixelRatio || 1;
    const w = Math.min(1200, Math.ceil((this.size * dpr) / 60) * 60);
    cell.querySelector("img").src = `/api/docs/${d.id}/thumb/${cell.dataset.page}?w=${w}&v=${d.version}`;
  }

  updateCount() {
    const s = this.selection();
    this.countEl.textContent = `${this.tab.doc.page_count} pages · ${s.length ? `selected: ${describePages(s)}` : "none selected"}`;
    for (const c of this.grid.children) {
      const p = +c.dataset.page, on = this.sel.has(p);
      c.classList.toggle("sel", on);
      c.classList.toggle("at", p === this.anchor);
      c.setAttribute("aria-selected", on);
    }
    if (this.anchor) this.grid.setAttribute("aria-activedescendant", `page-${this.anchor}`);
  }

  onClick(e) {
    const c = e.target.closest(".cell");
    if (!c) return;
    const p = +c.dataset.page;
    if (modKey(e)) { this.sel.has(p) ? this.sel.delete(p) : this.sel.add(p); this.anchor = p; }
    else if (e.shiftKey && this.anchor) {
      const [a, b] = [Math.min(this.anchor, p), Math.max(this.anchor, p)];
      this.sel = new Set(Array.from({ length: b - a + 1 }, (_, i) => a + i));
    } else { this.sel = new Set([p]); this.anchor = p; }
    this.updateCount();
  }

  onKey(e) {
    const n = this.tab?.doc.page_count || 0;
    if ((e.key === "Delete" || e.key === "Backspace") && !modKey(e)) { e.preventDefault(); this.act("delete"); }
    else if (modKey(e) && e.key.toLowerCase() === "a") { e.preventDefault(); this.sel = new Set(Array.from({ length: n }, (_, i) => i + 1)); this.updateCount(); }
    else if (e.key === "Enter") { e.preventDefault(); const s = this.selection(); if (s.length) this.ctx.openPage(s[0]); }
    else if (e.key === " " && this.anchor) {
      e.preventDefault();
      this.sel.has(this.anchor) ? this.sel.delete(this.anchor) : this.sel.add(this.anchor);
      this.updateCount();
    } else if (/^(Arrow(Left|Right|Up|Down)|Home|End)$/.test(e.key)) {
      e.preventDefault();
      const cells = [...this.grid.children], cols = Math.max(1, cells.filter((c) => c.offsetTop === cells[0].offsetTop).length);
      const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -cols, ArrowDown: cols, Home: -n, End: n }[e.key];
      if (e.altKey) {
        this.next(() => {
          const s = this.selection(), end = this.tab.doc.page_count + 1;
          return s.length && this.move(s, step < 0 ? Math.max(1, s[0] + step) : Math.min(end, s.at(-1) + 1 + step));
        });
        return;
      }
      const from = this.anchor || 1, p = Math.max(1, Math.min(n, from + step));
      if (e.shiftKey) this.sel.add(p); else if (!modKey(e)) this.sel = new Set([p]);     // Ctrl/⌘: go there, Space selects
      this.anchor = p;
      this.updateCount();
      this.grid.querySelector(`.cell[data-page="${p}"]`)?.scrollIntoView({ block: "nearest" });
    }
  }

  /** After the change under way, so it works on the page numbers that change leaves. */
  next(fn) {
    const tab = this.tab;
    this.queue = this.queue.then(() => (this.tab === tab ? fn() : null)).catch((e) => this.ctx.msg(e.message, "err"));
  }

  /** Run a page action on the selection. */
  act(kind, angle) { this.next(() => this.run(kind, angle)); }
  async run(kind, angle) {
    const pages = this.selection();
    if (!pages.length) return;
    const n = this.tab.doc.page_count;
    if (kind === "rotate") await this.ctx.op("rotate", { pages, angle }, `Rotating ${pages.length} page(s)…`);
    else if (kind === "delete") {
      if (pages.length >= n) { this.ctx.msg("Can't delete every page", "err"); return; }
      const first = pages[0];
      await this.ctx.op("delete", { pages }, `Deleting ${pages.length} page(s)…`, [Math.min(first, n - pages.length)]);
    } else if (kind === "duplicate") await this.ctx.op("duplicate", { pages }, "Duplicating…");
    else if (kind === "insert_blank") {
      const after = pages.at(-1);
      await this.ctx.op("insert_blank", { after, count: 1 }, "Inserting blank page…", [after + 1]);
    }
  }

  // ---- drag to reorder ---------------------------------------------------------
  onDragStart(e) {
    const c = e.target.closest?.(".cell");
    if (!c) return;
    const p = +c.dataset.page;
    if (!this.sel.has(p)) { this.sel = new Set([p]); this.anchor = p; this.updateCount(); }
    this.dragging = this.selection();
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("application/x-pdfe-pages", this.dragging.join(","));
  }
  target(e) {
    const c = e.target.closest?.(".cell");
    if (!c) return null;
    const r = c.getBoundingClientRect();
    return { cell: c, page: +c.dataset.page, before: e.clientX < r.left + r.width / 2 };
  }
  clearMarks() { for (const c of this.grid.querySelectorAll(".drop-before, .drop-after")) c.classList.remove("drop-before", "drop-after"); }
  onDragOver(e) {
    if (!this.dragging) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    const t = this.target(e);
    this.clearMarks();
    if (t) t.cell.classList.add(t.before ? "drop-before" : "drop-after");
  }
  async onDrop(e) {
    if (!this.dragging) return;
    e.preventDefault();
    const t = this.target(e), moving = this.dragging;
    this.dragging = null;
    this.clearMarks();
    if (t) await this.move(moving, t.before ? t.page : t.page + 1);
  }

  /** Put `moving` before the page now numbered `before` (page count + 1: at the end). */
  async move(moving, before) {
    const n = this.tab.doc.page_count, rest = [];
    for (let p = 1; p <= n; p++) if (!moving.includes(p)) rest.push(p);
    const idx = rest.filter((p) => p < before).length;
    const order = [...rest.slice(0, idx), ...moving, ...rest.slice(idx)];
    if (order.every((p, i) => p === i + 1)) return;
    const newSel = moving.map((_, i) => idx + i + 1);
    await this.ctx.op("reorder", { order }, `Moving ${moving.length} page(s)…`, newSel);
  }
}
