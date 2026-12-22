"""Reading text with positions, searching it (regex/case/whole word), and removing
exactly chosen glyphs.

Search works on characters (not words), so a match can be any run within a line
(or, with find_wrapped, over several), and its rectangles cover only the matched
glyphs. Ligatures are expanded so "fi" finds "ﬁ".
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
        for m in _line_matches(line, chars, rx):
            out.append(m)
            if len(out) >= limit:
                return out
    return out


def _piece(m: re.Match, line: dict, chars: list, s: int, e: int) -> Match | None:
    seg = chars[s:e]
    r = pymupdf.Rect()
    for c in [c for c in seg if not c[0].isspace()] or seg:
        r |= pymupdf.Rect(c[1])
    return None if r.is_empty else Match(m, seg, r, tuple(line["dir"]), chars, s, e)


def _line_matches(line: dict, chars: list, rx: re.Pattern) -> list[Match]:
    found = [_piece(m, line, chars, *m.span()) for m in rx.finditer("".join(c[0] for c in chars)) if m.end() > m.start()]
    return [m for m in found if m]


# What a line break may stand for besides a space: nothing after a hyphen ("AB-|12") or
# beside an @, or nothing, hyphen included, inside a word ("confi-|dential").
_BREAKS = (re.compile(r"(?<=[-\u2010\u00ad@])\n|\n(?=@)"), re.compile(r"(?<=[^\W\d_])[-\u2010\u00ad]\n(?=[^\W\d_])"))
_TOKEN = re.compile(r"\\.|\[\^?\]?(?:\\.|[^\]\\])*\]|.", re.S)


def _wrap_query(rx: re.Pattern) -> re.Pattern:
    """`rx` with its spaces matching a line break too, and "anything but" no line break."""
    def widen(t: re.Match) -> str:
        tok = t.group()
        if tok in (" ", "\\ "):
            return r"[ \n]"
        if tok in (r"\D", r"\W"):
            return rf"(?:(?!\n){tok})"
        if tok.startswith("[^"):
            return rf"(?:(?!\n){tok})"
        if tok[0] == "[" and tok[1] not in "^]" and re.search(r" (?!-[^\]])", tok):
            return r"[\n" + tok[1:]
        return tok
    try:
        return re.compile(_TOKEN.sub(widen, rx.pattern), rx.flags)
    except re.error:
        return rx


def _joined(items: list, cut: re.Pattern | None) -> tuple[str, list] | None:
    """The text of `items` [(character, place)] without what `cut` matches, and the places left."""
    text = "".join(c for c, _ in items)
    if cut is None:
        return text, items
    out, kept, at = [], [], 0
    for m in cut.finditer(text):
        out.append(text[at:m.start()])
        kept += items[at:m.start()]
        at = m.end()
    return ("".join(out) + text[at:], kept + items[at:]) if at else None


def find_wrapped(page: pymupdf.Page, rx: re.Pattern, limit: int = MAX_MATCHES) -> list[tuple[str, list[Match]]]:
    """Like find_matches, but a match may run on over following lines.
    Returns [(text, one Match per line it touches)] in reading order."""
    tp = page.get_textpage(flags=FLAGS)
    wrapped = _wrap_query(rx)
    plain = re.sub(r"[^\S\n]*\n\s*", "\n", tp.extractText())
    if not rx.search(tp.extractText()) and not any(wrapped.search(t) for t in (plain, *(b.sub("", plain) for b in _BREAKS))):
        return []
    lines = list(char_lines(tp))
    groups, last = [], None                     # runs of lines in one direction: [(character, (line, index))]
    for i, (line, chars) in enumerate(lines):
        ink = [k for k, c in enumerate(chars) if not c[0].isspace()]
        if not ink:
            continue
        if line["dir"] != last:
            groups.append([])
            last = line["dir"]
        elif groups[-1]:
            groups[-1].append(("\n", None))
        groups[-1] += [(chars[k][0], (i, k)) for k in range(ink[0], ink[-1] + 1)]
    found = {}                                  # (first place, last place) -> (text, pieces)

    def covered(a, b) -> bool:
        return any(x <= a and b <= y for x, y in found)

    for items in groups:
        for cut in (None, *_BREAKS):
            joined = _joined(items, cut)
            for m in wrapped.finditer(joined[0]) if joined else ():
                at = [p for _, p in joined[1][m.start():m.end()] if p]
                if not at or at[0][0] == at[-1][0] or covered(at[0], at[-1]):
                    continue
                pieces = []
                for i in range(at[0][0], at[-1][0] + 1):
                    line, chars = lines[i]
                    pieces.append(_piece(m, line, chars, at[0][1] if i == at[0][0] else 0,
                                         at[-1][1] + 1 if i == at[-1][0] else len(chars)))
                found[at[0], at[-1]] = (" ".join(m.group().split()), [p for p in pieces if p])
    for i, (line, chars) in enumerate(lines):
        for m in _line_matches(line, chars, rx):
            if not covered((i, m.s), (i, m.e - 1)):
                found[(i, m.s), (i, m.e - 1)] = (m.m.group(), [m])
    return [found[k] for k in sorted(found)][:limit]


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
