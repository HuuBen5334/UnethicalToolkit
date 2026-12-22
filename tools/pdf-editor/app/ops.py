"""Edit operations (POST /api/docs/{id}/op). Each one reads the current version and
writes the next; they run in worker processes (see jobs.py).

To add an op: write `def op_x(doc, args, ctx) -> (result, description)` (PyMuPDF,
"mu") or `def op_x(src, dst, args, ctx) -> (result, description)` (whole file,
"file") and list it in OPS at the bottom.
"""
from __future__ import annotations

import math
import os
import re
import subprocess
import sys
import time
from collections import defaultdict
from datetime import date
from pathlib import Path

import pymupdf

from . import deps, fonts, sysutil, textlayer
from .convert import _insert, info_of
from .coords import crop_box_pdf, rect_to_page
from .errors import ApiError
from .pdfutil import (check_file, doc_info, fast_copy, load_image, normalize_toc, num, open_pdf, page_index,
                      parse_color, parse_pages, plural, save_version, upright)


def run_op(src: str, dst: str, op: str, args: dict, ctx: dict) -> dict:
    fn, kind = OPS[op]
    if kind == "mu":
        doc = pymupdf.open(src)
        result, desc = fn(doc, args, ctx)
        save_version(doc, dst)
        info = doc_info(doc)
        doc.close()
    else:
        result, desc = fn(src, dst, args, ctx)
        info = info_of(dst)
    return {"result": result or {}, "desc": desc, "info": info}


# ---- helpers ---------------------------------------------------------------------------

def _bool(args: dict, key: str, default: bool) -> bool:
    v = args.get(key, default)
    if v is None:
        return default
    if isinstance(v, str):
        return v.lower() in ("1", "true", "yes", "on")
    return bool(v)


def _rect(value, what: str = "rect") -> pymupdf.Rect:
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise ApiError(400, f"“{what}” must be [x0, y0, x1, y1].")
    try:
        r = pymupdf.Rect([float(v) for v in value]).normalize()
    except (TypeError, ValueError):
        raise ApiError(400, f"“{what}” must contain numbers.") from None
    if r.is_empty:
        raise ApiError(400, f"“{what}” is empty.")
    return r


def _text(args: dict, key: str = "text", required: bool = True) -> str:
    v = args.get(key)
    if v is None and not required:
        return ""
    if not isinstance(v, str):
        raise ApiError(400, f"“{key}” must be text.")
    return v


def _angle(d) -> float:
    return math.degrees(math.atan2(-d[1], d[0])) % 360


def _contrast(rgb) -> tuple:
    lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
    return (1, 1, 1) if lum < 0.5 else (0, 0, 0)


def _font_alias(args: dict, default: str = "helv") -> str:
    f = args.get("font") or default
    if f not in fonts.B14:
        raise ApiError(400, "font must be helv, tiro or cour.")
    return f


# ---- pages -------------------------------------------------------------------------------

def op_rotate(doc, a, ctx):
    angle = num(a, "angle", integer=True)
    if angle % 90 or angle % 360 == 0:
        raise ApiError(400, "angle must be 90, 180, 270 or -90.")
    pages = parse_pages(a.get("pages"), doc.page_count)
    for p in pages:
        pg = doc[p]
        pg.set_rotation((pg.rotation + angle) % 360)
    return {}, f"Rotated {plural(len(pages), 'page')}"


def op_delete(doc, a, ctx):
    pages = parse_pages(a.get("pages"), doc.page_count)
    if len(pages) >= doc.page_count:
        raise ApiError(400, "Can't delete every page.", "cannot_delete_all")
    doc.delete_pages(pages)
    return {}, f"Deleted {plural(len(pages), 'page')}"


def op_reorder(doc, a, ctx):
    order = a.get("order")
    n = doc.page_count
    if not isinstance(order, list) or sorted(order) != list(range(1, n + 1)):
        raise ApiError(400, f"“order” must list every page 1-{n} exactly once.")
    doc.select([int(p) - 1 for p in order])
    return {}, "Reordered pages"


def op_move(doc, a, ctx):
    n = doc.page_count
    moving = parse_pages(a.get("pages"), n, keep_order=True)
    to = num(a, "to", lo=1, hi=n + 1, integer=True) - 1
    mset = set(moving)
    rest = [i for i in range(n) if i not in mset]
    k = sum(1 for i in rest if i < to)
    doc.select(rest[:k] + moving + rest[k:])
    return {}, f"Moved {plural(len(moving), 'page')}"


def op_duplicate(doc, a, ctx):
    pages = parse_pages(a.get("pages"), doc.page_count)
    for p in sorted(pages, reverse=True):
        doc.fullcopy_page(p, to=p + 1 if p + 1 < doc.page_count else -1)
    return {}, f"Duplicated {plural(len(pages), 'page')}"


def op_insert_blank(doc, a, ctx):
    n = doc.page_count
    after = num(a, "after", default=n, lo=0, hi=n, integer=True)
    count = num(a, "count", default=1, lo=1, hi=1000, integer=True)
    size = a.get("size")
    if size:
        if not isinstance(size, (list, tuple)) or len(size) != 2:
            raise ApiError(400, "“size” must be [width, height] in points.")
        w, h = num({"w": size[0]}, "w", lo=36, hi=14400), num({"h": size[1]}, "h", lo=36, hi=14400)
    else:
        r = doc[max(after - 1, 0)].rect
        w, h = r.width, r.height
    for i in range(count):
        doc.new_page(pno=-1 if after + i >= doc.page_count else after + i, width=w, height=h)
    return {}, f"Inserted {plural(count, 'blank page')}"


