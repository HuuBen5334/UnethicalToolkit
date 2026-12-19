"""Reading text with positions, searching it (regex/case/whole word), and removing
exactly chosen glyphs.

Search works on characters (not words), so a match can be any run within a line,
and its rectangle covers only the matched glyphs. Ligatures are expanded so "fi"
finds "ﬁ".
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import pymupdf

from .errors import ApiError
from .pdfutil import hex_color

FLAGS = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP
BOLD_RE = re.compile(r"bold|black|heavy|semibold|demi|extrab|ultrab", re.I)
ITALIC_RE = re.compile(r"italic|oblique|slanted", re.I)
MAX_MATCHES = 10000


def is_bold(span: dict) -> bool:
    return bool(span["flags"] & pymupdf.TEXT_FONT_BOLD) or bool(BOLD_RE.search(span["font"]))


def is_italic(span: dict) -> bool:
    return bool(span["flags"] & pymupdf.TEXT_FONT_ITALIC) or bool(ITALIC_RE.search(span["font"]))


def page_lines(page: pymupdf.Page) -> list[dict]:
    """Text lines in page space: {bbox, dir, text, spans}. Image blocks skipped."""
    out = []
    for b in page.get_text("dict", flags=FLAGS)["blocks"]:
        if b.get("type", 0) != 0:
            continue
        for line in b["lines"]:
            spans = [s for s in line["spans"] if s["text"]]
            text = "".join(s["text"] for s in spans)
            if not text.strip():
                continue
            out.append({"bbox": pymupdf.Rect(line["bbox"]), "dir": line["dir"], "text": text, "spans": spans})
    return out


def span_json(s: dict, to_pdf) -> dict:
    return {
        "bbox": to_pdf(s["bbox"]),
        "text": s["text"],
        "font": s["font"],
        "size": round(s["size"], 2),
        "color": hex_color(s["color"]),
        "bold": is_bold(s),
        "italic": is_italic(s),
    }


# ---- search --------------------------------------------------------------------

def compile_query(q: str, regex: bool = False, case: bool = False, whole: bool = False) -> re.Pattern:
    if not isinstance(q, str) or not q:
        raise ApiError(400, "Search text is empty.")
    pat = q if regex else re.escape(q)
    if whole:
        pat = rf"(?<!\w)(?:{pat})(?!\w)"
    try:
        return re.compile(pat, re.MULTILINE | (0 if case else re.IGNORECASE))
    except re.error as e:
        raise ApiError(400, f"Bad regular expression: {e}", "bad_regex") from None


@dataclass
class Match:
    m: re.Match
    chars: list          # [(c, bbox, origin, span)]
    rect: pymupdf.Rect   # page space, union of matched glyphs
    dir: tuple
    line: list | None = None  # every char of the match's line
    s: int = 0                # match = line[s:e]
    e: int = 0


def char_lines(tp: pymupdf.TextPage):
    for b in tp.extractRAWDICT()["blocks"]:
        if b.get("type", 0) != 0:
            continue
        for line in b["lines"]:
            chars = [(ch["c"], ch["bbox"], ch["origin"], s) for s in line["spans"] for ch in s["chars"]]
            if chars:
                yield line, chars


def find_matches(page: pymupdf.Page, rx: re.Pattern, limit: int = MAX_MATCHES) -> list[Match]:
    tp = page.get_textpage(flags=FLAGS)
    if not rx.search(tp.extractText()):   # cheap filter before the per-character pass
        return []
    out = []
    for line, chars in char_lines(tp):
        text = "".join(c[0] for c in chars)
        for m in rx.finditer(text):
            s, e = m.span()
            if e <= s:
                continue
            seg = chars[s:e]
            vis = [c for c in seg if not c[0].isspace()] or seg
            r = pymupdf.Rect()
            for c in vis:
                r |= pymupdf.Rect(c[1])
            if r.is_empty:
                continue
            out.append(Match(m, seg, r, tuple(line["dir"]), chars, s, e))
            if len(out) >= limit:
                return out
    return out


# ---- removing glyphs ---------------------------------------------------------------

def glyph_bands(chars, d, inset: float = 0.2) -> list[pymupdf.Rect]:
    """Tiny rectangles that touch only these glyphs.

    MuPDF's redaction removes every glyph whose box merely touches a redaction
    rectangle, and glyph boxes of neighbouring lines overlap. So instead of the
    glyph boxes we use a thin band 20-55% of the font size above each glyph's
    baseline, inset from its sides: inside its own box, clear of the neighbours'."""
    dx, dy = d
    up = (dy, -dx)
    rects: list[pymupdf.Rect] = []
    for c, bbox, origin, span in chars:
        if c.isspace():
            continue
        size = span["size"] or 1
        ox, oy = origin
        b = pymupdf.Rect(bbox)
        proj = [(px - ox) * dx + (py - oy) * dy for px, py in ((b.x0, b.y0), (b.x1, b.y0), (b.x0, b.y1), (b.x1, b.y1))]
        a0, a1 = min(proj), max(proj)
        w = a1 - a0
        if w <= 0:
            a0, a1 = -0.05 * size, 0.05 * size
        else:
            a0, a1 = a0 + inset * w, a1 - inset * w
        pts = [pymupdf.Point(ox + dx * a + up[0] * u * size, oy + dy * a + up[1] * u * size)
               for a in (a0, a1) for u in (0.2, 0.55)]
        r = pymupdf.Rect(pts[0], pts[0])
        for p in pts[1:]:
            r |= p
        if rects and _same_band(rects[-1], r):
            rects[-1] |= r
        else:
            rects.append(r)
    return rects


def _same_band(a: pymupdf.Rect, b: pymupdf.Rect) -> bool:
    eps = 0.01
    horiz = abs(a.y0 - b.y0) < eps and abs(a.y1 - b.y1) < eps
    vert = abs(a.x0 - b.x0) < eps and abs(a.x1 - b.x1) < eps
    return horiz or vert


def stash_redactions(page: pymupdf.Page) -> list[dict]:
    """Take pending (unapplied) redaction marks off the page so our own
    apply_redactions() doesn't apply them too. Put back with restore_redactions."""
    saved = []
    for a in list(page.annots(types=[pymupdf.PDF_ANNOT_REDACT])):
        try:
            overlay = page.parent.xref_get_key(a.xref, "OverlayText")
            text = overlay[1][1:-1] if overlay[0] == "string" else None
        except Exception:  # noqa: BLE001
            text = None
        saved.append({"rect": pymupdf.Rect(a.rect), "vertices": a.vertices, "fill": a.colors.get("fill"), "text": text})
        page.delete_annot(a)
    return saved


def restore_redactions(page: pymupdf.Page, saved: list[dict]) -> None:
    for s in saved:
        target = s["rect"]
        v = s.get("vertices") or []
        quads = [pymupdf.Quad(v[i:i + 4]) for i in range(0, len(v) - 3, 4)] if v else []
        for q in quads or [target]:
            page.add_redact_annot(q, text=s.get("text"), fill=s.get("fill") or None)


def remove_glyphs(page: pymupdf.Page, rects: list[pymupdf.Rect]) -> None:
    """Remove only the text touched by `rects`; images and vector art stay."""
    if not rects:
        return
    saved = stash_redactions(page)
    for r in rects:
        page.add_redact_annot(r, fill=False, cross_out=False)
    page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                          graphics=pymupdf.PDF_REDACT_LINE_ART_NONE,
                          text=pymupdf.PDF_REDACT_TEXT_REMOVE)
    restore_redactions(page, saved)
