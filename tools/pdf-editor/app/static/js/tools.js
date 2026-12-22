// Tool registry: every menu command and its options panel. Add a tool = add a function here + a menu entry.
import { $, api, h, fmtBytes, basename, stem, parseRanges, describePages, ask, promptText, keyLabel } from "./util.js";
import { panel, F, values } from "./panel.js";
import { rectMode, editTextMode } from "./overlay.js";

export const IMAGE_TYPES = ["png", "jpg", "jpeg", "tif", "tiff", "heic", "bmp", "gif", "webp"];
const target = (ctx) => ctx.selection() || [ctx.current()];
const targetDefault = (ctx) => (ctx.selection()?.length ? "selection" : "current");
const cancelBtn = { label: "Cancel", onclick: () => panel.close() };
const PT = { pt: 1, in: 72, mm: 72 / 25.4 };

/** Wrap an apply handler: show errors, close the panel on success unless keepOpen. */
function apply(ctx, fn, { keepOpen = false } = {}) {
  let running = false;
  return async () => {
    if (running) return;
    running = true;
    try {
      const r = await fn();
      if (!keepOpen && r !== false) panel.close();
    } catch (e) {
      if (e?.message) ctx.msg(e.message, "err");
    } finally { running = false; }
  };
}

/** A list the user puts in order: up, down, remove. `items` is changed in place. */
function orderList(items, { name, title, extra, none }) {
  const list = h("ul.list");
  const render = (key) => {
    const button = (glyph, word, i, on, fn) => h("button.quiet.small", { disabled: !on, title: word, "data-key": `${word} ${i}`, "aria-label": `${word}: ${name(items[i])}`, onclick: fn }, glyph);
    const swap = (i, to, word) => { [items[i], items[to]] = [items[to], items[i]]; render(`${word} ${to}`); };
    list.replaceChildren(...(items.length ? items.map((it, i) => h("li.li", h("span.t.cut", { title: title(it) }, name(it)), extra?.(it),
      button("↑", "Move up", i, i > 0, () => swap(i, i - 1, "Move up")),
      button("↓", "Move down", i, i < items.length - 1, () => swap(i, i + 1, "Move down")),
      button("×", "Remove", i, true, () => { items.splice(i, 1); render(`Remove ${Math.min(i, items.length - 1)}`); }))) : [h("li.none", none)]));
    if (key) ([...list.querySelectorAll("button")].find((b) => b.dataset.key === key && !b.disabled) || list.querySelector("button:not(:disabled)") || $("panelTitle")).focus();
  };
  render();
  return { el: list, render };
}

const ptRect = (r) => `${Math.round(r[2] - r[0])} × ${Math.round(r[3] - r[1])} pt`;