def op_insert_file(doc, a, ctx):
    n = doc.page_count
    after = num(a, "after", default=n, lo=0, hi=n, integer=True)
    path = check_file(a.get("path"), "PDF")
    src, _ = open_pdf(path, a.get("password"))
    sel = parse_pages(a.get("pages"), src.page_count, keep_order=True)
    _insert(doc, src, sel, at=after)
    src.close()
    return {}, f"Inserted {plural(len(sel), 'page')} from {path.name}"


def op_crop(doc, a, ctx):
    pages = parse_pages(a.get("pages"), doc.page_count)
    rect, margins = a.get("rect"), a.get("margins")
    if rect is None and not isinstance(margins, dict):
        raise ApiError(400, "Give “rect” or “margins”.")
    want = _rect(rect) if rect is not None else None
    for p in pages:
        page = doc[p]
        mb = pymupdf.Rect(page.mediabox)
        if want is not None:
            r = pymupdf.Rect(want)
        else:
            r = crop_box_pdf(page)
            m = {k: float(margins.get(k) or 0) for k in ("top", "right", "bottom", "left")}
            rot = page.rotation % 360
            # displayed edge -> (box attribute, sign) for each page rotation
            edges = {0: {"top": ("y1", -1), "right": ("x1", -1), "bottom": ("y0", 1), "left": ("x0", 1)},
                     90: {"top": ("x0", 1), "right": ("y1", -1), "bottom": ("x1", -1), "left": ("y0", 1)},
                     180: {"top": ("y0", 1), "right": ("x0", 1), "bottom": ("y1", -1), "left": ("x1", -1)},
                     270: {"top": ("x1", -1), "right": ("y0", 1), "bottom": ("x0", 1), "left": ("y1", -1)}}[rot]
            for side, (attr, sign) in edges.items():
                setattr(r, attr, getattr(r, attr) + sign * m[side])
        r = r & mb
        if r.is_empty or r.width < 1 or r.height < 1:
            raise ApiError(400, f"Cropping would leave nothing of page {p + 1}.")
        doc.xref_set_key(page.xref, "CropBox", f"[{r.x0:g} {r.y0:g} {r.x1:g} {r.y1:g}]")
    return {}, f"Cropped {plural(len(pages), 'page')}"


# ---- text editing -----------------------------------------------------------------------

def op_edit_text(doc, a, ctx):
    pno = page_index(a, doc)
    page = doc[pno]
    target = rect_to_page(page, _rect(a.get("bbox"), "bbox"))
    text = _text(a).replace("\r", "").replace("\n", " ")
    best, best_score = None, 0.0
    for line, chars in textlayer.char_lines(page.get_textpage(flags=textlayer.FLAGS)):
        lb = pymupdf.Rect(line["bbox"])
        inter = lb & target
        if inter.is_empty or not "".join(c[0] for c in chars).strip():
            continue
        score = inter.get_area() / max((lb | target).get_area(), 1e-6)
        if score > best_score:
            best, best_score = (line, chars), score
    if best is None or best_score < 0.2:
        raise ApiError(400, "No text line found at that position.", "no_text")
    line, chars = best
    visible = [c for c in chars if not c[0].isspace()]
    counts: dict[int, int] = defaultdict(int)
    spans = {}
    for c in visible:
        counts[id(c[3])] += 1
        spans[id(c[3])] = c[3]
    style = spans[max(counts, key=counts.get)]
    origin = visible[0][2]
    size = num(a, "size", lo=1, hi=1000) if a.get("size") else style["size"]
    rgb = parse_color(a["color"]) if a.get("color") else pymupdf.sRGB_to_pdf(style["color"])
    choice = fonts.for_span(doc, page, style, text) if text.strip() else None
    textlayer.remove_glyphs(page, textlayer.glyph_bands(chars, line["dir"]))
    if choice is not None:
        with upright(page):
            fonts.write(page, origin, text, size, rgb, choice, angle=_angle(line["dir"]))
    result = {"font_used": choice.label if choice else None, "fallback": bool(choice and choice.fallback)}
    return result, f"Edited text on page {pno + 1}"


