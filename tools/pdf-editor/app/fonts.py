"""Choosing a font for new or edited text, and writing it.

For edits, in order of preference:
  1. the PDF's own embedded font, if it has a glyph for every new character;
  2. for a non-embedded standard font (Helvetica, Times, Courier), that font;
  3. the same font installed on this computer (matched by name), subset to the new text;
  4. the closest standard design (Helvetica/Times/Courier × bold/italic, or on Windows
     their metric twins Arial/Times New Roman/Courier New), taken from the installed
     copies so typographic quotes, dashes and accents work;
  5. a broad Unicode font for other scripts; last resort base-14 with transliteration.
Installed fonts are subset with fontTools before embedding, so each edit adds KBs.
"""
from __future__ import annotations

import glob
import hashlib
import io
import math
import os
import re
import unicodedata
from dataclasses import dataclass, field

import pymupdf

from . import sysutil

B14 = {
    "helv": "Helvetica", "hebo": "Helvetica-Bold", "heit": "Helvetica-Oblique", "hebi": "Helvetica-BoldOblique",
    "tiro": "Times-Roman", "tibo": "Times-Bold", "tiit": "Times-Italic", "tibi": "Times-BoldItalic",
    "cour": "Courier", "cobo": "Courier-Bold", "coit": "Courier-Oblique", "cobi": "Courier-BoldOblique",
}
B14_BY_NORM = {re.sub(r"[^a-z0-9]", "", v.lower()): k for k, v in B14.items()}
FAMILY = {"sans": ["helv", "hebo", "heit", "hebi"], "serif": ["tiro", "tibo", "tiit", "tibi"], "mono": ["cour", "cobo", "coit", "cobi"]}


def font_dirs() -> list[str]:
    """Folders with the fonts installed on this computer (searched one level deep,
    plus subfolders on Linux)."""
    if sysutil.IS_MAC:
        return ["/System/Library/Fonts", "/System/Library/Fonts/Supplemental", "/Library/Fonts",
                os.path.expanduser("~/Library/Fonts"),
                "/Applications/Microsoft Word.app/Contents/Resources/DFonts"]
    if sysutil.IS_WIN:
        windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or r"C:\Windows"
        out = [os.path.join(windir, "Fonts")]
        la = os.environ.get("LOCALAPPDATA")
        if la:
            out.append(os.path.join(la, "Microsoft", "Windows", "Fonts"))
        return out
    return ["/usr/share/fonts", "/usr/local/share/fonts", os.path.expanduser("~/.local/share/fonts"),
            os.path.expanduser("~/.fonts")]


FONT_DIRS = font_dirs()
# Same metrics as the PDF standard fonts (for Windows, which has no Helvetica/Times).
TWINS = {"Helvetica": "Arial", "Times-Roman": "TimesNewRoman", "Courier": "CourierNew"}
UNICODE_FALLBACK = ["ArialUnicodeMS", "ArialUnicode", "SegoeUI", "NirmalaUI", "MicrosoftYaHei", "YuGothic",
                    "MalgunGothic", "NotoSans", "DejaVuSans"]


def _twin(b14_name: str) -> str | None:
    """Arial-Bold for Helvetica-Bold, TimesNewRoman-Italic for Times-Italic, …"""
    for base, twin in TWINS.items():
        if b14_name == base:
            return twin
        if b14_name.startswith(("Helvetica-", "Times-", "Courier-")) and b14_name.split("-")[0] == base.split("-")[0]:
            style = b14_name.split("-", 1)[1].replace("Oblique", "Italic")
            return f"{twin}-{style}" if style != "Roman" else twin
    return None

