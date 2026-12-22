// Right-hand options panel and tiny form builders used by tools.
import { $, h, parseRanges, describePages } from "./util.js";

let current = null; // {onClose, opener}

export const panel = {
  /** Set by the app: called when a panel opens. */
  onOpen: null,
  get isOpen() { return !!current; },
  /** open({title, body: Node[], buttons: [{label, primary?, danger?, onclick, id?}], onClose?, key?}) */
  open({ title, body = [], buttons = [], onClose, key }) {
    const from = document.activeElement;
    const opener = from === document.body || $("panel").contains(from) ? current?.opener : from;
    this.close();
    current = { onClose, key, opener };
    $("panelTitle").textContent = title;
    $("panelBody").replaceChildren(...body.flat().filter(Boolean).map((x) => (x.el ? x.el : x)));
    const foot = $("panelFoot");
    foot.replaceChildren(...buttons.map((b) => {
      const btn = h("button", { class: [b.primary && "primary", b.danger && "danger"].filter(Boolean).join(" "), onclick: b.onclick, title: b.title }, b.label);
      if (b.ref) b.ref.btn = btn;
      return btn;
    }));
    foot.hidden = !buttons.length;
    $("panel").hidden = false;
    $("panelBody").scrollTop = 0;
    this.onOpen?.();
    setTimeout(() => {
      const fields = [...$("panelBody").querySelectorAll("input:not([type=color]):not([type=radio]), textarea, select, input[type=radio]:checked")];
      (fields.find((e) => e.offsetParent && !e.closest("details:not([open])")) || $("panelTitle")).focus();
    }, 0);
  },
  close() {
    if (!current) return;
    const c = current, held = $("panel").contains(document.activeElement);
    current = null;
    $("panel").hidden = true;
    $("panelBody").replaceChildren();
    $("panelFoot").replaceChildren();
    if (held && c.opener?.isConnected) c.opener.focus();
    c.onClose?.();
  },
  /** Move the keyboard to the panel's main button. */
  focusAction() { $("panelFoot").lastElementChild?.focus(); },
  get key() { return current?.key; },
};
$("panelClose").addEventListener("click", () => panel.close());

// ---- fields: each returns {el, get()} ---------------------------------------
let ids = 0;
const label = (text, input) => h("label", { htmlFor: input.id ||= `f${++ids}` }, text);

export const F = {
  text(text, value = "", attrs = {}) {
    const i = h("input", { type: "text", value, ...attrs });
    return { el: h("div.fld", label(text, i), i), input: i, get: () => i.value };
  },
  password(text, value = "") {
    const i = h("input", { type: "password", value, autocomplete: "new-password" });
    return { el: h("div.fld", label(text, i), i), input: i, get: () => i.value };
  },
  area(text, value = "", rows = 3) {
    const i = h("textarea", { rows: String(rows) });
    i.value = value;
    return { el: h("div.fld", label(text, i), i), input: i, get: () => i.value };
  },
  num(text, value, { min, max, step = 1 } = {}) {
    const i = h("input", { type: "number", value: String(value), min, max, step });
    return {
      el: h("div.fld", label(text, i), i), input: i,
      get: () => {
        const v = parseFloat(i.value);
        if (Number.isNaN(v)) throw new Error(`${text}: enter a number`);
        if (min !== undefined && v < +min) throw new Error(`${text}: at least ${min}`);
        if (max !== undefined && v > +max) throw new Error(`${text}: at most ${max}`);
        return v;
      },
    };
  },
  select(text, options, value) {
    const s = h("select", options.map(([v, t]) => h("option", { value: String(v), selected: String(v) === String(value) }, t)));
    return { el: h("div.fld", label(text, s), s), input: s, get: () => s.value };
  },
  check(text, checked = false) {
    const c = h("input", { type: "checkbox", checked });
    return { el: h("label.chk", c, text), input: c, get: () => c.checked };
  },
  color(text, value = "#000000") {
    const c = h("input", { type: "color", value });
    return { el: h("div.fld.inline", c, label(text, c)), input: c, get: () => c.value };
  },
  radios(text, options, value) {
    const name = `r${++ids}`;
    const inputs = options.map(([v]) => h("input", { type: "radio", name, value: String(v), checked: String(v) === String(value) }));
    const el = h("fieldset.fld", h("legend.lab", text), h("div.radios", options.map(([, t], i) => h("label", inputs[i], t))));
    return { el, inputs, get: () => inputs.find((i) => i.checked)?.value ?? null, onChange(fn) { inputs.forEach((i) => i.addEventListener("change", fn)); } };
  },
  row(...fields) { return { el: h("div.row", fields.map((f) => f.el)) }; },
  /** Settings most people leave alone. Open it when something in it was changed for them. */
  more(...fields) {
    const el = h("details", h("summary", "More"), h("div.more", fields.map((f) => f.el)));
    return { el, show() { el.open = true; } };
  },
  note(text) { return { el: h("div.note", text) }; },
  /** What can't be taken back: plain text at full strength. */
  warn(text) { return { el: h("p", text) }; },
  result() { const el = h("div.result", { hidden: true, role: "status" }); return { el, set(content) { el.hidden = !content; el.replaceChildren(...[].concat(content || [])); } }; },

  /**
   * Page chooser: All / Current / Selected (organize) / Range.
   * get() → null for all pages, else sorted 1-based page numbers. Throws on a bad range.
   */
  pages(ctx, def = "all", text = "Pages") {
    const count = ctx.doc().page_count, cur = ctx.current(), sel = ctx.selection();
    const opts = [["all", `All pages (${count})`], ["current", `Current page (${cur})`]];
    if (sel?.length) opts.push(["selection", `Selected pages (${describePages(sel)})`]);
    opts.push(["range", "Pages:"]);
    if (def === "selection" && !sel?.length) def = "current";
    const r = F.radios(text, opts, def);
    const rangeInput = h("input", { type: "text", placeholder: "e.g. 1-3, 7, 10-", "aria-label": "Page numbers" });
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