def op_replace_text(doc, a, ctx):
    """Replace each match in place and shift the rest of its line by the change in
    width, so longer or shorter replacements never overlap or leave gaps. Text after
    the first match on a line is rewritten span by span (same font, size, color),
    each piece at its original position plus the accumulated shift."""
    find = _text(a, "find")
    replace = _text(a, "replace", required=False)
    regex = _bool(a, "regex", False)
    rx = textlayer.compile_query(find, regex, _bool(a, "case", False), _bool(a, "whole", False))
    pages = parse_pages(a.get("pages"), doc.page_count)
    total, cache = 0, {}
    for p in pages:
        page = doc[p]
        matches = textlayer.find_matches(page, rx)
        if not matches:
            continue
        by_line: dict[int, list] = defaultdict(list)
        for m in matches:
            by_line[id(m.line)].append(m)
        removals, writes = [], []
        for group in by_line.values():
            group.sort(key=lambda m: m.s)
            chars, d = group[0].line, group[0].dir
            o = pymupdf.Point(chars[group[0].s][2])
            proj = lambda pt: (pt[0] - o.x) * d[0] + (pt[1] - o.y) * d[1]  # noqa: E731
            at = lambda pt, shift: pymupdf.Point(pt[0] + d[0] * shift, pt[1] + d[1] * shift)  # noqa: E731

            def original(i, j, shift):  # chars[i:j] rewritten as runs of one span each
                k = i
                while k < j:
                    span = chars[k][3]
                    end = k
                    while end < j and chars[end][3] is span:
                        end += 1
                    run = "".join(c[0] for c in chars[k:end])
                    if run.strip():
                        writes.append((at(chars[k][2], shift), run, span, d))
                    k = end

            shift, cursor = 0.0, group[0].s
            for m in group:
                if m.s < cursor:          # overlapping matches: keep the first
                    continue
                original(cursor, m.s, shift)
                try:
                    new = m.m.expand(replace) if regex else replace
                except (re.error, IndexError) as e:
                    raise ApiError(400, f"Bad replacement: {e}", "bad_regex") from None
                first = next((c for c in m.chars if not c[0].isspace()), m.chars[0])
                span = first[3]
                if new:
                    writes.append((at(chars[m.s][2], shift), new, span, d))
                if m.e < len(chars):      # the following text moves by the width change
                    old_w = proj(chars[m.e][2]) - proj(chars[m.s][2])
                    ch = fonts.for_span(doc, page, span, new, cache) if new.strip() else None
                    new_w = ch.width(new, span["size"]) if ch else (
                        pymupdf.get_text_length(new, "helv", span["size"]) if new else 0.0)
                    shift += new_w - old_w
                cursor = m.e
                total += 1
            original(cursor, len(chars), shift)
            removals += textlayer.glyph_bands(chars[group[0].s:], d)
        textlayer.remove_glyphs(page, removals)
        with upright(page):
            for origin, text, span, d in writes:
                ch = fonts.for_span(doc, page, span, text, cache)
                fonts.write(page, origin, text, span["size"], pymupdf.sRGB_to_pdf(span["color"]), ch, angle=_angle(d))
    return {"replaced": total}, f"Replaced {plural(total, 'match', 'matches')} of “{find}”"


# ---- adding content ----------------------------------------------------------------------

def op_add_image(doc, a, ctx):
    pno = page_index(a, doc)
    page = doc[pno]
    rect = rect_to_page(page, _rect(a.get("rect")))
    img = load_image(a.get("path"))
    with upright(page) as (rot, _):
        page.insert_image(rect, stream=img["data"], keep_proportion=_bool(a, "keep_aspect", True),
                          rotate=(rot + img["rotate"]) % 360, overlay=True)
    return {}, f"Added image on page {pno + 1}"


def op_add_text(doc, a, ctx):
    pno = page_index(a, doc)
    page = doc[pno]
    rect = rect_to_page(page, _rect(a.get("rect")))
    text = _text(a)
    if not text.strip():
        raise ApiError(400, "Text is empty.")
    size = num(a, "size", default=12, lo=1, hi=1000)
    rgb = parse_color(a.get("color"))
    align = {"left": 0, "center": 1, "right": 2, "justify": 3}.get(a.get("align") or "left")
    if align is None:
        raise ApiError(400, "align must be left, center or right.")
    ch = fonts.named(_font_alias(a), text)
    shown = ch.prepare(text)
    disp = rect * page.rotation_matrix          # the box as the user sees it
    page_h = page.rect.height
    with upright(page) as (rot, m):
        if ch.buffer is not None:
            page.insert_font(fontname=ch.alias, fontbuffer=ch.buffer)
        box = pymupdf.Rect(disp)
        rc = -1
        for _ in range(4):
            rc = page.insert_textbox(box * m, shown, fontsize=size, fontname=ch.alias, color=rgb, align=align, rotate=rot)
            if rc >= 0:
                break
            box.y1 = min(box.y1 + (-rc) + size, max(page_h, box.y1 + size * 4))   # grow downwards; never clip
            if box.y1 >= page_h:
                box.x1 = max(box.x1, page.rect.width)
        if rc < 0:   # still doesn't fit (e.g. one very long word): plain lines from the top-left
            y = disp.y0 + size
            for ln in shown.split("\n"):
                fonts.write(page, pymupdf.Point(disp.x0, y) * m, ln, size, rgb, ch, angle=rot)
                y += size * 1.2
    return {}, f"Added text on page {pno + 1}"


def _tokens(tmpl: str, page_no: int, total: int, name: str) -> str:
    return (tmpl.replace("{page}", str(page_no)).replace("{pages}", str(total))
            .replace("{date}", date.today().isoformat()).replace("{name}", name))


def op_header_footer(doc, a, ctx):
    header, footer = a.get("header") or {}, a.get("footer") or {}
    if not isinstance(header, dict) or not isinstance(footer, dict):
        raise ApiError(400, "header and footer must be {left, center, right}.")
    if not any(isinstance(v, str) and v.strip() for v in list(header.values()) + list(footer.values())):
        raise ApiError(400, "Header and footer are both empty.")
    size = num(a, "size", default=9, lo=2, hi=200)
    rgb = parse_color(a.get("color"), "#000000")
    margin = num(a, "margin", default=24, lo=0, hi=1000)
    alias = _font_alias(a)
    start = num(a, "start", default=1, lo=-10**9, hi=10**9, integer=True)
    pages = parse_pages(a.get("pages"), doc.page_count)
    total = start + len(pages) - 1
    name = ctx.get("name") or ""
    for i, p in enumerate(pages):
        page = doc[p]
        W, H = page.rect.width, page.rect.height
        for zone, y in ((header, margin + size * 0.8), (footer, H - margin)):
            for pos in ("left", "center", "right"):
                tmpl = zone.get(pos)
                if not isinstance(tmpl, str) or not tmpl.strip():
                    continue
                text = _tokens(tmpl, start + i, total, name)
                ch = fonts.named(alias, text)
                tw = ch.width(text, size)
                x = margin if pos == "left" else (W - tw) / 2 if pos == "center" else W - margin - tw
                with upright(page) as (rot, m):
                    fonts.write(page, pymupdf.Point(x, y) * m, text, size, rgb, ch, angle=rot)
    return {}, f"Added header/footer to {plural(len(pages), 'page')}"


