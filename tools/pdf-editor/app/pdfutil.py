"""Small shared helpers: opening/validating PDFs, document info, saving versions,
argument parsing, fast file copies, and image loading."""
from __future__ import annotations

import ctypes
import ctypes.util
import hashlib
import io
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import pymupdf

from .errors import ApiError

pymupdf.TOOLS.mupdf_display_errors(False)
pymupdf.TOOLS.mupdf_display_warnings(False)

# ---- files -------------------------------------------------------------------

_libc = None
if sys.platform == "darwin":
    try:
        _libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
    except OSError:
        _libc = None


def fast_copy(src: str | Path, dst: str | Path) -> None:
    """Copy a file; an instant copy-on-write clone on APFS when possible."""
    src, dst = os.fspath(src), os.fspath(dst)
    try:
        os.unlink(dst)
    except FileNotFoundError:
        pass
    if _libc is not None:
        if _libc.clonefile(os.fsencode(src), os.fsencode(dst), 0) == 0:
            return
    shutil.copyfile(src, dst)


def disk_id(path: str | Path) -> dict:
    """What identifies a file's contents on disk."""
    with open(path, "rb") as f:
        sha = hashlib.file_digest(f, "sha256").hexdigest()
        st = os.fstat(f.fileno())
    return {"mtime_ns": st.st_mtime_ns, "size": st.st_size, "sha256": sha}


def temp_beside(dest: Path) -> Path:
    """A temp file name in dest's folder (so os.replace is atomic)."""
    return dest.parent / f".{dest.name}.{secrets.token_hex(4)}.tmp"


_replace = os.replace       # (tests stand in a failing one)


def replace_into(tmp: str | Path, dest: str | Path, check=None) -> None:
    """Atomically put `tmp` in place of `dest` (os.replace), for files the user sees.

    On Windows a file that another app has open (Acrobat, Word, a preview) or that is
    read-only can't be replaced; say so clearly instead of a bare PermissionError.
    A virus scanner or the search indexer may hold a new file for a moment: retry.
    `check()` runs before every try and may raise to leave `dest` alone."""
    tries = 6 if sys.platform == "win32" else 1
    for i in range(tries):
        try:
            if check:
                check()
            _replace(tmp, dest)
            return
        except PermissionError:
            if i + 1 < tries:
                time.sleep(0.15 * (i + 1))
                continue
            try:
                os.unlink(tmp)
            except OSError:
                pass
            name = Path(dest).name
            raise ApiError(409, f"Couldn't write “{name}”: it's open in another app, read-only, or in a folder you "
                                "can't write to. Close it in the other app (or choose another name) and try again.",
                           "file_locked") from None


def is_pdf_file(path: str | Path) -> bool:
    try:
        with open(path, "rb") as f:
            return b"%PDF" in f.read(1024)
    except OSError:
        return False


def check_file(path, what: str = "File") -> Path:
    if not isinstance(path, str) or not path.strip():
        raise ApiError(400, f"{what} path is missing.")
    p = Path(path).expanduser()
    if not p.is_absolute():
        raise ApiError(400, f"{what} path must be absolute: {path}")
    if not p.is_file():
        raise ApiError(400, f"{what} not found: {p}", "not_found")
    return p


def check_dir(path, what: str = "Folder") -> Path:
    if not isinstance(path, str) or not path.strip():
        raise ApiError(400, f"{what} is missing.")
    p = Path(path).expanduser()
    if not p.is_absolute() or not p.is_dir():
        raise ApiError(400, f"{what} not found: {path}", "not_found")
    return p


def check_out_path(path, exts: tuple[str, ...], what: str = "Output file") -> Path:
    if not isinstance(path, str) or not path.strip():
        raise ApiError(400, f"{what} path is missing.")
    p = Path(path).expanduser()
    if not p.is_absolute():
        raise ApiError(400, f"{what} path must be absolute: {path}")
    if p.suffix.lower() not in exts:
        raise ApiError(400, f"{what} must end in {' or '.join(exts)}: {p.name}")
    if not p.parent.is_dir():
        raise ApiError(400, f"Folder not found: {p.parent}", "not_found")
    if p.is_dir():
        raise ApiError(400, f"That's a folder: {p}")
    return p