export const TOOLS = {
  // ======================= Pages =======================
  rotateLeft: (ctx) => ctx.op("rotate", { pages: target(ctx), angle: -90 }, "Rotating…").catch(() => {}),
  rotateRight: (ctx) => ctx.op("rotate", { pages: target(ctx), angle: 90 }, "Rotating…").catch(() => {}),
  rotate(ctx) {
    const angle = F.radios("Rotation", [[90, "90° clockwise"], [-90, "90° counter-clockwise"], [180, "180°"]], 90);
    const pages = F.pages(ctx, targetDefault(ctx));
    panel.open({ title: "Rotate Pages", body: [angle, pages], buttons: [cancelBtn,
      { label: "Rotate", primary: true, onclick: apply(ctx, () => ctx.op("rotate", { pages: pages.get(), angle: +angle.get() }, "Rotating…")) }] });
  },
  deletePages(ctx) {
    const pages = F.pages(ctx, targetDefault(ctx));
    panel.open({ title: "Delete Pages", body: [pages, F.note(keyLabel("You can undo this with ⌘Z until you close the document."))], buttons: [cancelBtn,
      { label: "Delete", danger: true, onclick: apply(ctx, () => {
        const p = pages.list();
        if (p.length >= ctx.doc().page_count) throw new Error("Can't delete every page");
        return ctx.op("delete", { pages: p }, `Deleting ${p.length} page(s)…`);
      }) }] });
  },
  duplicate: (ctx) => ctx.op("duplicate", { pages: target(ctx) }, "Duplicating…").catch(() => {}),
  insertBlank(ctx) {
    const n = ctx.doc().page_count;
    const after = F.num("After page (0 = before the first page)", (ctx.selection()?.at(-1)) || ctx.current(), { min: 0, max: n });
    const count = F.num("Number of pages", 1, { min: 1, max: 500 });
    const size = F.select("Page size", [["", "Same as the neighboring page"], ["612x792", "US Letter (8.5 × 11 in)"], ["612x1008", "US Legal (8.5 × 14 in)"],
      ["595x842", "A4 (210 × 297 mm)"], ["842x1191", "A3 (297 × 420 mm)"], ["420x595", "A5 (148 × 210 mm)"], ["792x612", "US Letter landscape"], ["842x595", "A4 landscape"]], "");
    panel.open({ title: "Insert Blank Pages", body: [after, count, size], buttons: [cancelBtn,
      { label: "Insert", primary: true, onclick: apply(ctx, () => {
        const v = values({ after, count, size });
        const args = { after: v.after, count: v.count };
        if (v.size) args.size = v.size.split("x").map(Number);
        return ctx.op("insert_blank", args, "Inserting…");
      }) }] });
  },
  async insertFile(ctx) {
    const [path] = await ctx.pickOpen({ types: ["pdf"], multiple: false, title: "Insert pages from" });
    if (!path) return;
    const n = ctx.doc().page_count;
    const after = F.num("Insert after page (0 = at the start)", (ctx.selection()?.at(-1)) || ctx.current(), { min: 0, max: n });
    const pages = F.text("Pages of the inserted file (blank = all)", "", { placeholder: "e.g. 1-3, 5" });
    panel.open({ title: "Insert from File", body: [F.note(h("span", "File: ", h("b", basename(path)))), after, pages], buttons: [cancelBtn,
      { label: "Insert", primary: true, onclick: apply(ctx, async () => {
        const args = { after: after.get(), path };
        if (pages.get().trim()) args.pages = parseRanges(pages.get(), 1e6);
        for (;;) {
          try { return await ctx.op("insert_file", args, "Inserting pages…", { quiet: true }); }
          catch (e) {
            if (e.code !== "password_required") throw e;
            const pw = await promptText(`“${basename(path)}” is password-protected`, "Enter its password to insert its pages.", { password: true, error: args.password ? "Wrong password." : "" });
            if (pw === null) return false;
            args.password = pw;
          }
        }
      }) }] });
  },
  extract(ctx) {
    const pages = F.pages(ctx, targetDefault(ctx));
    panel.open({ title: "Extract Pages", body: [pages, F.note("The pages are copied into a new, unsaved document in a new tab.")], buttons: [cancelBtn,
      { label: "Extract", primary: true, onclick: apply(ctx, () => ctx.newDoc("Extracting…", (id) => api(`/api/docs/${id}/extract`, { pages: pages.list() }))) }] });
  },
  extractSelection(ctx) {
    const p = target(ctx);
    return ctx.newDoc("Extracting…", (id) => api(`/api/docs/${id}/extract`, { pages: p })).catch(() => {});
  },
  split(ctx) {
    const d = ctx.doc();
    const mode = F.radios("Split", [["every", "Every N pages"], ["ranges", "By page ranges"], ...(d.outline.length ? [["bookmarks", "At top-level bookmarks"]] : [])], "every");
    const every = F.num("Pages per file", 1, { min: 1, max: d.page_count });
    const ranges = F.text("Ranges (one file each)", "", { placeholder: "e.g. 1-3, 4, 5-9" });
    const level = F.num("Bookmark level", 1, { min: 1, max: 9 });
    const sync = () => { const m = mode.get(); every.el.hidden = m !== "every"; ranges.el.hidden = m !== "ranges"; level.el.hidden = m !== "bookmarks"; };
    mode.onChange(sync); sync();
    panel.open({ title: "Split Document", body: [mode, every, ranges, level, F.note("Files are named “<name> - part N.pdf”. You'll choose a folder next.")], buttons: [cancelBtn,
      { label: "Split…", primary: true, onclick: apply(ctx, async () => {
        const m = mode.get();
        let value;
        if (m === "every") value = every.get();
        else if (m === "ranges") { parseRanges(ranges.get(), d.page_count); value = ranges.get().replace(/\s+/g, ""); }
        else value = level.get();
        const dir = await ctx.pickFolder("Choose a folder for the split files");
        if (!dir) return false;
        const r = await ctx.call("Splitting…", () => api(`/api/docs/${d.id}/split`, { mode: m, value, out_dir: dir }));
        ctx.msg(`Split into ${r.files.length} file${r.files.length === 1 ? "" : "s"}`, "ok", r.files[0]);
      }) }] });
  },
  crop(ctx) {
    const method = F.radios("Crop to", [["rect", "The rectangle you draw on a page"], ["margins", "Trim margins"]], "rect");
    const info = F.result();
    const unit = F.select("Unit", [["pt", "points"], ["in", "inches"], ["mm", "mm"]], "pt");
    const m = { top: F.num("Top", 0, { min: 0, step: "any" }), right: F.num("Right", 0, { min: 0, step: "any" }), bottom: F.num("Bottom", 0, { min: 0, step: "any" }), left: F.num("Left", 0, { min: 0, step: "any" }) };
    const marginBox = h("div.fld", F.row(m.top, m.bottom).el, F.row(m.left, m.right).el, unit.el);
    const pages = F.pages(ctx, "all");
    const mode = rectMode({ name: "crop", cls: "crop", multi: false, onEnter: () => panel.focusAction(), onChange: (items) => {
      const it = items.at(-1);
      method.inputs[0].checked = true; sync();
      info.set(it ? `Page ${it.page}: ${ptRect(it.rect)} at (${Math.round(it.rect[0])}, ${Math.round(it.rect[1])})` : "");
    } });
    const sync = () => { marginBox.hidden = method.get() !== "margins"; };
    method.onChange(sync); sync();
    info.set("Drag a rectangle on a page to choose the visible area.");
    ctx.startMode(mode, { label: "Crop", hint: "Drag the area to keep", onExit: () => panel.close() });
    panel.open({ title: "Crop Pages", body: [method, info, marginBox, pages], onClose: () => ctx.stopMode("crop"), buttons: [cancelBtn,
      { label: "Crop", primary: true, onclick: apply(ctx, () => {
        const args = { pages: pages.get() };
        if (method.get() === "rect") {
          const it = mode.items.at(-1);
          if (!it) throw new Error("Drag a rectangle on a page first");
          args.rect = it.rect;
        } else {
          const k = PT[unit.get()], v = values(m);
          args.margins = Object.fromEntries(Object.entries(v).map(([a, b]) => [a, Math.round(b * k * 100) / 100]));
          if (!Object.values(args.margins).some((x) => x > 0)) throw new Error("Enter at least one margin");
        }
        return ctx.op("crop", args, "Cropping…");
      }) }] });
  },

  // ======================= Edit =======================
  editText(ctx) {
    if (ctx.modeName() === "edittext") return ctx.stopMode();
    const t = ctx.tab();
    const mode = editTextMode({
      getText: (p) => ctx.getText(t, p),
      onCommit: (page, line, text) => ctx.opOn(t, "edit_text", { page, bbox: line.bbox, text }, "Editing text…")
        .then((r) => { if (r?.fallback) ctx.msg(`Used ${r.font_used} (original font lacks some characters)`); })
        .catch(() => {}),
    });
    ctx.startMode(mode, { label: "Edit Text", hint: "Click a line, or Tab to it and press Enter · Enter applies · Esc cancels" });
  },
  findReplace(ctx) {
    const find = F.text("Find", ""), repl = F.text("Replace with", "");
    const cs = F.check("Match case"), whole = F.check("Whole words"), regex = F.check("Regular expression");
    const pages = F.pages(ctx, "all"), out = F.result();
    const preview = async () => {
      const q = find.get();
      if (!q) throw new Error("Enter text to find");
      const r = await search(ctx, q, regex.get(), cs.get(), whole.get(), pages.get());
      out.set(r.count ? `${r.count} match${r.count === 1 ? "" : "es"} on page${r.pages.length === 1 ? "" : "s"} ${describePages(r.pages)}` : "No matches");
    };
    panel.open({ title: "Find & Replace Text", body: [find, repl, pages, F.more(cs, whole, regex), out,
      F.note("Replaced text keeps the original font, size and color when the embedded font has the needed characters; otherwise the closest standard font is used.")],
      buttons: [{ label: "Count", onclick: apply(ctx, preview, { keepOpen: true }) },
        { label: "Replace All", primary: true, onclick: apply(ctx, async () => {
          if (!find.get()) throw new Error("Enter text to find");
          const r = await ctx.op("replace_text", { find: find.get(), replace: repl.get(), case: cs.get(), whole: whole.get(), regex: regex.get(), pages: pages.get() }, "Replacing…", { quiet: true });
          out.set(`Replaced ${r.replaced ?? 0}`);
          ctx.msg(`Replaced ${r.replaced ?? 0} occurrence${r.replaced === 1 ? "" : "s"}`, "ok");
        }, { keepOpen: true }) }] });
  },
  addText(ctx) {
    const text = F.area("Text", "", 4);
    const font = F.select("Font", [["helv", "Helvetica"], ["tiro", "Times"], ["cour", "Courier"]], "helv");
    const size = F.num("Size (pt)", 12, { min: 4, max: 400, step: "any" });
    const color = F.color("Color", "#000000");
    const align = F.select("Align", [["left", "Left"], ["center", "Center"], ["right", "Right"]], "left");
    const info = F.result();
    const t = ctx.tab();
    const mode = rectMode({ name: "place", cls: "place", multi: false,
      clickRect: (p) => [p[0], p[1] - 40, p[0] + 220, p[1]],
      onEnter: () => text.input.focus(),
      onChange: (items, byKey) => { const it = items.at(-1); info.set(it ? `Page ${it.page} · box ${ptRect(it.rect)}` : ""); if (!byKey) text.input.focus(); } });
    info.set("Drag a box on the page (or click to place one).");
    ctx.startMode(mode, { label: "Add Text", hint: "Drag a text box on the page", onExit: () => panel.close() });
    panel.open({ title: "Add Text Box", body: [info, text, F.row(font, size), F.row(align, color),
      F.note("Adds permanent page content (not an annotation).")], onClose: () => ctx.stopMode("place"), buttons: [
      { label: "Done", onclick: () => panel.close() },
      { label: "Add Text", primary: true, onclick: apply(ctx, async () => {
        const it = mode.items.at(-1);
        if (!it) throw new Error("Drag a box on the page first");
        if (!text.get().trim()) throw new Error("Type some text");
        await ctx.opOn(t, "add_text", { page: it.page, rect: it.rect, text: text.get(), size: size.get(), color: color.get(), font: font.get(), align: align.get() }, "Adding text…");
        mode.items = []; text.input.value = ""; info.set("Added. Drag another box, or click Done.");
      }, { keepOpen: true }) }] });
  },
  async addImage(ctx) {
    const [path] = await ctx.pickOpen({ types: IMAGE_TYPES, multiple: false, title: "Choose an image" });
    if (!path) return;
    const t = ctx.tab();
    const mode = rectMode({ name: "place", cls: "place",
      clickRect: (p) => [p[0], p[1] - 144, p[0] + 144, p[1]],
      onRect: (page, rect) => {
        if (!rect) return;
        ctx.stopMode();
        ctx.opOn(t, "add_image", { page, rect, path, keep_aspect: true }, "Adding image…").catch(() => {});
      } });
    ctx.startMode(mode, { label: "Add Image", hint: `Drag a box for ${basename(path)} (or click to place it 2 in wide)` });
  },
  watermark(ctx) {
    const kind = F.radios("Watermark", [["text", "Text"], ["image", "Image"]], "text");
    const text = F.text("Text", "CONFIDENTIAL");
    let imagePath = null;
    const imgName = h("span.note", "No image chosen");
    const imgBox = h("div.fld", h("div.lab", "Image"), h("div.row", h("button", { onclick: async () => {
      const [p] = await ctx.pickOpen({ types: IMAGE_TYPES, multiple: false, title: "Choose a watermark image" });
      if (p) { imagePath = p; imgName.textContent = basename(p); }
    } }, "Choose…"), imgName));
    const size = F.num("Font size", 72, { min: 4, max: 600 }), color = F.color("Color", "#888888");
    const opacity = F.num("Opacity %", 20, { min: 1, max: 100 }), rotation = F.num("Rotation °", 45, { min: -360, max: 360 });
    const position = F.select("Position", [["center", "Center"], ["top", "Top"], ["bottom", "Bottom"]], "center");
    const behind = F.check("Behind page content");
    const pages = F.pages(ctx, "all");
    const sync = () => { const im = kind.get() === "image"; text.el.hidden = im; imgBox.hidden = !im; size.el.hidden = im; color.el.hidden = im; };
    kind.onChange(sync); sync();
    panel.open({ title: "Watermark", body: [kind, text, imgBox, F.row(size, color), F.row(opacity, rotation), position, behind, pages], buttons: [cancelBtn,
      { label: "Apply", primary: true, onclick: apply(ctx, () => {
        const a = { pages: pages.get(), opacity: opacity.get() / 100, rotation: rotation.get(), position: position.get(), behind: behind.get() };
        if (kind.get() === "text") {
          if (!text.get().trim()) throw new Error("Enter watermark text");
          Object.assign(a, { text: text.get(), size: size.get(), color: color.get() });
        } else {
          if (!imagePath) throw new Error("Choose an image");
          a.image_path = imagePath;
        }
        return ctx.op("watermark", a, "Adding watermark…");
      }) }] });
  },
  headerFooter(ctx, preset) {
    const slot = (l) => ({ left: F.text(`${l} left`, ""), center: F.text(`${l} center`, ""), right: F.text(`${l} right`, "") });
    const hd = slot("Header"), ft = slot("Footer");
    const presets = {
      none: [], pxofy: [["footer", "center", "Page {page} of {pages}"]], xy: [["footer", "right", "{page} / {pages}"]],
      num: [["footer", "center", "{page}"]], namedate: [["header", "left", "{name}"], ["header", "right", "{date}"]],
      full: [["header", "left", "{name}"], ["footer", "left", "{date}"], ["footer", "right", "Page {page} of {pages}"]],
    };
    const pre = F.select("Preset", [["none", "Custom"], ["pxofy", "Page X of Y (footer center)"], ["xy", "X / Y (footer right)"], ["num", "Page number (footer center)"],
      ["namedate", "File name and date (header)"], ["full", "Name, date and Page X of Y"]], preset || "none");
    const fill = () => {
      for (const s of [hd, ft]) for (const f of Object.values(s)) f.input.value = "";
      for (const [where, pos, txt] of presets[pre.get()] || []) (where === "header" ? hd : ft)[pos].input.value = txt;
    };
    pre.input.addEventListener("change", fill); fill();
    const font = F.select("Font", [["helv", "Helvetica"], ["tiro", "Times"], ["cour", "Courier"]], "helv");
    const size = F.num("Size", 9, { min: 4, max: 72, step: "any" }), color = F.color("Color", "#000000");
    const margin = F.num("Margin (pt)", 24, { min: 0, max: 300 }), start = F.num("First number", 1, { min: 0 });
    const pages = F.pages(ctx, "all");
    panel.open({ title: "Header & Footer", body: [pre, hd.left, hd.center, hd.right, ft.left, ft.center, ft.right,
      F.note("Tokens: {page} {pages} {date} {name}"), F.row(font, size), F.row(margin, start), color, pages], buttons: [cancelBtn,
      { label: "Apply", primary: true, onclick: apply(ctx, () => {
        const get = (s) => ({ left: s.left.get(), center: s.center.get(), right: s.right.get() });
        const a = { size: size.get(), color: color.get(), margin: margin.get(), font: font.get(), pages: pages.get(), start: start.get() };
        const H = get(hd), Ft = get(ft);
        if (Object.values(H).some(Boolean)) a.header = H;
        if (Object.values(Ft).some(Boolean)) a.footer = Ft;
        if (!a.header && !a.footer) throw new Error("Enter header or footer text");
        return ctx.op("header_footer", a, "Adding header & footer…");
      }) }] });
  },
  pageNumbers(ctx) {
    const pos = F.select("Position", [["footer.center", "Bottom center"], ["footer.right", "Bottom right"], ["footer.left", "Bottom left"],
      ["header.center", "Top center"], ["header.right", "Top right"], ["header.left", "Top left"]], "footer.center");
    const fmt = F.select("Format", [["{page}", "1"], ["Page {page}", "Page 1"], ["Page {page} of {pages}", "Page 1 of N"], ["{page} / {pages}", "1 / N"], ["- {page} -", "- 1 -"]], "{page} / {pages}");
    const start = F.num("Start at", 1, { min: 0 }), size = F.num("Size", 9, { min: 4, max: 72, step: "any" });
    const font = F.select("Font", [["helv", "Helvetica"], ["tiro", "Times"], ["cour", "Courier"]], "helv");
    const margin = F.num("Margin (pt)", 24, { min: 0, max: 300 }), color = F.color("Color", "#000000");
    const pages = F.pages(ctx, "all");
    panel.open({ title: "Page Numbers", body: [pos, fmt, F.row(start, size), F.row(font, margin), color, pages], buttons: [cancelBtn,
      { label: "Apply", primary: true, onclick: apply(ctx, () => {
        const [where, slot] = pos.get().split(".");
        const a = { size: size.get(), color: color.get(), margin: margin.get(), font: font.get(), pages: pages.get(), start: start.get() };
        a[where] = { left: "", center: "", right: "", [slot]: fmt.get() };
        return ctx.op("header_footer", a, "Numbering pages…");
      }) }] });
  },
  bates(ctx) {
    const prefix = F.text("Prefix", ""), suffix = F.text("Suffix", "");
    const start = F.num("Start", 1, { min: 0 }), digits = F.num("Digits", 6, { min: 1, max: 12 });
    const pos = F.select("Position", [["bottom-right", "Bottom right"], ["bottom-left", "Bottom left"], ["bottom-center", "Bottom center"], ["top-right", "Top right"], ["top-left", "Top left"]], "bottom-right");
    const size = F.num("Size", 9, { min: 4, max: 72, step: "any" });
    const pages = F.pages(ctx, "all"), out = F.result();
    const prev = () => { try { out.set(`Example: ${prefix.get()}${String(start.get()).padStart(digits.get(), "0")}${suffix.get()}`); } catch {} };
    for (const f of [prefix, suffix, start, digits]) f.input.addEventListener("input", prev);
    prev();
    panel.open({ title: "Bates Numbering", body: [F.row(prefix, suffix), F.row(start, digits), pos, size, pages, out], buttons: [cancelBtn,
      { label: "Apply", primary: true, onclick: apply(ctx, async () => {
        const r = await ctx.op("bates", { prefix: prefix.get(), suffix: suffix.get(), start: start.get(), digits: digits.get(), position: pos.get(), size: size.get(), pages: pages.get() }, "Bates numbering…", { quiet: true });
        ctx.msg(`Bates numbers ${r.first ?? ""} – ${r.last ?? ""}`, "ok");
      }) }] });
  },
  bookmarks(ctx) { bookmarksEditor(ctx); },
  flatten(ctx) {
    const ann = F.check("Annotations (comments, highlights, drawings, stamps)", true), forms = F.check("Form fields", true);
    panel.open({ title: "Flatten", body: [ann, forms, F.note("Burns them into the page content so they can no longer be edited.")], buttons: [cancelBtn,
      { label: "Flatten", primary: true, onclick: apply(ctx, () => {
        if (!ann.get() && !forms.get()) throw new Error("Choose what to flatten");
        return ctx.op("flatten", { annotations: ann.get(), forms: forms.get() }, "Flattening…");
      }) }] });
  },
  removeAnnotations(ctx) {
    const TYPES = ["Highlight", "Underline", "StrikeOut", "Squiggly", "FreeText", "Ink", "Square", "Circle", "Line", "Polygon", "PolyLine", "Stamp", "Text", "Caret", "FileAttachment", "Redact"];
    const which = F.radios("Remove", [["all", "All annotations (keeps links and form fields)"], ["some", "Only these types:"]], "all");
    const checks = TYPES.map((t) => [t, F.check(t === "Text" ? "Text (sticky notes)" : t, true)]);
    const box = h("div.fld.under", checks.map(([, c]) => c.el));
    const sync = () => { box.hidden = which.get() !== "some"; };
    which.onChange(sync); sync();
    panel.open({ title: "Remove Annotations", body: [which, box], buttons: [cancelBtn,
      { label: "Remove", primary: true, onclick: apply(ctx, () => {
        const args = {};
        if (which.get() === "some") {
          args.types = checks.filter(([, c]) => c.get()).map(([t]) => t);
          if (!args.types.length) throw new Error("Choose at least one type");
        }
        return ctx.op("remove_annotations", args, "Removing annotations…");
      }) }] });
  },

  // ======================= Protect =======================
  redact(ctx) {
    if (ctx.modeName() === "redact") return ctx.stopMode();
    const t = ctx.tab();
    const list = h("ul.list"), fill = F.color("Fill color", "#000000");
    const btnRef = {};
    const mode = rectMode({ name: "redact", cls: "redact", multi: true, removable: true, onEnter: () => panel.focusAction(), onChange: () => renderList() });
    const renderList = () => {
      const items = mode.items;
      list.replaceChildren(...(items.length ? items.map((it) => h("li.li",
        h("button.link.t", { title: "Go to this page", onclick: () => ctx.goToPage(it.page) }, `Page ${it.page} · ${ptRect(it.rect)}`),
        h("button.quiet.small", { title: "Remove", "aria-label": `Remove the area on page ${it.page}`, onclick: () => { mode.setItems(ctx.overlay(), mode.items.filter((x) => x !== it)); renderList(); (list.querySelector("button") || $("panelTitle")).focus(); } }, "×")))
        : [h("li.none", "Drag over text, images or drawings on the page to mark areas.")]));
      const b = btnRef.btn;
      if (!b) return;
      if (!items.length && b === document.activeElement) $("panelTitle").focus();
      b.textContent = `Apply ${items.length} Redaction${items.length === 1 ? "" : "s"}`;
      b.disabled = !items.length;
    };
    ctx.startMode(mode, { label: "Redact", hint: "Drag over content to mark it", onExit: () => panel.close() });
    panel.open({ title: "Redact Areas", onClose: () => ctx.stopMode("redact"), body: [
      F.warn(keyLabel("Redaction permanently removes the text, image pixels and vector art under each area. You can undo (⌘Z) until you save. Once saved, the content is gone for good.")),
      { el: list }, F.more(fill)], buttons: [{ label: "Clear", onclick: () => { mode.setItems(ctx.overlay(), []); renderList(); } },
      { label: "Apply Redactions", danger: true, ref: btnRef, onclick: apply(ctx, async () => {
        const n = mode.items.length;
        if (!n) throw new Error("Mark at least one area");
        const areas = mode.items.map(({ page, rect }) => ({ page, rect }));
        await ctx.opOn(t, "redact", { areas, fill: fill.get() }, `Redacting ${n} area(s)…`);
        mode.setItems(ctx.overlay(), []); renderList();
      }, { keepOpen: true }) }] });
    renderList();
  },
  searchRedact(ctx) {
    const q = F.text("Search for", "");
    const regex = F.check("Regular expression"), cs = F.check("Match case"), whole = F.check("Whole words");
    const PRESETS = {
      Email: String.raw`[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}`,
      Phone: String.raw`(?:\+?\d{1,2}[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}`,
      SSN: String.raw`\b\d{3}-\d{2}-\d{4}\b`,
      "Credit card": String.raw`\b(?!(?:\d+\n){2})(?:\d[ -]?){12,18}\d\b`,
      Dates: String.raw`\b(?:\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\d{4}-\d{2}-\d{2}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.? \d{1,2},? \d{4})\b`,
    };
    const pages = F.pages(ctx, "all"), fill = F.color("Fill color", "#000000"), out = F.result(), more = F.more(regex, cs, whole, fill);
    const presetRow = h("div.row", Object.entries(PRESETS).map(([k, v]) => h("button.small", { onclick: () => { q.input.value = v; regex.input.checked = true; cs.input.checked = false; whole.input.checked = false; more.show(); } }, k)));
    const t = ctx.tab();
    const mode = rectMode({ name: "redact", cls: "redact", multi: true });
    mode.draw = false;
    const preview = async () => {
      if (!q.get()) throw new Error("Enter what to search for");
      const r = await search(ctx, q.get(), regex.get(), cs.get(), whole.get(), pages.get(), true);
      out.set(r.count ? `${r.count} match${r.count === 1 ? "" : "es"} on page${r.pages.length === 1 ? "" : "s"} ${describePages(r.pages)} (outlined in red)` : "No matches");
      if (ctx.modeName() !== "redact") ctx.startMode(mode, { label: "Search & Redact", hint: "Preview of matches", onExit: () => {} });
      mode.setItems(ctx.overlay(), r.matches.flatMap((m) => m.rects.map((rect) => ({ page: m.page, rect, cls: "redact preview", preview: true }))));
      if (r.pages.length && !r.pages.includes(ctx.current())) ctx.goToPage(r.pages[0]);
      return r;
    };
    panel.open({ title: "Search & Redact", onClose: () => ctx.stopMode("redact"), body: [q, h("div.fld", h("div.lab", "Presets"), presetRow), pages, more, out,
      F.warn(keyLabel("Redaction permanently removes the matching text (and anything under it). You can undo (⌘Z) until you save.")),
      F.note("Text split over lines is found too, unless a word breaks without a hyphen. Text split over two pages, or inside pictures, is not found: check the preview.")],
      buttons: [{ label: "Preview", onclick: apply(ctx, preview, { keepOpen: true }) },
        { label: "Redact All", danger: true, onclick: apply(ctx, async () => {
          const r = await preview();
          if (!r.count) return false;
          const ok = await ask(`Redact ${r.count} match${r.count === 1 ? "" : "es"}?`, "The matching content is removed permanently once you save.", [{ label: "Cancel", value: false }, { label: "Redact", value: true, danger: true }], false);
          if (!ok) return false;
          const res = await ctx.opOn(t, "redact_search", { query: q.get(), regex: regex.get(), case: cs.get(), whole: whole.get(), pages: pages.get(), fill: fill.get() }, "Redacting…", { quiet: true });
          ctx.msg(`Redacted ${res.redacted ?? r.count} match${(res.redacted ?? r.count) === 1 ? "" : "es"}`, "ok");
          mode.setItems(ctx.overlay(), []);
          out.set(`Redacted ${res.redacted ?? r.count}.`);
        }, { keepOpen: true }) }] });
  },
  security(ctx) {
    const d = ctx.doc();
    const up = F.password("Password to open (optional)"), op = F.password("Permissions password (owner)");
    const allow = { print: F.check("Printing", true), copy: F.check("Copying text and images", true), modify: F.check("Changing the document", true),
      annotate: F.check("Commenting", true), forms: F.check("Filling forms", true) };
    const state = d.security?.on_save
      ? (d.encrypted ? "The original file is password-protected and keeps its protection when you save. Set new passwords here, or remove protection." : "Password protection is set and will be applied when you save.")
      : "This document is not protected.";
    panel.open({ title: "Password & Permissions", body: [F.note(state), up, op, h("div.fld", h("div.lab", "Allow"), Object.values(allow).map((c) => c.el)),
      F.note("AES-256. Applied when you save (the working copy stays unencrypted). Permissions are enforced with the owner password; a random one is used if you leave it blank.")],
      buttons: [{ label: "Remove Protection", onclick: apply(ctx, () => ctx.op("remove_security", {}, "Removing protection…")) }, cancelBtn,
        { label: "Apply", primary: true, onclick: apply(ctx, () => {
          const a = { user_password: up.get(), owner_password: op.get(), allow: values(allow) };
          if (!a.user_password && !a.owner_password && Object.values(a.allow).every(Boolean)) throw new Error("Enter a password or restrict a permission");
          return ctx.op("set_security", a, "Setting protection…");
        }) }] });
  },
  removeSecurity: (ctx) => ctx.op("remove_security", {}, "Removing protection…").catch(() => {}),
  sanitize(ctx) {
    const c = { metadata: F.check("Metadata (title, author, …)", true), xmp: F.check("XMP metadata", true), javascript: F.check("JavaScript and actions", true),
      attachments: F.check("Embedded files", true), links: F.check("Links", false), annotations: F.check("Annotations", false) };
    const out = F.result();
    panel.open({ title: "Sanitize Document", body: [F.note("Remove hidden information:"), ...Object.values(c), out], buttons: [cancelBtn,
      { label: "Sanitize", primary: true, onclick: apply(ctx, async () => {
        const r = await ctx.op("sanitize", values(c), "Sanitizing…", { quiet: true });
        const removed = Object.entries(r.removed || {}).filter(([, n]) => n).map(([k, n]) => `${k}: ${n === true ? "yes" : n}`);
        out.set(removed.length ? `Removed — ${removed.join(", ")}` : "Nothing to remove.");
        ctx.msg("Document sanitized", "ok");
      }, { keepOpen: true }) }] });
  },
  metadata(ctx) {
    const m = ctx.doc().metadata || {};
    const f = { title: F.text("Title", m.title || ""), author: F.text("Author", m.author || ""), subject: F.text("Subject", m.subject || ""), keywords: F.text("Keywords", m.keywords || "") };
    panel.open({ title: "Document Properties", body: [...Object.values(f), F.note(`Creator: ${m.creator || "—"} · Producer: ${m.producer || "—"}`)], buttons: [cancelBtn,
      { label: "Apply", primary: true, onclick: apply(ctx, () => ctx.op("metadata", values(f), "Updating metadata…")) }] });
  },

  // ======================= Convert =======================
  merge(ctx) { mergePanel(ctx); },
  async imagesToPdf(ctx) {
    const paths = await ctx.pickOpen({ types: IMAGE_TYPES, multiple: true, title: "Choose images" });
    if (!paths.length) return;
    const items = [...paths];
    const list = orderList(items, { name: basename, title: (p) => p, none: "Add at least one image." });
    const size = F.select("Page size", [["fit", "Fit each image"], ["letter", "US Letter"], ["a4", "A4"]], "fit");
    const margin = F.num("Margin (pt)", 0, { min: 0, max: 200 });
    panel.open({ title: "Images to PDF", body: [list, h("div.row", h("button", { onclick: async () => {
      items.push(...await ctx.pickOpen({ types: IMAGE_TYPES, multiple: true, title: "Add images" })); list.render();
    } }, "Add Images…")), size, margin], buttons: [cancelBtn,
      { label: "Create PDF", primary: true, onclick: apply(ctx, () => {
        if (!items.length) throw new Error("Add at least one image");
        return ctx.newDoc("Converting images…", () => api("/api/convert/images", { paths: items, page_size: size.get(), margin: margin.get() }), { global: true });
      }) }] });
  },
  exportImages(ctx) {
    const d = ctx.doc();
    const fmt = F.radios("Format", [["png", "PNG"], ["jpeg", "JPEG"]], "png");
    const dpi = F.num("Resolution (dpi)", 150, { min: 36, max: 600 }), q = F.num("JPEG quality", 90, { min: 10, max: 100 });
    const pages = F.pages(ctx, "all");
    const sync = () => { q.el.hidden = fmt.get() !== "jpeg"; };
    fmt.onChange(sync); sync();
    panel.open({ title: "Export as Images", body: [fmt, dpi, q, pages, F.note("One image per page. You'll choose a folder next.")], buttons: [cancelBtn,
      { label: "Export…", primary: true, onclick: apply(ctx, async () => {
        const args = { format: fmt.get(), dpi: dpi.get(), quality: q.get(), pages: pages.get() };
        const dir = await ctx.pickFolder("Choose a folder for the images");
        if (!dir) return false;
        args.out_dir = dir;
        const r = await ctx.call("Exporting images…", () => api(`/api/docs/${d.id}/export`, args));
        ctx.msg(`Exported ${r.files.length} image${r.files.length === 1 ? "" : "s"}`, "ok", r.files[0]);
      }) }] });
  },
  exportText(ctx, fmtDefault = "txt") {
    const d = ctx.doc();
    const opts = [["txt", "Plain text (.txt)"], ["md", "Markdown (.md)"]];
    if (ctx.health()?.versions?.docx) opts.push(["docx", "Word (.docx)"]);
    const fmt = F.radios("Format", opts, fmtDefault), pages = F.pages(ctx, "all");
    panel.open({ title: "Export Text", body: [fmt, pages], buttons: [cancelBtn,
      { label: "Export…", primary: true, onclick: apply(ctx, async () => {
        const f = fmt.get(), p = pages.get();
        let out = await ctx.pickSave(`${stem(d.name)}.${f}`, [f]);
        if (!out) return false;
        if (!out.toLowerCase().endsWith("." + f)) out += "." + f;
        const r = await ctx.call("Exporting…", () => api(`/api/docs/${d.id}/export`, { format: f, pages: p, out_path: out }));
        ctx.msg(`Exported ${basename(r.files[0] || out)}`, "ok", r.files[0] || out);
      }) }] });
  },
  async ocr(ctx) {
    // Fresh check, so Tesseract installed while the editor is open is found.
    const hl = await api("/api/health?fresh=1").catch(() => ctx.health()) || {};
    const v = hl.versions || {}, o = hl.ocr || {};
    if (!o.available) {
      const what = (o.missing || ["tesseract"]).map((m) => ({ tesseract: "Tesseract", ghostscript: "Ghostscript" }[m] || m)).join(" and ");
      panel.open({ title: "OCR", body: [F.warn(`OCR needs ${what}, which ${o.missing?.length > 1 ? "aren't" : "isn't"} installed. Everything else works without it.`),
        F.note(o.install || ""), F.note("Then choose OCR again; no restart needed.")], buttons: [{ label: "Close", onclick: () => panel.close() }] });
      return;
    }
    const lang = F.select("Language", [["eng", "English"], ["deu", "German"], ["fra", "French"], ["spa", "Spanish"], ["ita", "Italian"], ["por", "Portuguese"], ["nld", "Dutch"],
      ["vie", "Vietnamese"], ["chi_sim", "Chinese (simplified)"], ["jpn", "Japanese"], ["kor", "Korean"], ["custom", "Other (enter code)…"]], "eng");
    const custom = F.text("Tesseract language code(s)", "", { placeholder: "e.g. eng+deu" });
    lang.input.addEventListener("change", () => { custom.el.hidden = lang.get() !== "custom"; });
    custom.el.hidden = true;
    const mode = F.radios("Pages that already have text", [["skip", "Skip them (fastest)"], ["redo", "Redo OCR on old OCR text"], ["force", "Rasterize and OCR everything"]], "skip");
    const deskew = F.check("Deskew (straighten scans)"), rot = F.check("Auto-rotate pages", true);
    panel.open({ title: "OCR — Make Searchable", body: [lang, custom, mode, deskew, rot, F.note(`OCRmyPDF ${v.ocrmypdf}, Tesseract ${v.tesseract}. Large documents can take several minutes; you can keep working in other tabs.`)],
      buttons: [cancelBtn, { label: "Run OCR", primary: true, onclick: apply(ctx, () => {
        const language = lang.get() === "custom" ? custom.get().trim() : lang.get();
        if (!language) throw new Error("Enter a language code");
        panel.close();
        ctx.op("ocr", { language, mode: mode.get(), deskew: deskew.get(), rotate_pages: rot.get() }, "Running OCR… (this can take a few minutes)", { quiet: true })
          .then((r) => ctx.msg(`OCR finished${r?.pages != null ? `: ${r.pages} page${r.pages === 1 ? "" : "s"}` : ""}`, "ok")).catch(() => {});
      }) }] });
  },
  compress(ctx) {
    const preset = F.radios("Preset", [["lossless", "Lossless — clean up and pack objects"], ["balanced", "Balanced — images to 150 dpi, JPEG quality 80"], ["small", "Smallest — images to 96 dpi, JPEG quality 60"]], "balanced");
    const out = F.result();
    out.set(`Current size: ${fmtBytes(ctx.doc().size_bytes)}`);
    panel.open({ title: "Compress", body: [preset, out], buttons: [cancelBtn,
      { label: "Compress", primary: true, onclick: apply(ctx, async () => {
        const r = await ctx.op("compress", { preset: preset.get() }, "Compressing…", { quiet: true });
        const b = r.before ?? 0, a = r.after ?? 0;
        const pct = b ? Math.round((1 - a / b) * 100) : 0;
        const txt = `${fmtBytes(b)} → ${fmtBytes(a)} (${pct >= 0 ? "−" : "+"}${Math.abs(pct)}%)`;
        out.set(txt);
        ctx.msg(`Compressed: ${txt}`, "ok");
      }, { keepOpen: true }) }] });
  },
};

