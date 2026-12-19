// Right-hand options panel and tiny form builders used by tools.
import { $, h, parseRanges, describePages } from "./util.js";

let current = null; // {onClose}

export const panel = {
  get isOpen() { return !!current; },
  /** open({title, body: Node[], buttons: [{label, primary?, danger?, onclick, id?}], onClose?, key?}) */
  open({ title, body = [], buttons = [], onClose, key }) {
    this.close();
    current = { onClose, key };
    $("panelTitle").textContent = title;
    $("panelBody").replaceChildren(...body.flat().filter(Boolean).map((x) => (x.el ? x.el : x)));
    const foot = $("panelFoot");
    foot.replaceChildren(...buttons.map((b) => {
      const btn = h("button", { class: [b.primary && "primary", b.danger && "danger"].filter(Boolean).join(" "), onclick: b.onclick, title: b.title }, b.label);
      if (b.ref) b.ref.btn = btn;
      return btn;
    }));
    $("panel").hidden = false;
    setTimeout(() => [...$("panelBody").querySelectorAll("input:not([type=radio]):not([type=checkbox]), textarea, select")].find((e) => !e.closest(".radios"))?.focus(), 0);
  },
  close() {
    if (!current) return;
    const c = current;
    current = null;
    $("panel").hidden = true;
    $("panelBody").replaceChildren();
    $("panelFoot").replaceChildren();
    c.onClose?.();
  },
  get key() { return current?.key; },
};
$("panelClose").addEventListener("click", () => panel.close());

// ---- fields: each returns {el, get()} ---------------------------------------
const lab = (t) => h("label", t);

export const F = {
  text(label, value = "", attrs = {}) {
    const i = h("input", { type: "text", value, ...attrs });
    return { el: h("div.fld", lab(label), i), input: i, get: () => i.value };
  },
  password(label, value = "") {
    const i = h("input", { type: "password", value, autocomplete: "new-password" });
    return { el: h("div.fld", lab(label), i), input: i, get: () => i.value };
  },
  area(label, value = "", rows = 3) {
    const i = h("textarea", { rows: String(rows) });
    i.value = value;
    return { el: h("div.fld", lab(label), i), input: i, get: () => i.value };
  },
  num(label, value, { min, max, step = 1 } = {}) {
    const i = h("input", { type: "number", value: String(value), min, max, step });
    return {
      el: h("div.fld", lab(label), i), input: i,
      get: () => {
        const v = parseFloat(i.value);
        if (Number.isNaN(v)) throw new Error(`${label}: enter a number`);
        if (min !== undefined && v < +min) throw new Error(`${label}: at least ${min}`);
        if (max !== undefined && v > +max) throw new Error(`${label}: at most ${max}`);
        return v;
      },
    };
  },
  select(label, options, value) {
    const s = h("select", options.map(([v, t]) => h("option", { value: String(v), selected: String(v) === String(value) }, t)));
    return { el: h("div.fld", lab(label), s), input: s, get: () => s.value };
  },
  check(label, checked = false) {
    const c = h("input", { type: "checkbox", checked });
    return { el: h("label.chk", c, label), input: c, get: () => c.checked };
  },
  color(label, value = "#000000") {
    const c = h("input", { type: "color", value });
    return { el: h("div.fld.inline", c, lab(label)), input: c, get: () => c.value };
  },
  radios(label, options, value) {
    const name = "r" + Math.random().toString(36).slice(2);
    const inputs = options.map(([v, t]) => h("input", { type: "radio", name, value: String(v), checked: String(v) === String(value) }));
    const el = h("div.fld", label ? h("div.lab", label) : null, h("div.radios", options.map(([, t], i) => h("label", inputs[i], t))));
    return { el, inputs, get: () => inputs.find((i) => i.checked)?.value ?? null, onChange(fn) { inputs.forEach((i) => i.addEventListener("change", fn)); } };
  },
  row(...fields) { return { el: h("div.row", fields.map((f) => f.el)) }; },
  note(text) { return { el: h("div.note", text) }; },
  warn(text) { return { el: h("div.warn", text) }; },
  hr() { return { el: h("div.hr") }; },
  result() { const el = h("div.result", { hidden: true }); return { el, set(content) { el.hidden = !content; el.replaceChildren(...[].concat(content || [])); } }; },

  /**
   * Page chooser: All / Current / Selected (organize) / Range.
   * get() → null for all pages, else sorted 1-based page numbers. Throws on a bad range.
   */
  pages(ctx, def = "all", label = "Pages") {
    const count = ctx.doc().page_count, cur = ctx.current(), sel = ctx.selection();
    const opts = [["all", `All pages (${count})`], ["current", `Current page (${cur})`]];
    if (sel?.length) opts.push(["selection", `Selected pages (${describePages(sel)})`]);
    opts.push(["range", "Pages:"]);
    if (def === "selection" && !sel?.length) def = "current";
    const r = F.radios(label, opts, def);
    const rangeInput = h("input", { type: "text", placeholder: "e.g. 1-3, 7, 10-", value: def === "range" ? "" : "" });
    r.inputs.at(-1).parentElement.append(rangeInput);
    rangeInput.addEventListener("input", () => { r.inputs.at(-1).checked = true; });
    return {
      el: r.el,
      get() {
        switch (r.get()) {
          case "all": return null;
          case "current": return [ctx.current()];
          case "selection": return ctx.selection() || [ctx.current()];
          default: return parseRanges(rangeInput.value, ctx.doc().page_count);
        }
      },
      /** Same as get() but always a list. */
      list() { return this.get() || Array.from({ length: ctx.doc().page_count }, (_, i) => i + 1); },
    };
  },
};

/** Read several fields at once: {key: field} → {key: value}. Throws the first validation error. */
export function values(fields) {
  const out = {};
  for (const [k, f] of Object.entries(fields)) out[k] = f.get();
  return out;
}