def unique_path(folder: Path, name: str) -> Path:
    """folder/name, or 'name (2)' etc. if that exists. Never overwrites."""
    name = safe_name(name)
    p = folder / name
    stem, ext = Path(name).stem, Path(name).suffix
    n = 2
    while p.exists():
        p = folder / f"{stem} ({n}){ext}"
        n += 1
    return p


WIN_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)$", re.I)


def safe_name(name: str, limit: int = 120) -> str:
    """A file name that is valid on macOS and Windows."""
    name = re.sub(r'[/\\:*?"<>|\x00-\x1f]', "-", name).strip(" .") or "Untitled"
    if WIN_RESERVED.match(name.split(".")[0]):
        name = "_" + name
    if len(name) > limit:
        stem, ext = Path(name).stem, Path(name).suffix
        name = stem[: limit - len(ext)].rstrip() + ext
    return name


# ---- opening -----------------------------------------------------------------

def open_pdf(path: str | Path, password: str | None = None, name: str | None = None) -> tuple[pymupdf.Document, int]:
    """Open a PDF for reading. Returns (doc, auth) where auth is PyMuPDF's
    authenticate() result (0 when no password was needed).
    Raises 400 not_pdf, 401 password_required."""
    name = name or Path(path).name
    if not is_pdf_file(path):
        raise ApiError(400, f"“{name}” isn't a PDF.", "not_pdf")
    try:
        doc = pymupdf.open(os.fspath(path), filetype="pdf")
    except Exception as e:  # noqa: BLE001 - mupdf raises various types
        raise ApiError(400, f"“{name}” can't be read as a PDF ({e}).", "not_pdf") from None
    auth = 0
    if doc.needs_pass:
        if not password:
            raise ApiError(401, f"“{name}” is password-protected.", "password_required")
        auth = doc.authenticate(password)
        if not auth:
            raise ApiError(401, f"Wrong password for “{name}”.", "password_required")
    if doc.page_count < 1:
        raise ApiError(400, f"“{name}” has no pages.", "not_pdf")
    return doc, auth


def doc_info(doc: pymupdf.Document) -> dict:
    """Everything the Doc JSON needs that comes from the PDF itself."""
    pages = []
    for page in doc:
        r = page.rect
        pages.append({"w": round(r.width, 2), "h": round(r.height, 2), "rotation": page.rotation % 360})
    md = doc.metadata or {}
    meta = {k: (md.get(k) or "") for k in ("title", "author", "subject", "keywords", "creator", "producer")}
    try:
        outline = [[int(l), str(t), int(p)] for l, t, p, *_ in doc.get_toc(simple=True)]
    except Exception:  # noqa: BLE001
        outline = []
    try:
        sig = doc.get_sigflags()
    except Exception:  # noqa: BLE001
        sig = -1
    try:
        forms = bool(doc.is_form_pdf)
    except Exception:  # noqa: BLE001
        forms = False
    return {
        "page_count": doc.page_count,
        "pages": pages,
        "metadata": meta,
        "outline": outline,
        "has_signatures": sig > 0 and bool(sig & 1),
        "has_forms": forms,
    }


def save_version(doc: pymupdf.Document, dst: str | Path) -> None:
    """Write a working version: fast cleanup (unused objects dropped), streams compressed."""
    dst = Path(dst)
    tmp = dst.with_suffix(".part")
    doc.save(os.fspath(tmp), garbage=1, deflate=True, encryption=pymupdf.PDF_ENCRYPT_NONE)
    os.replace(tmp, dst)


# ---- arguments ---------------------------------------------------------------

