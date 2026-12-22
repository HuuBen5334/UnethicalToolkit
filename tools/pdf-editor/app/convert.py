"""Whole-document jobs that run in worker processes: open/decrypt, save with
encryption, extract, merge, split, images→PDF, export, search."""
from __future__ import annotations

import gc
import logging
import os
import re
import secrets
from collections import Counter
from pathlib import Path

import pikepdf
import pymupdf

from . import textlayer
from .coords import as_list, rect_to_pdf
from .errors import ApiError
from .pdfutil import (check_dir, check_file, check_out_path, compact_ranges, disk_id, doc_info, fast_copy,
                      load_image, normalize_toc, num, open_pdf, parse_pages, parse_ranges, plural, replace_into, runs,
                      safe_name, save_version, unique_path)

PERM_BITS = {
    "print": pymupdf.PDF_PERM_PRINT | pymupdf.PDF_PERM_PRINT_HQ,
    "copy": pymupdf.PDF_PERM_COPY,
    "modify": pymupdf.PDF_PERM_MODIFY | pymupdf.PDF_PERM_ASSEMBLE,
    "annotate": pymupdf.PDF_PERM_ANNOTATE,
    "forms": pymupdf.PDF_PERM_FORM,
}



def allow_to_perms(allow: dict) -> int:
    p = pymupdf.PDF_PERM_ACCESSIBILITY
    for k, bits in PERM_BITS.items():
        if allow.get(k, True):
            p |= bits
    return p


# ---- open / save ----------------------------------------------------------------------

def prepare_open(src: str, ddir: str, password: str | None, name: str) -> dict:
    """Validate `src` and make the first working version (v0001.pdf) in ddir.
    Encrypted files are decrypted into the working copy; their original bytes are
    kept as orig.pdf and their protection is carried over to Save.
    `disk` identifies the bytes copied, so a later change to `src` always shows."""
    open_pdf(src, password, name)[0].close()
    ddir_p = Path(ddir)
    v1, orig = ddir_p / "v0001.pdf", ddir_p / "orig.pdf"
    mtime = os.stat(src).st_mtime_ns
    fast_copy(src, orig)
    disk = {**disk_id(orig), "mtime_ns": mtime}
    doc, auth = open_pdf(orig, password, name)
    # not doc.needs_pass: reading it after authenticate() drops the key, and the pages come out blank
    encrypted = bool(auth or (doc.metadata or {}).get("encryption"))
    inherited = None
    if encrypted:
        inherited = {"password": password if auth else "", "inherited": True}
        save_version(doc, v1)
        doc.close()
        doc = pymupdf.open(v1)
    info = doc_info(doc)
    doc.close()
    if not encrypted:
        os.replace(orig, v1)
    return {"encrypted": encrypted, "security": inherited, "info": info, "disk": disk}


def info_of(path: str) -> dict:
    failure = None
    try:
        doc = pymupdf.open(path)
    except Exception as e:  # noqa: BLE001
        failure = (type(e), str(e))
    if failure:
        # Windows: the half-opened document (kept alive by the traceback) holds the file
        # open, so the server could not delete it. Drop it before raising a fresh error.
        gc.collect()
        raise failure[0](failure[1])
    with doc:
        return doc_info(doc)


def save_rewrite(src: str, dst: str, security: dict | None, orig: str | None = None) -> None:
    """Full clean rewrite for Save (dedupe objects, compress, object streams), with
    AES-256 encryption when security is set, or `orig`'s own when it's inherited: only
    one of its passwords is known, and copying its encryption keeps them all."""
    doc = pymupdf.open(src)
    kw = {"garbage": 3, "deflate": True, "use_objstms": 1}
    if security and security.get("inherited"):
        plain = Path(src).with_suffix(f".{secrets.token_hex(4)}.part")
        try:
            doc.save(plain, encryption=pymupdf.PDF_ENCRYPT_NONE, **kw)
            doc.close()
            password = security.get("password", security.get("user_password") or "")
            pikepdf.Job(["pikepdf", os.fspath(plain), dst, f"--copy-encryption={orig}",
                         f"--encryption-file-password={password}"]).run()
        finally:
            plain.unlink(missing_ok=True)
        return
    if security:
        kw.update(encryption=pymupdf.PDF_ENCRYPT_AES_256,
                  user_pw=security.get("user_password") or "",
                  owner_pw=security.get("owner_password") or secrets.token_urlsafe(24),
                  permissions=allow_to_perms(security.get("allow") or {}))
    else:
        kw["encryption"] = pymupdf.PDF_ENCRYPT_NONE
    doc.save(dst, **kw)
    doc.close()


