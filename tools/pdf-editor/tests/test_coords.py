"""PDF user space <-> PyMuPDF page space, on awkward pages."""
import io

import pikepdf
import pymupdf
import pytest

from app import coords
from conftest import cur_pdf, op, open_doc

BLUE = [150, 250, 190, 270]          # PDF user space rect drawn on every page
TEXT_AT = (150, 300)                  # baseline origin of "HELLO" in PDF user space

PAGES = [  # (MediaBox, CropBox, Rotate)
    ([0, 0, 612, 792], None, 0),
    ([100, 100, 712, 892], None, 0),                   # MediaBox not at (0,0)
    ([0, 0, 612, 792], [100, 200, 500, 700], 0),       # CropBox smaller than MediaBox
    ([0, 0, 612, 792], None, 90),                      # /Rotate 90
    ([50, 60, 662, 852], [100, 200, 500, 700], 90),    # all of the above
    ([0, 0, 612, 792], [100, 200, 500, 700], 270),
]


def boxes_pdf(path=None) -> bytes:
    pdf = pikepdf.new()
    font = pdf.make_indirect(pikepdf.Dictionary(Type=pikepdf.Name.Font, Subtype=pikepdf.Name.Type1,
                                                BaseFont=pikepdf.Name.Helvetica))
    x0, y0, x1, y1 = BLUE
    content = (f"BT /F1 20 Tf {TEXT_AT[0]} {TEXT_AT[1]} Td (HELLO) Tj ET "
               f"0 0 1 rg {x0} {y0} {x1 - x0} {y1 - y0} re f").encode()
    for mb, cb, rot in PAGES:
        pg = pikepdf.Dictionary(Type=pikepdf.Name.Page, MediaBox=pikepdf.Array(mb),
                                Resources=pikepdf.Dictionary(Font=pikepdf.Dictionary(F1=font)),
                                Contents=pdf.make_stream(content))
        if cb:
            pg.CropBox = pikepdf.Array(cb)
        if rot:
            pg.Rotate = rot
        pdf.pages.append(pikepdf.Page(pg))
    b = io.BytesIO()
    pdf.save(b)
    if path:
        path.write_bytes(b.getvalue())
    return b.getvalue()


@pytest.fixture(scope="module")
def doc():
    return pymupdf.open("pdf", boxes_pdf())


@pytest.mark.parametrize("i", range(len(PAGES)))
def test_rect_maps_to_drawn_position(doc, i):
    page = doc[i]
    drawn = [d["rect"] for d in page.get_drawings()][0]
    assert tuple(coords.rect_to_page(page, BLUE)) == pytest.approx(tuple(drawn), abs=0.01)
    assert tuple(coords.rect_to_pdf(page, drawn)) == pytest.approx(tuple(BLUE), abs=0.01)


@pytest.mark.parametrize("i", range(len(PAGES)))
def test_text_origin_round_trip(doc, i):
    page = doc[i]
    span = page.get_text("dict")["blocks"][0]["lines"][0]["spans"][0]
    assert tuple(coords.point_to_pdf(page, span["origin"])) == pytest.approx(TEXT_AT, abs=0.01)


@pytest.mark.parametrize("i", [0, 1, 2])
def test_matches_pymupdf_matrix_when_unrotated(doc, i):
    page = doc[i]
    assert tuple(coords.pdf_to_page(page)) == pytest.approx(tuple(page.transformation_matrix))


def test_crop_box_pdf(doc):
    assert coords.crop_box_pdf(doc[2]) == pymupdf.Rect(100, 200, 500, 700)
    assert coords.crop_box_pdf(doc[1]) == pymupdf.Rect(100, 100, 712, 892)
    assert coords.crop_box_pdf(doc[4]) == pymupdf.Rect(100, 200, 500, 700)


def test_api_text_and_redact_use_pdf_space(client, tmp_path):
    path = tmp_path / "boxes.pdf"
    boxes_pdf(path)
    d = open_doc(client, path)
    assert [p["rotation"] for p in d["pages"]] == [0, 0, 0, 90, 90, 270]
    assert d["pages"][2] == {"w": 400.0, "h": 500.0, "rotation": 0}
    assert d["pages"][4] == {"w": 500.0, "h": 400.0, "rotation": 90}
    for n in range(1, len(PAGES) + 1):
        t = client.get(f"/api/docs/{d['id']}/text/{n}").json()
        bbox = t["lines"][0]["bbox"]
        assert bbox[0] == pytest.approx(150, abs=0.5) and bbox[1] < 300 < bbox[3], (n, bbox)
    # redacting the blue box (PDF space) on every page removes it, nothing else
    op(client, d, "redact", areas=[{"page": n, "rect": BLUE} for n in range(1, len(PAGES) + 1)], fill="#ffffff")
    pdf = cur_pdf(client, d)
    for page in pdf:
        assert not [x for x in page.get_drawings() if x.get("fill") == (0.0, 0.0, 1.0)], page.number
        assert "HELLO" in page.get_text()