/** `wrap`: matches may run over line breaks. */
async function search(ctx, q, regex, cs, whole, pages, wrap = false) {
  const d = ctx.doc();
  const r = await api(`/api/docs/${d.id}/search?` + new URLSearchParams({ q, regex: regex ? 1 : 0, case: cs ? 1 : 0, whole: whole ? 1 : 0, wrap: wrap ? 1 : 0 }));
  const keep = pages ? new Set(pages) : null;
  const matches = (r.matches || []).filter((m) => !keep || keep.has(m.page));
  return { count: keep ? matches.length : r.count, matches, pages: [...new Set(matches.map((m) => m.page))].sort((a, b) => a - b) };
}

// ---- Bookmarks editor ---------------------------------------------------------
function bookmarksEditor(ctx) {
  const d = ctx.doc();
  let rows = d.outline.map(([level, title, page]) => ({ level, title, page }));
  let sel = rows.length ? 0 : -1;
  const list = h("ul.list");
  const render = () => {
    list.replaceChildren(...(rows.length ? rows.map((r, i) => {
      const title = h("input", { type: "text", value: r.title, "aria-label": `Bookmark ${i + 1}, level ${r.level}` });
      title.addEventListener("input", () => { r.title = title.value; });
      const page = h("input", { type: "number", value: String(r.page), min: "1", max: String(d.page_count), title: "Page", "aria-label": `Page of ${r.title}` });
      page.addEventListener("change", () => { r.page = Math.max(1, Math.min(d.page_count, parseInt(page.value) || 1)); page.value = r.page; });
      const go = h("button.quiet.small", { title: "Go to page", "aria-label": `Go to page ${r.page}`, onclick: () => ctx.goToPage(r.page) }, "→");
      const li = h("li.li", { vars: { "--js-level": r.level - 1 } }, title, page, go);
      li.addEventListener("focusin", () => { sel = i; mark(); });
      return li;
    }) : [h("li.none", "No bookmarks. Add one for the current page.")]));
    mark();
  };
  const mark = () => [...list.children].forEach((c, i) => c.classList.toggle("sel", i === sel));
  const fix = () => { rows.forEach((r, i) => { r.level = Math.max(1, Math.min(r.level, i === 0 ? 1 : rows[i - 1].level + 1)); }); };
  const act = (fn) => () => { if (sel < 0 || sel >= rows.length) return; fn(rows[sel]); fix(); render(); };
  const add = () => {
    const at = sel >= 0 ? sel + 1 : rows.length;
    rows.splice(at, 0, { level: sel >= 0 ? rows[sel].level : 1, title: `Page ${ctx.current()}`, page: ctx.current() });
    sel = at; fix(); render();
    list.children[sel]?.querySelector("input")?.select();
  };
  const tools = h("div.row",
    h("button.small", { onclick: add, title: "Add a bookmark for the current page after the selected one" }, "+ Current Page"),
    h("button.small", { title: "Move up", "aria-label": "Move up", onclick: act(() => { if (sel > 0) { [rows[sel - 1], rows[sel]] = [rows[sel], rows[sel - 1]]; sel--; } }) }, "↑"),
    h("button.small", { title: "Move down", "aria-label": "Move down", onclick: act(() => { if (sel < rows.length - 1) { [rows[sel + 1], rows[sel]] = [rows[sel], rows[sel + 1]]; sel++; } }) }, "↓"),
    h("button.small", { title: "Outdent", "aria-label": "Outdent", onclick: act((r) => { r.level = Math.max(1, r.level - 1); }) }, "←"),
    h("button.small", { title: "Indent", "aria-label": "Indent", onclick: act((r) => { r.level += 1; }) }, "→"),
    h("button.small", { title: "Delete", onclick: act(() => { rows.splice(sel, 1); sel = Math.min(sel, rows.length - 1); }) }, "Delete"));
  render();
  panel.open({ title: "Bookmarks", body: [tools, { el: list }, F.note("Select a row, then move, indent or delete it. → jumps to the page.")], buttons: [cancelBtn,
    { label: "Apply", primary: true, onclick: apply(ctx, () => {
      fix();
      const outline = rows.filter((r) => r.title.trim()).map((r) => [r.level, r.title.trim(), r.page]);
      return ctx.op("bookmarks", { outline }, "Updating bookmarks…");
    }) }] });
}