def parse_color(value, default: str = "#000000") -> tuple[float, float, float]:
    value = value or default
    m = re.fullmatch(r"#?([0-9a-fA-F]{6})", str(value).strip())
    if not m:
        raise ApiError(400, f"Bad color {value!r}: use #rrggbb.")
    v = int(m.group(1), 16)
    return ((v >> 16) & 255) / 255, ((v >> 8) & 255) / 255, (v & 255) / 255


def hex_color(v: int) -> str:
    return f"#{int(v) & 0xFFFFFF:06x}"


def num(args: dict, key: str, default=None, lo=None, hi=None, integer: bool = False):
    v = args.get(key, default)
    if v is None:
        v = default
    if v is None:
        raise ApiError(400, f"Missing “{key}”.")
    try:
        v = int(v) if integer and float(v) == int(float(v)) else float(v)
    except (TypeError, ValueError):
        raise ApiError(400, f"“{key}” must be a number.") from None
    if integer and not isinstance(v, int):
        raise ApiError(400, f"“{key}” must be a whole number.")
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise ApiError(400, f"“{key}” must be between {lo} and {hi}.")
    return v


def parse_ranges(spec: str, n: int) -> list[list[int]]:
    """'1-3,4,7-' -> [[0,1,2],[3],[6..n-1]] (0-based). Reversed ranges count down."""
    out = []
    for part in str(spec).replace(" ", "").split(","):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)?(?:(-)(\d+)?)?", part)
        if not m or (m.group(1) is None and m.group(3) is None):
            raise ApiError(400, f"Bad page range “{part}”. Use e.g. 1-3,5,8-")
        a = int(m.group(1)) if m.group(1) else 1
        b = (int(m.group(3)) if m.group(3) else n) if m.group(2) else a
        for x in (a, b):
            if not 1 <= x <= n:
                raise ApiError(400, f"Page {x} is out of range (1-{n}).")
        step = 1 if b >= a else -1
        out.append(list(range(a - 1, b - 1 + step, step)))
    if not out:
        raise ApiError(400, "No pages given.")
    return out


def parse_pages(pages, n: int, *, keep_order: bool = False, name: str = "pages") -> list[int]:
    """1-based list / range string / None (all) -> 0-based list without duplicates."""
    if pages is None:
        return list(range(n))
    if isinstance(pages, str):
        pages = [p + 1 for r in parse_ranges(pages, n) for p in r]
    if isinstance(pages, (int, float)) and not isinstance(pages, bool):
        pages = [pages]
    if not isinstance(pages, list):
        raise ApiError(400, f"“{name}” must be a list of page numbers.")
    out, seen = [], set()
    for p in pages:
        if isinstance(p, bool) or not isinstance(p, (int, float)) or int(p) != p:
            raise ApiError(400, f"Bad page number {p!r} in “{name}”.")
        p = int(p)
        if not 1 <= p <= n:
            raise ApiError(400, f"Page {p} is out of range (1-{n}).")
        if p - 1 not in seen:
            seen.add(p - 1)
            out.append(p - 1)
    if not out:
        raise ApiError(400, f"No pages selected in “{name}”.")
    return out if keep_order else sorted(out)


def page_index(args: dict, doc: pymupdf.Document, key: str = "page") -> int:
    p = num(args, key, integer=True)
    if not 1 <= p <= doc.page_count:
        raise ApiError(400, f"Page {p} is out of range (1-{doc.page_count}).")
    return p - 1


def compact_ranges(pages0: list[int]) -> str:
    """[0,1,2,4] -> '1-3,5'"""
    s = sorted(set(pages0))
    out, i = [], 0
    while i < len(s):
        j = i
        while j + 1 < len(s) and s[j + 1] == s[j] + 1:
            j += 1
        out.append(f"{s[i] + 1}" if i == j else f"{s[i] + 1}-{s[j] + 1}")
        i = j + 1
    return ",".join(out)