SANS_RE = re.compile(r"sans|grotesk|gothic|arial|helvet|verdana|tahoma|calibri|segoe|frutiger|futura|avenir|myriad|roboto|inter\b|lato|open ?sans", re.I)
SERIF_RE = re.compile(r"times|serif|georgia|garamond|cambria|minion|palatino|baskerville|caslon|century|didot|bodoni|charter|merriweather|tiro|book ?antiqua|roman", re.I)
MONO_RE = re.compile(r"courier|mono|consol|menlo|code|typewriter|fixed|andale", re.I)
BOLD_RE = re.compile(r"bold|black|heavy|semibold|demi|extrab|ultrab", re.I)
ITALIC_RE = re.compile(r"italic|oblique|slanted", re.I)

_TRANSLIT = {"‘": "'", "’": "'", "‚": ",", "“": '"', "”": '"', "„": '"', "–": "-", "—": "-", "‐": "-", "‑": "-",
             "…": "...", "•": "*", "€": "EUR", "™": "TM", "\u00a0": " ", "\u2009": " ", "\u202f": " "}


def norm(name: str) -> str:
    name = re.sub(r"^[A-Z]{6}\+", "", name or "")
    return re.sub(r"[^a-z0-9]", "", name.lower())


def latin1_ok(text: str) -> bool:
    return all(ord(c) < 256 and not 0x80 <= ord(c) < 0xA0 for c in text)


def transliterate(text: str) -> str:
    out = []
    for c in text:
        if latin1_ok(c):
            out.append(c)
        elif c in _TRANSLIT:
            out.append(_TRANSLIT[c])
        else:
            d = unicodedata.normalize("NFKD", c).encode("latin-1", "ignore").decode("latin-1")
            out.append(d if d and latin1_ok(d) else "?")
    return "".join(out)


# ---- installed fonts ----------------------------------------------------------------

_index: dict[str, tuple[str, int, str]] | None = None
_subset_cache: dict = {}


def system_index() -> dict[str, tuple[str, int, str]]:
    """normalized name -> (file, face index, PostScript name). Built once per process (~0.5 s)."""
    global _index
    if _index is not None:
        return _index
    from fontTools.ttLib import TTCollection, TTFont

    idx: dict[str, tuple[str, int, str]] = {}
    deep = not (sysutil.IS_MAC or sysutil.IS_WIN)
    files = [f for d in FONT_DIRS for f in glob.glob(os.path.join(d, "**", "*") if deep else os.path.join(d, "*"),
                                                     recursive=deep)
             if f.lower().endswith((".ttf", ".otf", ".ttc", ".otc"))]
    for f in files:
        try:
            faces = TTCollection(f, lazy=True).fonts if f.lower().endswith((".ttc", ".otc")) else [TTFont(f, lazy=True)]
        except Exception:  # noqa: BLE001
            continue
        for i, ft in enumerate(faces):
            try:
                nm = ft["name"]
                ps = nm.getDebugName(6) or ""
                keys = [ps, nm.getDebugName(4) or "",
                        (nm.getDebugName(1) or "") + (nm.getDebugName(2) or ""),
                        (nm.getDebugName(16) or "") + (nm.getDebugName(17) or "")]
                if (nm.getDebugName(2) or "").lower() in ("regular", "roman", "plain"):
                    keys.append(nm.getDebugName(1) or "")
            except Exception:  # noqa: BLE001
                continue
            for k in keys:
                k = norm(k)
                if k and k not in idx:
                    idx[k] = (f, i, ps)
    _index = idx
    return idx


def find_installed(name: str) -> tuple[str, int, str] | None:
    idx = system_index()
    n = norm(name)
    cands = [n, re.sub(r"(psmt|mt|ps|ms)$", "", n), re.sub(r"(regular|roman|book|normal)$", "", n),
             n.replace("oblique", "italic"), n.replace("italic", "oblique")]
    for c in cands:
        if c and c in idx:
            return idx[c]
    return None