# ---- extract / merge / images -----------------------------------------------------------

def extract(src: str, pages: list, dst: str) -> dict:
    doc = pymupdf.open(src)
    sel = parse_pages(pages, doc.page_count, keep_order=True)
    doc.select(sel)
    save_version(doc, dst)
    info = doc_info(doc)
    doc.close()
    return {"info": info, "label": compact_ranges(sel)}


def _insert(dst: pymupdf.Document, src: pymupdf.Document, pages0: list[int], at: int | None = None) -> None:
    pos = at
    for a, b in runs(pages0):
        start = -1 if pos is None or pos >= dst.page_count else pos
        dst.insert_pdf(src, from_page=a, to_page=b, start_at=start, links=True, annots=True)
        if pos is not None:
            pos += b - a + 1


def _mapped_toc(src: pymupdf.Document, pages0: list[int], offset: int) -> list:
    where = {}
    for i, p in enumerate(pages0):
        where.setdefault(p, i)
    out = []
    for lvl, title, page, *_ in src.get_toc(simple=True):
        if page - 1 in where:
            out.append([lvl, title, offset + where[page - 1] + 1])
    return out


def merge(items: list[dict], dst: str) -> dict:
    """items: [{path, pages?, password?, name}] in order -> one new PDF."""
    out = pymupdf.open()
    toc = []
    for it in items:
        src, _ = open_pdf(it["path"], it.get("password"), it.get("name"))
        sel = parse_pages(it.get("pages"), src.page_count, keep_order=True)
        offset = out.page_count
        _insert(out, src, sel)
        toc += _mapped_toc(src, sel, offset)
        src.close()
    if toc:
        out.set_toc(normalize_toc(toc))
    save_version(out, dst)
    info = doc_info(out)
    out.close()
    return {"info": info}


PAGE_SIZES = {"letter": (612.0, 792.0), "a4": (595.28, 841.89)}


def images_to_pdf(paths: list[str], page_size: str, margin: float, dst: str) -> dict:
    if page_size not in ("fit", "letter", "a4"):
        raise ApiError(400, "page_size must be fit, letter or a4.")
    if not paths:
        raise ApiError(400, "No images given.")
    margin = max(0.0, float(margin or 0))
    out = pymupdf.open()
    for path in paths:
        img = load_image(path)
        w_px, h_px = img["w"], img["h"]
        dpi = img["dpi"] if 50 <= img["dpi"] <= 2400 else 72.0
        iw, ih = w_px * 72.0 / dpi, h_px * 72.0 / dpi
        if page_size == "fit":
            pw, ph = iw + 2 * margin, ih + 2 * margin
            box = pymupdf.Rect(margin, margin, margin + iw, margin + ih)
        else:
            pw, ph = PAGE_SIZES[page_size]
            if w_px > h_px:
                pw, ph = ph, pw
            avail_w, avail_h = pw - 2 * margin, ph - 2 * margin
            if avail_w < 10 or avail_h < 10:
                raise ApiError(400, "Margin is too large for the page size.")
            s = min(avail_w / iw, avail_h / ih)
            w, h = iw * s, ih * s
            box = pymupdf.Rect((pw - w) / 2, (ph - h) / 2, (pw + w) / 2, (ph + h) / 2)
        page = out.new_page(width=pw, height=ph)
        page.insert_image(box, stream=img["data"], rotate=img["rotate"], keep_proportion=True)
    save_version(out, dst)
    info = doc_info(out)
    out.close()
    return {"info": info}