def op_bates(doc, a, ctx):
    prefix, suffix = _text(a, "prefix", False), _text(a, "suffix", False)
    start = num(a, "start", default=1, lo=0, hi=10**12, integer=True)
    digits = num(a, "digits", default=6, lo=1, hi=20, integer=True)
    size = num(a, "size", default=9, lo=2, hi=200)
    margin = num(a, "margin", default=24, lo=0, hi=1000)
    position = a.get("position") or "bottom-right"
    if position not in ("bottom-right", "bottom-left", "bottom-center", "top-right", "top-left", "top-center"):
        raise ApiError(400, "Bad position.")
    rgb = parse_color(a.get("color"), "#000000")
    pages = parse_pages(a.get("pages"), doc.page_count)
    labels = []
    for i, p in enumerate(pages):
        page = doc[p]
        label = f"{prefix}{start + i:0{digits}d}{suffix}"
        labels.append(label)
        W, H = page.rect.width, page.rect.height
        ch = fonts.named("helv", label)
        tw = ch.width(label, size)
        vert, horiz = position.split("-")
        y = margin + size * 0.8 if vert == "top" else H - margin
        x = margin if horiz == "left" else W - margin - tw if horiz == "right" else (W - tw) / 2
        with upright(page) as (rot, m):
            fonts.write(page, pymupdf.Point(x, y) * m, label, size, rgb, ch, angle=rot)
    return {"first": labels[0], "last": labels[-1]}, f"Added Bates numbers {labels[0]}–{labels[-1]}"


def op_watermark(doc, a, ctx):
    text = _text(a, "text", False)
    image_path = a.get("image_path")
    if not text.strip() and not image_path:
        raise ApiError(400, "Give watermark text or an image.")
    opacity = num(a, "opacity", default=0.2, lo=0, hi=1)
    rotation = num(a, "rotation", default=45, lo=-360, hi=360)
    size = num(a, "size", default=72, lo=4, hi=1000)
    rgb = parse_color(a.get("color"), "#888888")
    position = a.get("position") or "center"
    if position not in ("center", "top", "bottom"):
        raise ApiError(400, "position must be center, top or bottom.")
    behind = _bool(a, "behind", False)
    pages = parse_pages(a.get("pages"), doc.page_count)
    stamp = None
    if image_path:
        from PIL import Image
        import io
        img = load_image(image_path)
        im = Image.open(io.BytesIO(img["data"])).convert("RGBA")
        if img["rotate"]:
            im = im.rotate(img["rotate"], expand=True)
        alpha = im.getchannel("A").point(lambda v: int(v * opacity))
        im.putalpha(alpha)
        buf = io.BytesIO()
        im.save(buf, "PNG")
        stamp = pymupdf.open()
        sp = stamp.new_page(width=im.width, height=im.height)
        sp.insert_image(sp.rect, stream=buf.getvalue())
    ch = fonts.named("hebo", text) if text.strip() else None
    rad = math.radians(rotation)
    for p in pages:
        page = doc[p]
        W, H = page.rect.width, page.rect.height
        edge = 36.0
        with upright(page) as (rot, m):
            if stamp is not None:
                sw, sh = stamp[0].rect.width, stamp[0].rect.height
                s = min(W * 0.5 / sw, H * 0.5 / sh)
                bw = abs(sw * s * math.cos(rad)) + abs(sh * s * math.sin(rad))
                bh = abs(sw * s * math.sin(rad)) + abs(sh * s * math.cos(rad))
                cy = {"center": H / 2, "top": edge + bh / 2, "bottom": H - edge - bh / 2}[position]
                box = pymupdf.Rect(W / 2 - bw / 2, cy - bh / 2, W / 2 + bw / 2, cy + bh / 2)
                page.show_pdf_page(box * m, stamp, 0, rotate=(rotation + rot) % 360, overlay=not behind)
            if ch is not None:
                tw = ch.width(text, size)
                ext_h = abs(tw * math.sin(rad)) + abs(size * math.cos(rad))
                cy = {"center": H / 2, "top": edge + ext_h / 2, "bottom": H - edge - ext_h / 2}[position]
                c = pymupdf.Point(W / 2, cy) * m
                ang = (rotation + rot) % 360
                # baseline start so the text's middle sits on c, then rotate about c
                r2 = math.radians(ang)
                off = pymupdf.Point(-tw / 2, size * 0.35)
                o = pymupdf.Point(c.x + off.x * math.cos(r2) + off.y * math.sin(r2),
                                  c.y - off.x * math.sin(r2) + off.y * math.cos(r2))
                fonts.write(page, o, text, size, rgb, ch, angle=ang, opacity=opacity, overlay=not behind)
    return {}, f"Added watermark to {plural(len(pages), 'page')}"


# ---- redaction ---------------------------------------------------------------------------

def _reference_annots(doc, pages) -> None:
    """Give annotations written directly in /Annots an object of their own: PyMuPDF
    finds annotations by object number. Call it before loading the pages."""
    mu, pdf = pymupdf.mupdf, pymupdf._as_pdf_document(doc)
    for p in pages:
        annots = mu.pdf_dict_get(mu.pdf_lookup_page_obj(pdf, p), mu.PDF_ENUM_NAME_Annots)
        for i in range(mu.pdf_array_len(annots)):
            an = mu.pdf_array_get(annots, i)
            if mu.pdf_is_dict(an) and not mu.pdf_is_indirect(an):
                mu.pdf_array_put(annots, i, mu.pdf_add_object(pdf, an))