def subset_installed(path: str, index: int, text: str) -> bytes | None:
    """The installed font cut down to `text`'s characters, or None if it lacks
    any of them or forbids embedding."""
    from fontTools import subset
    from fontTools.ttLib import TTFont

    codes = frozenset(ord(c) for c in text if not c.isspace()) | {32}
    key = (path, index, codes)
    if key in _subset_cache:
        return _subset_cache[key]
    result = None
    try:
        coll = path.lower().endswith((".ttc", ".otc"))
        font = TTFont(path, fontNumber=index if coll else -1, lazy=False, recalcBBoxes=False)
        os2 = font["OS/2"] if "OS/2" in font else None
        if not (os2 is not None and (os2.fsType & 0x000F) == 2):   # 2 = restricted: may not embed
            cmap = font.getBestCmap() or {}
            if all(c in cmap for c in codes if c != 32):
                opts = subset.Options()
                opts.layout_features = []
                opts.name_IDs = ["*"]
                opts.name_languages = ["*"]
                opts.notdef_outline = True
                opts.hinting = False
                opts.drop_tables += ["DSIG"]
                sub = subset.Subsetter(opts)
                sub.populate(unicodes=[c for c in codes if c in cmap])
                sub.subset(font)
                buf = io.BytesIO()
                font.save(buf)
                result = buf.getvalue()
    except Exception:  # noqa: BLE001
        result = None
    _subset_cache[key] = result
    return result


# ---- choosing ------------------------------------------------------------------------

@dataclass
class FontChoice:
    alias: str                       # name to pass as fontname=
    font: pymupdf.Font               # for measuring
    label: str                       # human name, reported as font_used
    buffer: bytes | None = None      # to insert_font() first; None for base-14
    fallback: bool = False
    split_spaces: bool = False       # font has no space glyph: place words separately
    latin1_only: bool = False
    extra: dict = field(default_factory=dict)

    def prepare(self, text: str) -> str:
        return transliterate(text) if self.latin1_only and not latin1_ok(text) else text

    def width(self, text: str, size: float) -> float:
        text = self.prepare(text)
        if self.split_spaces:
            sp = pymupdf.get_text_length(" ", "helv", size)
            return sum(self.font.text_length(w, size) if w.strip() else sp * len(w) for w in re.split(r"( +)", text) if w)
        return self.font.text_length(text, size)


def _buffer_choice(buf: bytes, label: str, fallback: bool) -> FontChoice | None:
    try:
        f = pymupdf.Font(fontbuffer=buf)
    except Exception:  # noqa: BLE001
        return None
    alias = "E" + hashlib.sha1(buf).hexdigest()[:10]
    return FontChoice(alias, f, label, buf, fallback, split_spaces=not f.has_glyph(32))


def _b14_choice(alias: str, fallback: bool) -> FontChoice:
    return FontChoice(alias, pymupdf.Font(alias), B14[alias], None, fallback, latin1_only=True)


def _covers(f: pymupdf.Font, text: str) -> bool:
    return all(f.has_glyph(ord(c)) for c in text if not c.isspace())


def style_alias(name: str, flags: int = 0) -> str:
    """Closest base-14 alias for a font name + PyMuPDF span flags."""
    if MONO_RE.search(name) or flags & pymupdf.TEXT_FONT_MONOSPACED:
        fam = "mono"
    elif SANS_RE.search(name):
        fam = "sans"
    elif SERIF_RE.search(name) or flags & pymupdf.TEXT_FONT_SERIFED:
        fam = "serif"
    else:
        fam = "sans"
    bold = bool(BOLD_RE.search(name) or flags & pymupdf.TEXT_FONT_BOLD)
    italic = bool(ITALIC_RE.search(name) or flags & pymupdf.TEXT_FONT_ITALIC)
    return FAMILY[fam][int(bold) + 2 * int(italic)]