# ---- split ------------------------------------------------------------------------------

def split(src: str, stem: str, mode: str, value, out_dir: str) -> dict:
    folder = check_dir(out_dir, "Output folder")
    doc = pymupdf.open(src)
    n = doc.page_count
    parts: list[tuple[str, list[int]]] = []
    if mode == "every":
        k = num({"value": value}, "value", lo=1, hi=n if n > 1 else 1, integer=True)
        for i, a in enumerate(range(0, n, k), 1):
            parts.append((f"{stem} - part {i}.pdf", list(range(a, min(a + k, n)))))
    elif mode == "ranges":
        for i, r in enumerate(parse_ranges(str(value or ""), n), 1):
            parts.append((f"{stem} - part {i}.pdf", r))
    elif mode == "bookmarks":
        level = num({"value": value if value not in (None, "") else 1}, "value", lo=1, hi=20, integer=True)
        marks = [(t, p - 1) for lv, t, p, *_ in doc.get_toc(simple=True) if lv == level and p >= 1]
        if not marks:
            raise ApiError(400, f"No bookmarks at level {level}.", "no_bookmarks")
        starts = []
        for t, p in sorted(marks, key=lambda x: x[1]):
            if starts and starts[-1][1] == p:
                continue
            starts.append((t, p))
        for i, (t, p) in enumerate(starts):
            a = 0 if i == 0 else p
            b = starts[i + 1][1] if i + 1 < len(starts) else n
            if b > a:
                parts.append((f"{stem} - {safe_name(t, 80)}.pdf", list(range(a, b))))
    else:
        raise ApiError(400, "mode must be every, ranges or bookmarks.")
    files = []
    toc = doc.get_toc(simple=True)
    for name, pages0 in parts:
        out = pymupdf.open()
        _insert(out, doc, pages0)
        sub = [[lv, t, pages0.index(p - 1) + 1] for lv, t, p, *_ in toc if p - 1 in pages0]
        if sub:
            out.set_toc(normalize_toc(sub))
        path = unique_path(folder, name)
        out.save(os.fspath(path), garbage=3, deflate=True)
        out.close()
        files.append(os.fspath(path))
    doc.close()
    return {"files": files}


# ---- export -----------------------------------------------------------------------------

def _markdown(doc: pymupdf.Document, pages0: list[int]) -> str:
    """Simple structure-aware Markdown: headings by font size, bold/italic, paragraphs."""
    sizes: Counter = Counter()
    blocks_by_page = []
    for pno in pages0:
        blocks = [b for b in doc[pno].get_text("dict", flags=textlayer.FLAGS, sort=True)["blocks"] if b.get("type", 0) == 0]
        blocks_by_page.append(blocks)
        for b in blocks:
            for l in b["lines"]:
                for s in l["spans"]:
                    sizes[round(s["size"])] += len(s["text"].strip())
    body = sizes.most_common(1)[0][0] if sizes else 11
    heads = sorted({s for s in sizes if s >= body * 1.18}, reverse=True)[:4]
    out = []
    for blocks in blocks_by_page:
        for b in blocks:
            lines = []
            bsize = max((round(s["size"]) for l in b["lines"] for s in l["spans"] if s["text"].strip()), default=body)
            for l in b["lines"]:
                parts = []
                for s in l["spans"]:
                    t = s["text"]
                    if not t.strip():
                        parts.append(t)
                        continue
                    t = re.sub(r"([\\`*_\[\]#])", r"\\\1", t)
                    lead, core, trail = re.match(r"(\s*)(.*?)(\s*)$", t, re.S).groups()
                    if bsize not in heads:
                        if textlayer.is_bold(s) and textlayer.is_italic(s):
                            core = f"***{core}***"
                        elif textlayer.is_bold(s):
                            core = f"**{core}**"
                        elif textlayer.is_italic(s):
                            core = f"*{core}*"
                    parts.append(lead + core + trail)
                line = "".join(parts).strip()
                if line:
                    lines.append(line)
            if not lines:
                continue
            text = " ".join(lines)
            text = re.sub(r"(\w)- (\w)", r"\1\2", text)
            text = re.sub(r"^\\?[•●▪◦‣\-–]\s*", "- ", text)
            if bsize in heads:
                text = "#" * (heads.index(bsize) + 1) + " " + text
            out.append(text)
        out.append("")
    return "\n\n".join(x for x in out if x is not None).strip() + "\n"