// ---- Merge ------------------------------------------------------------------------
function mergePanel(ctx) {
  const items = []; // {doc_id, name} | {path, name, pages}
  const active = ctx.doc();
  if (active) items.push({ doc_id: active.id, name: active.name });
  const list = orderList(items, {
    name: (it) => it.name + (it.doc_id ? " (open)" : ""), title: (it) => it.path || "Open document", none: "Add files or open documents.",
    extra: (it) => {
      if (!it.path) return null;
      const pages = h("input", { type: "text", placeholder: "all pages", value: it.pages || "", title: "Pages to include, e.g. 1-3, 7", "aria-label": `Pages of ${it.name}` });
      pages.addEventListener("input", () => { it.pages = pages.value; });
      return pages;
    },
  });
  const openSel = h("select", { "aria-label": "Add open document" });
  const refreshOpen = () => openSel.replaceChildren(h("option", { value: "" }, "Add open document…"), ...ctx.docs().map((d) => h("option", { value: d.id }, d.name)));
  openSel.addEventListener("change", () => {
    const d = ctx.docs().find((x) => x.id === openSel.value);
    if (d) { items.push({ doc_id: d.id, name: d.name }); list.render(); }
    openSel.value = "";
  });
  refreshOpen();
  panel.open({ title: "Merge PDFs", body: [list, h("div.row", h("button", { onclick: async () => {
    for (const p of await ctx.pickOpen({ types: ["pdf"], multiple: true, title: "Add PDFs to merge" })) items.push({ path: p, name: basename(p), pages: "" });
    list.render();
  } }, "Add Files…"), openSel), F.note("Open documents are merged as they are now, with unsaved changes.")], buttons: [cancelBtn,
    { label: "Merge", primary: true, onclick: apply(ctx, async () => {
      if (items.length < 2) throw new Error("Add at least two documents");
      const body = items.map((it) => it.doc_id ? { doc_id: it.doc_id } : { path: it.path, ...(it.pages?.trim() ? { pages: parseRanges(it.pages, 1e6) } : {}) });
      await ctx.commitDocs(items.filter((i) => i.doc_id).map((i) => i.doc_id));
      return ctx.newDoc("Merging…", () => api("/api/merge", { items: body }), { global: true });
    }) }] });
}