def _delete_annots(page, xrefs: list[int]) -> int:
    """Delete annotations, all replies to them and their popups. Returns how many went, popups aside."""
    doc = page.parent
    kinds = {x: kind for x, kind, _ in page.annot_xrefs()}

    def target(x: int, key: str) -> int:
        kind, v = doc.xref_get_key(x, key)
        return int(v.split()[0]) if kind == "xref" else 0

    replies = defaultdict(list)
    for x in kinds:
        replies[target(x, "IRT")].append(x)
    gone = list(dict.fromkeys(xrefs))
    for x in gone:                              # grows: replies to replies
        gone += [k for k in replies[x] if k not in gone]
    for x, kind in kinds.items():               # MuPDF finds a popup only through /Popup
        if kind == pymupdf.PDF_ANNOT_POPUP and (parent := target(x, "Parent")) in gone:
            doc.xref_set_key(parent, "Popup", f"{x} 0 R")
    for x in gone:                              # unlinked, or PyMuPDF deletes direct replies along with it
        doc.xref_set_key(x, "IRT", "null")
    for x in gone:
        page.delete_annot(page.load_annot(x))
    return len(gone)


def _scrub_annots(page, rects) -> None:
    """Annotations, links and form fields under redaction areas go too."""
    _delete_annots(page, [an.xref for an in page.annots() if any(an.rect.intersects(r) for r in rects)
                          and an.type[0] != pymupdf.PDF_ANNOT_REDACT])
    for lnk in page.get_links():
        if any(pymupdf.Rect(lnk["from"]).intersects(r) for r in rects):
            page.delete_link(lnk)
    for w in [w for w in page.widgets() if any(w.rect.intersects(r) for r in rects)]:
        page.delete_widget(w)


def _true_redact(page, rects, rgb, label: str = "", text: bool = True) -> None:
    saved = textlayer.stash_redactions(page)
    _scrub_annots(page, rects)
    for r in rects:
        kw = {}
        if label:
            kw = {"text": label, "fontname": "helv", "fontsize": max(4.0, min(11.0, r.height * 0.6)),
                  "text_color": _contrast(rgb), "align": pymupdf.TEXT_ALIGN_CENTER}
        page.add_redact_annot(r, fill=rgb, cross_out=False, **kw)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_PIXELS,
                          graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED,
                          text=pymupdf.PDF_REDACT_TEXT_REMOVE if text else pymupdf.PDF_REDACT_TEXT_NONE)
    textlayer.restore_redactions(page, saved)


def op_redact(doc, a, ctx):
    areas = a.get("areas")
    if not isinstance(areas, list) or not areas:
        raise ApiError(400, "“areas” must be a non-empty list of {page, rect}.")
    rgb = parse_color(a.get("fill"), "#000000")
    label = _text(a, "label", False)
    by_page = defaultdict(list)
    for ar in areas:
        if not isinstance(ar, dict):
            raise ApiError(400, "Each area must be {page, rect}.")
        pno = page_index(ar, doc)
        by_page[pno].append(rect_to_page(doc[pno], _rect(ar.get("rect"))))
    _reference_annots(doc, by_page)
    for pno, rects in by_page.items():
        _true_redact(doc[pno], rects, rgb, label)
    return {"areas": len(areas)}, f"Redacted {plural(len(areas), 'area')}"


def op_redact_search(doc, a, ctx):
    query = _text(a, "query")
    rx = textlayer.compile_query(query, _bool(a, "regex", False), _bool(a, "case", False), _bool(a, "whole", False))
    rgb = parse_color(a.get("fill"), "#000000")
    total = 0
    pages = parse_pages(a.get("pages"), doc.page_count)
    _reference_annots(doc, pages)
    for p in pages:
        page = doc[p]
        matches = textlayer.find_wrapped(page, rx)
        if not matches:
            continue
        pieces, boxes = [m for _, parts in matches for m in parts], []
        for m in pieces:
            r = pymupdf.Rect(m.rect)
            first = next((c for c in m.chars if not c[0].isspace()), m.chars[0])
            if abs(m.dir[0]) > 0.99:     # horizontal: keep the box off the neighbouring lines
                size, oy = first[3]["size"], first[2][1]
                if m.dir[0] > 0:
                    r.y0, r.y1 = max(r.y0, oy - size * 0.95), min(r.y1, oy + size * 0.28)
            boxes.append(r)
        # 1) remove exactly the matched glyphs; 2) paint boxes and clear images/vector art under them
        textlayer.remove_glyphs(page, [r for m in pieces for r in textlayer.glyph_bands(m.chars, m.dir)])
        _true_redact(page, boxes, rgb, text=False)
        total += len(matches)
    return {"redacted": total}, f"Redacted {plural(total, 'match', 'matches')} of “{query}”"


# ---- annotations -------------------------------------------------------------------------

def op_flatten(doc, a, ctx):
    annots, forms = _bool(a, "annotations", True), _bool(a, "forms", True)
    if not annots and not forms:
        raise ApiError(400, "Nothing to flatten.")
    stashed = {p.number: textlayer.stash_redactions(p) for p in doc} if annots else {}
    doc.bake(annots=annots, widgets=forms)
    for pno, saved in stashed.items():
        if saved:
            textlayer.restore_redactions(doc[pno], saved)
    what = " and ".join(x for x, on in (("annotations", annots), ("form fields", forms)) if on)
    return {}, f"Flattened {what}"