def export(src: str, stem: str, fmt: str, pages, dpi, quality, out_dir, out_path) -> dict:
    doc = pymupdf.open(src)
    pages0 = parse_pages(pages, doc.page_count)
    files = []
    if fmt in ("png", "jpeg", "jpg"):
        folder = check_dir(out_dir, "Output folder")
        dpi = num({"dpi": dpi}, "dpi", default=150, lo=18, hi=1200)
        quality = num({"quality": quality}, "quality", default=90, lo=1, hi=100, integer=True)
        ext = "png" if fmt == "png" else "jpg"
        for pno in pages0:
            pix = doc[pno].get_pixmap(matrix=pymupdf.Matrix(dpi / 72, dpi / 72), alpha=False)
            pix.set_dpi(int(round(dpi)), int(round(dpi)))
            path = unique_path(folder, f"{stem} - page {pno + 1}.{ext}")
            if ext == "png":
                pix.save(os.fspath(path))
            else:
                path.write_bytes(pix.tobytes("jpeg", jpg_quality=quality))
            files.append(os.fspath(path))
    elif fmt in ("txt", "md"):
        dest = check_out_path(out_path, (f".{fmt}", ".markdown") if fmt == "md" else (".txt",))
        if fmt == "txt":
            text = "\n\n".join(doc[p].get_text("text", flags=textlayer.FLAGS, sort=True).rstrip() for p in pages0) + "\n"
        else:
            text = _markdown(doc, pages0)
        tmp = dest.with_name(f".{dest.name}.tmp")
        tmp.write_text(text, encoding="utf-8")
        replace_into(tmp, dest)
        files.append(os.fspath(dest))
    elif fmt == "docx":
        dest = check_out_path(out_path, (".docx",))
        try:
            from pdf2docx import Converter
        except ImportError:
            raise ApiError(501, "Word export isn't installed (pdf2docx).", "docx_unavailable") from None
        logging.getLogger().setLevel(logging.ERROR)
        tmp = dest.with_name(f".{dest.name}.tmp.docx")
        cv = Converter(src)
        try:
            cv.convert(os.fspath(tmp), pages=pages0)
        finally:
            cv.close()
        replace_into(tmp, dest)
        files.append(os.fspath(dest))
    else:
        raise ApiError(400, "format must be png, jpeg, txt, md or docx.")
    doc.close()
    return {"files": files}


# ---- search -----------------------------------------------------------------------------

def search(src: str, q: str, regex: bool, case: bool, whole: bool, wrap: bool = False,
           first: int = 0, last: int | None = None) -> dict:
    """Matches on pages first..last-1 (0-based), over line breaks too with `wrap`; the
    server splits big documents into chunks and searches them in parallel."""
    rx = textlayer.compile_query(q, regex, case, whole)
    doc = pymupdf.open(src)
    matches = []
    for pno in range(first, min(last if last is not None else doc.page_count, doc.page_count)):
        page = doc[pno]
        left = textlayer.MAX_MATCHES - len(matches)
        found = (textlayer.find_wrapped(page, rx, left) if wrap else
                 [(m.m.group(0), [m]) for m in textlayer.find_matches(page, rx, left)])
        for text, parts in found:
            matches.append({"page": pno + 1, "text": text, "rects": [as_list(rect_to_pdf(page, m.rect)) for m in parts]})
        if len(matches) >= textlayer.MAX_MATCHES:
            break
    doc.close()
    return {"count": len(matches), "matches": matches}


__all__ = ["prepare_open", "save_rewrite", "extract", "merge", "images_to_pdf", "split", "export", "search",
           "check_file", "plural", "info_of"]