/** Menu definitions: [label, toolName, {needsDoc=true, check(ctx), arg}] or "-".
 *  cmd: a toolbar command instead of a tool; menu: opens that menu; kb: the shortcut shown. */
export const MENUS = {
  more: [      // what the toolbar has no room for
    ["Save As…", "saveAs", { cmd: true, kb: "⇧⌘S" }], ["Print…", "print", { cmd: true, kb: "⌘P" }],
    "-",
    ["Undo", "undo", { cmd: true, kb: "⌘Z" }], ["Redo", "redo", { cmd: true, kb: "⇧⌘Z" }],
    "-",
    ["Pages", "pages", { menu: true }], ["Edit", "edit", { menu: true }], ["Protect", "protect", { menu: true }], ["Convert", "convert", { menu: true }],
  ],
  pages: [
    ["Organize Pages", "organize", { check: (c) => c.organizing() }],
    "-",
    ["Rotate Left", "rotateLeft"], ["Rotate Right", "rotateRight"], ["Rotate Pages…", "rotate"],
    "-",
    ["Delete Pages…", "deletePages"], ["Duplicate Pages", "duplicate"], ["Insert Blank Pages…", "insertBlank"], ["Insert from File…", "insertFile"],
    "-",
    ["Extract Pages…", "extract"], ["Split…", "split"], ["Crop…", "crop"],
  ],
  edit: [
    ["Edit Text", "editText", { check: (c) => c.modeName() === "edittext" }], ["Find & Replace Text…", "findReplace"],
    "-",
    ["Add Text Box", "addText"], ["Add Image…", "addImage"],
    "-",
    ["Watermark…", "watermark"], ["Header & Footer…", "headerFooter"], ["Page Numbers…", "pageNumbers"], ["Bates Numbering…", "bates"],
    "-",
    ["Bookmarks…", "bookmarks"],
    "-",
    ["Flatten Annotations & Forms…", "flatten"], ["Remove Annotations…", "removeAnnotations"],
  ],
  protect: [
    ["Redact Areas", "redact", { check: (c) => c.modeName() === "redact" }], ["Search & Redact…", "searchRedact"],
    "-",
    ["Password & Permissions…", "security", { check: (c) => !!c.doc()?.security?.on_save }], ["Remove Password Protection", "removeSecurity", { enabled: (c) => !!c.doc()?.security?.on_save }],
    "-",
    ["Sanitize Document…", "sanitize"], ["Metadata…", "metadata"],
  ],
  convert: [
    ["Merge PDFs…", "merge", { needsDoc: false }], ["Images to PDF…", "imagesToPdf", { needsDoc: false }],
    "-",
    ["Export as Images…", "exportImages"], ["Export as Text / Markdown / Word…", "exportText"],
    "-",
    ["OCR (Make Searchable)…", "ocr"], ["Compress…", "compress"],
  ],
};