def named(alias: str, text: str, fallback: bool = False) -> FontChoice:
    """A standard font (helv/tiro/cour…) that can show `text`: base-14 for Latin-1,
    otherwise the installed copy of the same design (or its twin), then a Unicode font."""
    if alias not in B14:
        alias = "helv"
    if latin1_ok(text):
        return _b14_choice(alias, fallback)
    hit = find_installed(B14[alias]) or (find_installed(t) if (t := _twin(B14[alias])) else None)
    if hit:
        buf = subset_installed(hit[0], hit[1], text)
        if buf and (c := _buffer_choice(buf, B14[alias], fallback)) and _covers(c.font, text):
            return c
    for uname in UNICODE_FALLBACK:
        hit = find_installed(uname)
        if hit:
            buf = subset_installed(hit[0], hit[1], text)
            if buf and (c := _buffer_choice(buf, hit[2] or uname, True)) and _covers(c.font, text):
                return c
    return _b14_choice(alias, True)


def for_span(doc: pymupdf.Document, page: pymupdf.Page, span: dict, text: str, cache: dict | None = None) -> FontChoice:
    """Best font for writing `text` in place of `span` (see module doc)."""
    cache = cache if cache is not None else {}
    name = span["font"]
    key = (name, text)
    if key in cache:
        return cache[key]
    choice = None
    embedded_seen = False
    for xref, ext, ftype, basefont, *_ in page.get_fonts(full=True):
        if norm(basefont) != norm(name) or ftype == "Type3":
            continue
        try:
            _, ext2, _, buf = doc.extract_font(xref)
        except Exception:  # noqa: BLE001
            continue
        if not buf or ext2 in ("n/a", ""):
            continue
        embedded_seen = True
        c = _buffer_choice(buf, re.sub(r"^[A-Z]{6}\+", "", basefont), False)
        if c and _covers(c.font, text):
            choice = c
            break
    if choice is None and not embedded_seen and norm(name) in B14_BY_NORM and latin1_ok(text):
        choice = _b14_choice(B14_BY_NORM[norm(name)], False)
    if choice is None:
        hit = find_installed(name)
        if hit:
            buf = subset_installed(hit[0], hit[1], text)
            if buf:
                exact = norm(hit[2]) in (norm(name), re.sub(r"(psmt|mt)$", "", norm(name)))
                c = _buffer_choice(buf, hit[2], not exact)
                if c and _covers(c.font, text):
                    c.label = hit[2] if exact else f"{hit[2]} (installed)"
                    choice = c
    if choice is None:
        choice = named(style_alias(name, span.get("flags", 0)), text, fallback=True)
        choice.fallback = True
    cache[key] = choice
    return choice


# ---- writing --------------------------------------------------------------------------

def write(page: pymupdf.Page, origin, text: str, size: float, rgb, choice: FontChoice, *,
          angle: float = 0.0, opacity: float = 1.0, overlay: bool = True) -> None:
    """Write one line with its baseline starting at `origin` (page space), rotated
    `angle` degrees counter-clockwise. Call inside pdfutil.upright() for rotated pages."""
    text = choice.prepare(text)
    if not text:
        return
    if choice.buffer is not None:
        page.insert_font(fontname=choice.alias, fontbuffer=choice.buffer)
    kw = {"fontname": choice.alias, "fontsize": size, "color": rgb, "overlay": overlay}
    if opacity < 1:
        kw["fill_opacity"] = max(0.0, opacity)
    a = angle % 360
    rad = math.radians(a)
    d = (math.cos(rad), -math.sin(rad))
    pieces = [(text, 0.0)]
    if choice.split_spaces and " " in text:
        pieces, x = [], 0.0
        sp = pymupdf.get_text_length(" ", "helv", size)
        for w in re.split(r"( +)", text):
            if not w:
                continue
            if w.strip():
                pieces.append((w, x))
                x += choice.font.text_length(w, size)
            else:
                x += sp * len(w)
    o = pymupdf.Point(origin)
    for piece, off in pieces:
        p = pymupdf.Point(o.x + d[0] * off, o.y + d[1] * off)
        q = round(a / 90) * 90
        if abs(a - q) < 0.01:
            page.insert_text(p, piece, rotate=int(q) % 360, **kw)
        else:
            page.insert_text(p, piece, morph=(p, pymupdf.Matrix(a)), **kw)