def op_remove_annotations(doc, a, ctx):
    types = a.get("types")
    if types is not None and (not isinstance(types, list) or not all(isinstance(t, str) for t in types)):
        raise ApiError(400, "“types” must be a list of annotation types, e.g. [\"Highlight\", \"Ink\"].")
    want = {t.lower() for t in types} if types else None
    removed = 0
    _reference_annots(doc, range(doc.page_count))
    for page in doc:
        removed += _delete_annots(page, [an.xref for an in page.annots() if want is None or an.type[1].lower() in want])
        if want and "link" in want:
            for lnk in page.get_links():
                page.delete_link(lnk)
                removed += 1
        if want and "widget" in want:
            for w in list(page.widgets()):
                page.delete_widget(w)
                removed += 1
    return {"removed": removed}, f"Removed {plural(removed, 'annotation')}"


# ---- document --------------------------------------------------------------------------

def op_bookmarks(doc, a, ctx):
    outline = a.get("outline")
    if not isinstance(outline, list):
        raise ApiError(400, "“outline” must be a list of [level, title, page].")
    n = doc.page_count
    toc = []
    for item in outline:
        if not isinstance(item, (list, tuple)) or len(item) < 3:
            raise ApiError(400, "Each bookmark must be [level, title, page].")
        lvl, title, page = item[0], item[1], item[2]
        if not isinstance(title, str) or not isinstance(lvl, int) or not isinstance(page, int) or lvl < 1:
            raise ApiError(400, f"Bad bookmark {item!r}.")
        if not 1 <= page <= n:
            raise ApiError(400, f"Bookmark “{title}” points to page {page}, outside 1-{n}.")
        toc.append([lvl, title, page])
    doc.set_toc(normalize_toc(toc))
    return {}, "Updated bookmarks" if toc else "Removed bookmarks"


_tess_langs: dict[str, set] = {}


def _tesseract() -> str | None:
    return deps.find_tesseract()


def _languages(tess: str, fresh: bool = False) -> set:
    if fresh or tess not in _tess_langs:
        r = subprocess.run([tess, "--list-langs"], capture_output=True, text=True, timeout=30,
                           env=deps.tool_env(), **sysutil.no_window())
        _tess_langs[tess] = {l.strip() for l in (r.stdout or "").splitlines()[1:] if l.strip()}
    return _tess_langs[tess]


def op_ocr(src, dst, a, ctx):
    tess = _tesseract()
    if not tess:
        raise ApiError(501, "OCR needs Tesseract. " + deps.install_hint(["tesseract"]), "ocr_unavailable")
    if deps.ocr_needs_ghostscript() and not deps.find_ghostscript():
        raise ApiError(501, "OCR needs Ghostscript on this Mac. " + deps.install_hint(["ghostscript"]),
                       "ocr_unavailable")
    lang = a.get("language") or "eng"
    if not isinstance(lang, str) or not re.fullmatch(r"[A-Za-z_]+(\+[A-Za-z_]+)*", lang):
        raise ApiError(400, "language must look like eng or eng+deu.")
    missing = [l for l in lang.split("+") if l not in _languages(tess)]
    if missing:                       # installed since we last looked?
        missing = [l for l in lang.split("+") if l not in _languages(tess, fresh=True)]
    if missing:
        raise ApiError(400, f"OCR language not installed: {', '.join(missing)}. {deps.languages_hint()}",
                       "ocr_language")
    mode = a.get("mode") or "skip"
    if mode not in ("skip", "redo", "force"):
        raise ApiError(400, "mode must be skip, redo or force.")
    deskew, rotate = _bool(a, "deskew", False), _bool(a, "rotate_pages", True)
    if deskew and mode == "redo":
        raise ApiError(400, "Deskew can't be combined with redo; use force or skip.")
    with pymupdf.open(src) as d:
        n = d.page_count
        todo = sum(1 for p in d if not p.get_text("text").strip()) if mode == "skip" else n
    if todo == 0:
        fast_copy(src, dst)
        return {"pages": 0}, "OCR: every page already has text"
    cmd = [sys.executable, "-m", "ocrmypdf", "--mode", mode, "-l", lang, "--output-type", "pdf",
           "--optimize", "0", "--ocr-engine", "tesseract", "--invalidate-digital-signatures", "-q"]
    if deskew:
        cmd.append("--deskew")
    if rotate:
        cmd.append("--rotate-pages")
    r = subprocess.run(cmd + [src, dst], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=6 * 3600, env=deps.tool_env(), **sysutil.no_window())
    if r.returncode != 0 or not Path(dst).is_file():
        lines = [l for l in (r.stderr or r.stdout).splitlines() if l.strip()]
        raise ApiError(500, f"OCR failed: {lines[-1] if lines else 'exit code ' + str(r.returncode)}", "ocr_failed")
    return {"pages": todo}, f"OCR ({lang}) on {plural(todo, 'page')}"


PRESETS = {"lossless": None, "balanced": (150, 80), "small": (96, 60)}


def _image_options(dpi: int, quality: int):
    """Colour/grey images above ~dpi are resampled (bicubic) to dpi and stored as JPEG
    at `quality`; an image is only replaced when that makes it smaller. Black-and-white
    scans (JBIG2/CCITT) are left alone: re-encoding them usually grows them."""
    from pymupdf import mupdf

    o = mupdf.PdfImageRewriterOptions()
    for kind in ("color_lossless", "color_lossy", "gray_lossless", "gray_lossy"):
        setattr(o, f"{kind}_image_recompress_method", mupdf.FZ_RECOMPRESS_JPEG)
        setattr(o, f"{kind}_image_recompress_quality", str(quality))
        setattr(o, f"{kind}_image_subsample_method", mupdf.FZ_SUBSAMPLE_BICUBIC)
        setattr(o, f"{kind}_image_subsample_to", dpi)
        setattr(o, f"{kind}_image_subsample_threshold", int(dpi * 1.1))
    o.bitonal_image_recompress_method = mupdf.FZ_RECOMPRESS_NEVER
    o.recompress_when = mupdf.FZ_RECOMPRESS_WHEN_SMALLER
    return o


