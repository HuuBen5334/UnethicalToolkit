"""PDF user space <-> PyMuPDF page space.

The API speaks PDF user space: points, origin bottom-left, unrotated, in the page's
own coordinate system (MediaBox/CropBox offsets included), like pdf.js.
PyMuPDF speaks "page space": unrotated, origin at the top-left of the CropBox, y down.
(get_text, search_for, annotations and our write helpers all use that space.)

The map is x' = x - crop.x0, y' = crop.y1 - y. That is what
`page.transformation_matrix` returns for unrotated pages; for rotated pages whose
CropBox is offset PyMuPDF's property is wrong, so it's computed here instead.
"""
from __future__ import annotations

import pymupdf


def crop_box_pdf(page: pymupdf.Page) -> pymupdf.Rect:
    """The visible box (CropBox ∩ MediaBox) in PDF user space."""
    cb, mb = page.cropbox, page.mediabox
    return pymupdf.Rect(cb.x0, mb.y1 - cb.y1, cb.x1, mb.y1 - cb.y0)


def pdf_to_page(page: pymupdf.Page) -> pymupdf.Matrix:
    cb, mb = page.cropbox, page.mediabox
    return pymupdf.Matrix(1, 0, 0, -1, -cb.x0, mb.y1 - cb.y0)


def page_to_pdf(page: pymupdf.Page) -> pymupdf.Matrix:
    return ~pdf_to_page(page)


def rect_to_page(page: pymupdf.Page, r) -> pymupdf.Rect:
    return (pymupdf.Rect(r) * pdf_to_page(page)).normalize()


def rect_to_pdf(page: pymupdf.Page, r) -> pymupdf.Rect:
    return (pymupdf.Rect(r) * page_to_pdf(page)).normalize()


def point_to_page(page: pymupdf.Page, p) -> pymupdf.Point:
    return pymupdf.Point(p) * pdf_to_page(page)


def point_to_pdf(page: pymupdf.Page, p) -> pymupdf.Point:
    return pymupdf.Point(p) * page_to_pdf(page)


def as_list(r, nd: int = 2) -> list[float]:
    r = pymupdf.Rect(r)
    return [round(r.x0, nd), round(r.y0, nd), round(r.x1, nd), round(r.y1, nd)]
