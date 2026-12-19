"""Shared fixtures. Each session uses a throwaway data folder (under the temp dir) and port 47668.
All test PDFs are generated here with PyMuPDF/Pillow; no binary fixtures."""
from __future__ import annotations

import io
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SESSION_TMP = Path(tempfile.mkdtemp(prefix="pdfe-tests-"))
os.environ["WORKBENCH_DATA_DIR"] = str(SESSION_TMP / "data")
os.environ["PORT"] = "47668"
os.environ.setdefault("PDF_EDITOR_WORKERS", "3")

import pymupdf  # noqa: E402
import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402

BASE = "http://127.0.0.1:47668"


def _arial() -> str:
    """Arial from this computer's fonts ("" if it has none)."""
    cands = ["/System/Library/Fonts/Supplemental/Arial.ttf", "/Library/Fonts/Arial.ttf",
             os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts", "arial.ttf"),
             "/usr/share/fonts/truetype/msttcorefonts/Arial.ttf"]
    return next((c for c in cands if os.path.isfile(c)), "")


ARIAL = _arial()
RAW = {"X-PDF-Editor": "1"}


@pytest.fixture(scope="session")
def client():
    with TestClient(create_app(), base_url=BASE) as c:
        yield c


# ---- PDF makers --------------------------------------------------------------------------

def text_pdf(path: Path, pages: list[list[str]], size: float = 12, fontfile: str | None = None,
             subset: bool = False, gap: float = 18) -> Path:
    doc = pymupdf.open()
    for lines in pages:
        p = doc.new_page(width=612, height=792)
        kw = {"fontsize": size}
        if fontfile:
            p.insert_font(fontname="F1", fontfile=fontfile)
            kw["fontname"] = "F1"
        y = 72
        for ln in lines:
            p.insert_text((72, y), ln, **kw)
            y += gap
    if subset:
        doc.subset_fonts()
    doc.save(path)
    return path


def numbered_pdf(path: Path, n: int, toc: list | None = None) -> Path:
    return text_pdf(path, [[f"Page {i + 1}"] for i in range(n)]) if not toc else _with_toc(path, n, toc)


def _with_toc(path, n, toc):
    doc = pymupdf.open()
    for i in range(n):
        doc.new_page().insert_text((72, 72), f"Page {i + 1}", fontsize=12)
    doc.set_toc(toc)
    doc.save(path)
    return path


def png_bytes(w=200, h=100, color=(255, 0, 0), fmt="PNG", noise=False, exif_orientation=None) -> bytes:
    from PIL import Image
    im = Image.effect_noise((w, h), 80).convert("RGB") if noise else Image.new("RGB", (w, h), color)
    b = io.BytesIO()
    kw = {}
    if exif_orientation:
        ex = Image.Exif()
        ex[0x0112] = exif_orientation
        kw["exif"] = ex.tobytes()
    im.save(b, fmt, **kw)
    return b.getvalue()


def page_texts(path) -> list[str]:
    with pymupdf.open(path) as d:
        return [p.get_text().strip() for p in d]


# ---- API helpers -------------------------------------------------------------------------

def open_doc(client, path, **kw) -> dict:
    r = client.post("/api/docs/open", json={"path": str(path), **kw})
    assert r.status_code == 200, r.text
    return r.json()


def op(client, doc, name, expect=200, **args) -> dict:
    r = client.post(f"/api/docs/{doc['id']}/op", json={"op": name, "args": args})
    assert r.status_code == expect, r.text
    return r.json()


def cur(client, doc) -> dict:
    r = client.get(f"/api/docs/{doc['id']}")
    assert r.status_code == 200, r.text
    return r.json()


def cur_pdf(client, doc) -> pymupdf.Document:
    return pymupdf.open(cur(client, doc)["current_file"])