def _fmt_size(b: int) -> str:
    return f"{b / 1048576:.1f} MB" if b >= 1048576 else f"{b / 1024:.0f} KB"


def op_compress(src, dst, a, ctx):
    import pikepdf

    preset = a.get("preset") or "balanced"
    if preset not in PRESETS:
        raise ApiError(400, "preset must be lossless, balanced or small.")
    before = os.path.getsize(src)
    t1, t2 = dst + ".mu.part", dst + ".qpdf.part"
    try:
        doc = pymupdf.open(src)
        if PRESETS[preset]:
            doc.rewrite_images(options=_image_options(*PRESETS[preset]))
        doc.save(t1, garbage=3, deflate=True, deflate_images=True, deflate_fonts=True, use_objstms=1)
        doc.close()
        pikepdf.settings.set_flate_compression_level(9)
        with pikepdf.open(t1) as pdf:
            pdf.remove_unreferenced_resources()
            pdf.save(t2, compress_streams=True, recompress_flate=True,
                     object_stream_mode=pikepdf.ObjectStreamMode.generate)
        best = min((t1, t2), key=os.path.getsize)
        if os.path.getsize(best) < before:
            os.replace(best, dst)
        else:
            fast_copy(src, dst)        # never make the file bigger
    finally:
        for t in (t1, t2):
            Path(t).unlink(missing_ok=True)
    after = os.path.getsize(dst)
    desc = f"Compressed ({preset}): {_fmt_size(before)} → {_fmt_size(after)}" if after < before else \
        f"Compressed ({preset}): no reduction"
    return {"before": before, "after": after}, desc


def op_metadata(src, dst, a, ctx):
    import pikepdf

    keys = {"title": "/Title", "author": "/Author", "subject": "/Subject", "keywords": "/Keywords"}
    given = {k: a[k] for k in keys if a.get(k) is not None}
    for k, v in given.items():
        if not isinstance(v, str):
            raise ApiError(400, f"“{k}” must be text.")
    if not given:
        raise ApiError(400, "Nothing to change.")
    with pikepdf.open(src) as pdf:
        info = pdf.docinfo
        for k, v in given.items():
            if v.strip():
                info[keys[k]] = v
            elif keys[k] in info:
                del info[keys[k]]
        info["/ModDate"] = time.strftime("D:%Y%m%d%H%M%SZ", time.gmtime())
        if "/Metadata" in pdf.Root:
            xmp = {"title": "dc:title", "author": "dc:creator", "subject": "dc:description", "keywords": "pdf:Keywords"}
            with pdf.open_metadata(set_pikepdf_as_editor=False, update_docinfo=False) as m:
                for k, v in given.items():
                    if v.strip():
                        m[xmp[k]] = [v] if k == "author" else v
                    elif xmp[k] in m:
                        del m[xmp[k]]
        pdf.save(dst)
    return {}, "Updated document properties"


BAD_ACTIONS = {"/JavaScript", "/Launch", "/ImportData", "/SubmitForm", "/Rendition"}
FILE_KEYS = ("/F", "/UF", "/DOS", "/Mac", "/Unix")


def _dicts(pdf):
    """Every dictionary and stream in the file, nested ones included."""
    import pikepdf

    stack = [*pdf.objects, pdf.trailer]
    while stack:
        o = stack.pop()
        if isinstance(o, (pikepdf.Dictionary, pikepdf.Stream)):
            yield o
            kids = [o[k] for k in o.keys()]
        else:
            kids = list(o) if isinstance(o, pikepdf.Array) else []
        stack += [v for v in kids if isinstance(v, (pikepdf.Dictionary, pikepdf.Array)) and not v.is_indirect]


def _payloads(o) -> list:
    """The embedded-file streams that `o` is, or holds as a file specification."""
    import pikepdf

    if isinstance(o, pikepdf.Stream):
        return [o] if o.get("/Type") == "/EmbeddedFile" else []
    ef, rf = o.get("/EF"), o.get("/RF")
    out = [ef.get(k) for k in FILE_KEYS] if isinstance(ef, pikepdf.Dictionary) else []
    for k in FILE_KEYS if isinstance(rf, pikepdf.Dictionary) else ():
        if isinstance(rf.get(k), pikepdf.Array):
            out += list(rf[k])
    return [s for s in out if isinstance(s, pikepdf.Stream)]


def _strip_files(pdf) -> int:
    """Empty every embedded file, however it is referenced. Returns how many there were."""
    import pikepdf

    specs, lists, held, loose = [], [], {}, {}
    for o in _dicts(pdf):
        found = _payloads(o)
        if isinstance(o, pikepdf.Stream):
            loose.update({s.objgen: s for s in found})
        elif found:
            specs.append(o)
            held.update({s.objgen: s for s in found})
        af = o.get("/AF")
        files = af if isinstance(af, pikepdf.Array) else [af]
        if any(isinstance(f, pikepdf.Dictionary) and _payloads(f) for f in files):
            lists.append(o)
    for o in lists:
        del o["/AF"]
    for o in specs:
        for k in ("/EF", "/RF"):
            if k in o:
                del o[k]
    for s in {**loose, **held}.values():
        s.write(b"")
        for k in list(s.keys()):
            if k != "/Length":
                del s[k]
    return len(specs) + len(loose.keys() - held.keys())