def runs(pages0: list[int]) -> list[tuple[int, int]]:
    """Ordered 0-based pages -> [(from, to)] runs of consecutive ascending pages."""
    out = []
    for p in pages0:
        if out and p == out[-1][1] + 1:
            out[-1] = (out[-1][0], p)
        else:
            out.append((p, p))
    return out


def plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else (many or word + 's')}"


def normalize_toc(toc: list) -> list[list]:
    """Make a TOC acceptable to set_toc: starts at level 1, never jumps a level."""
    out, prev = [], 0
    for item in toc:
        lvl, title, page = int(item[0]), str(item[1]), int(item[2])
        lvl = max(1, min(lvl, prev + 1))
        out.append([lvl, title, page])
        prev = lvl
    return out


# ---- writing upright on rotated pages ------------------------------------------

@contextmanager
def upright(page: pymupdf.Page):
    """For adding content that must look upright on the displayed (rotated) page.

    Yields (rot, m): map displayed coordinates (page.rect space) through `m` and pass
    rotate=rot to insert_text/insert_textbox/insert_image/show_pdf_page. Inside the
    block the page is temporarily unrotated, which also sidesteps PyMuPDF's wrong
    transformation matrix on rotated pages with an offset CropBox."""
    rot = page.rotation % 360
    m = page.derotation_matrix
    if rot:
        page.set_rotation(0)
    try:
        yield rot, m
    finally:
        if rot:
            page.set_rotation(rot)


# ---- images ------------------------------------------------------------------

_EXIF_ROT = {3: 180, 6: 270, 8: 90}   # insert_image rotate= (counter-clockwise) per EXIF orientation
NATIVE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff", ".jp2", ".jpx", ".jxr", ".pnm", ".pbm", ".pgm", ".ppm"}


def load_image(path: str | Path) -> dict:
    """Read an image for embedding. Returns {data, rotate, w, h, dpi}: w/h in pixels
    as displayed (after EXIF orientation). JPEGs are embedded as-is (no recompression);
    HEIC etc. go through macOS `sips`, WebP etc. through Pillow."""
    from PIL import Image, ImageOps

    p = check_file(path, "Image")
    ext = p.suffix.lower()
    data = p.read_bytes()
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Exception:  # noqa: BLE001
        im = None
    if im is None:
        # HEIC/HEIF and other formats Pillow can't read: convert with sips (built into macOS).
        if sys.platform != "darwin":
            raise ApiError(400, f"Unsupported or unreadable image: {p.name}. Convert it to JPEG or PNG first.")
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "img.jpg"
            r = subprocess.run(["/usr/bin/sips", "-s", "format", "jpeg", "-s", "formatOptions", "92",
                                os.fspath(p), "--out", os.fspath(out)], capture_output=True, timeout=120)
            if r.returncode != 0 or not out.exists():
                raise ApiError(400, f"Unsupported or unreadable image: {p.name}")
            data = out.read_bytes()
        im = Image.open(io.BytesIO(data))
        ext = ".jpg"
    dpi = im.info.get("dpi", (0, 0))[0] or 0
    try:
        orient = im.getexif().get(0x0112, 1)
    except Exception:  # noqa: BLE001
        orient = 1
    rotate = 0
    w, h = im.size
    native = ext in NATIVE_EXT and im.format in {"JPEG", "PNG", "GIF", "BMP", "TIFF", "JPEG2000", "PPM"}
    if orient in _EXIF_ROT and native:
        rotate = _EXIF_ROT[orient]
        if rotate in (90, 270):
            w, h = h, w
    elif orient not in (1, None) or not native:
        lossless = im.format in ("PNG", "GIF", "BMP", "TIFF", "PPM") or im.mode in ("RGBA", "LA", "P", "1")
        im = ImageOps.exif_transpose(im)
        w, h = im.size
        buf = io.BytesIO()
        if lossless:
            im.save(buf, "PNG")
        else:
            im.convert("RGB").save(buf, "JPEG", quality=92)
        data = buf.getvalue()
    return {"data": data, "rotate": rotate, "w": w, "h": h, "dpi": float(dpi)}