def op_sanitize(src, dst, a, ctx):
    import pikepdf

    opt = {"metadata": True, "javascript": True, "attachments": True, "links": False, "annotations": False, "xmp": True}
    for k in opt:
        opt[k] = _bool(a, k, opt[k])
    removed = {k: 0 for k, on in opt.items() if on}

    def bad(v) -> bool:
        return isinstance(v, pikepdf.Dictionary) and v.get("/S") in BAD_ACTIONS

    def scrub(o) -> int:
        n = 0
        if isinstance(o, (pikepdf.Dictionary, pikepdf.Stream)):
            for key in list(o.keys()):
                v = o[key]
                if key == "/AA" or (key in ("/A", "/OpenAction", "/Next") and bad(v)):
                    del o[key]
                    n += 1
                elif isinstance(v, (pikepdf.Dictionary, pikepdf.Array)) and not v.is_indirect:
                    n += scrub(v)
        elif isinstance(o, pikepdf.Array):
            for i in reversed(range(len(o))):
                v = o[i]
                if bad(v):
                    del o[i]
                    n += 1
                elif isinstance(v, (pikepdf.Dictionary, pikepdf.Array)) and not v.is_indirect:
                    n += scrub(v)
        return n

    def doomed(an) -> str | None:
        """The option that removes this annotation, if any."""
        sub = an.get("/Subtype") if isinstance(an, pikepdf.Dictionary) else None
        if opt["attachments"] and sub == "/FileAttachment":
            return "attachments"
        if opt["links"] and sub == "/Link":
            return "links"
        if opt["annotations"] and sub not in (None, "/Link", "/Widget"):
            return "annotations"
        return None

    with pikepdf.open(src) as pdf:
        root = pdf.Root
        gone = []
        names = root.get("/Names")
        if opt["javascript"]:
            if names is not None and "/JavaScript" in names:
                try:
                    removed["javascript"] += len(pikepdf.NameTree(names.JavaScript))
                except Exception:  # noqa: BLE001
                    removed["javascript"] += 1
                del names["/JavaScript"]
            for obj in list(pdf.objects):
                removed["javascript"] += scrub(obj)
        if opt["attachments"]:
            removed["attachments"] += len(pdf.attachments)
            if names is not None and "/EmbeddedFiles" in names:
                del names["/EmbeddedFiles"]
            if "/AF" in root:
                del root["/AF"]
        for page in pdf.pages:
            if opt["attachments"] and "/AF" in page.obj:
                del page.obj["/AF"]
            if opt["xmp"]:
                for k in ("/Metadata", "/PieceInfo"):
                    if k in page.obj:
                        del page.obj[k]
                        removed["xmp"] += 1
            annots = page.obj.get("/Annots")
            if not isinstance(annots, pikepdf.Array):
                continue
            keep = []
            for an in annots:
                if not isinstance(an, pikepdf.Dictionary):
                    continue
                why, popup = doomed(an), an.get("/Subtype") == "/Popup"
                owner = an.get("/Parent" if popup else "/IRT")
                orphan = doomed(owner)
                if orphan:
                    gone.append(owner)
                if why or (popup and orphan):
                    gone.append(an)
                    if not popup:
                        removed[why] += 1
                    continue
                if orphan:                  # a reply stays, as a note of its own
                    for k in ("/IRT", "/RT"):
                        if k in an:
                            del an[k]
                keep.append(an)
            if len(keep) != len(annots):
                page.obj.Annots = pdf.make_indirect(pikepdf.Array(keep)) if keep else pikepdf.Array()
        if opt["attachments"]:
            removed["attachments"] = max(removed["attachments"], _strip_files(pdf))
        for an in gone:                     # whatever still points here (structure tree, …) finds nothing
            for k in list(an.keys()):
                del an[k]
        if opt["metadata"] and "/Info" in pdf.trailer:
            removed["metadata"] += len(pdf.trailer.Info.keys())
            del pdf.trailer["/Info"]
        if opt["xmp"]:
            for k in ("/Metadata", "/PieceInfo"):
                if k in root:
                    del root[k]
                    removed["xmp"] += 1
        pdf.save(dst)
    if opt["attachments"]:
        with pikepdf.open(dst) as pdf:
            if any(_payloads(o) for o in _dicts(pdf)):
                raise ApiError(500, "Some embedded files couldn't be removed, so nothing was changed.",
                               "attachments_left")
    removed = {k: int(v) for k, v in removed.items()}
    return {"removed": removed}, f"Sanitized ({sum(removed.values())} items removed)"


OPS = {
    "rotate": (op_rotate, "mu"),
    "delete": (op_delete, "mu"),
    "reorder": (op_reorder, "mu"),
    "move": (op_move, "mu"),
    "duplicate": (op_duplicate, "mu"),
    "insert_blank": (op_insert_blank, "mu"),
    "insert_file": (op_insert_file, "mu"),
    "crop": (op_crop, "mu"),
    "edit_text": (op_edit_text, "mu"),
    "replace_text": (op_replace_text, "mu"),
    "add_image": (op_add_image, "mu"),
    "add_text": (op_add_text, "mu"),
    "watermark": (op_watermark, "mu"),
    "header_footer": (op_header_footer, "mu"),
    "bates": (op_bates, "mu"),
    "redact": (op_redact, "mu"),
    "redact_search": (op_redact_search, "mu"),
    "flatten": (op_flatten, "mu"),
    "remove_annotations": (op_remove_annotations, "mu"),
    "bookmarks": (op_bookmarks, "mu"),
    "ocr": (op_ocr, "file"),
    "compress": (op_compress, "file"),
    "metadata": (op_metadata, "file"),
    "sanitize": (op_sanitize, "file"),
}
