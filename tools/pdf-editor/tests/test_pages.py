"""Page ops, extract, split, merge, images -> PDF, export."""
import os
import zipfile

import pymupdf
import pytest
from PIL import Image

from conftest import cur_pdf, numbered_pdf, op, open_doc, page_texts, png_bytes, text_pdf


def texts(client, d):
    return [p.get_text().strip() for p in cur_pdf(client, d)]


def test_rotate(client, tmp_path):
    d = open_doc(client, numbered_pdf(tmp_path / "r.pdf", 3))
    op(client, d, "rotate", pages=[1, 3], angle=90)
    r = op(client, d, "rotate", pages=[1], angle=-90)["doc"]
    assert [p["rotation"] for p in r["pages"]] == [0, 0, 90]
    assert r["pages"][2] == {"w": 792.0, "h": 612.0, "rotation": 90}
    with cur_pdf(client, d) as x:
        assert x[2].rotation == 90 and int(x.xref_get_key(x[2].xref, "Rotate")[1]) == 90
    assert [p["rotation"] for p in op(client, d, "rotate", angle=180)["doc"]["pages"]] == [180, 180, 270]


def test_delete_reorder_move_duplicate(client, tmp_path):
    d = open_doc(client, numbered_pdf(tmp_path / "p.pdf", 5))
    op(client, d, "delete", pages=[2, 4])
    assert texts(client, d) == ["Page 1", "Page 3", "Page 5"]
    op(client, d, "reorder", order=[3, 1, 2])
    assert texts(client, d) == ["Page 5", "Page 1", "Page 3"]
    op(client, d, "reorder", expect=400, order=[1, 1, 2])
    op(client, d, "move", pages=[1], to=4)                       # to the end
    assert texts(client, d) == ["Page 1", "Page 3", "Page 5"]
    op(client, d, "move", pages=[3, 2], to=1)                    # in the given order, before page 1
    assert texts(client, d) == ["Page 5", "Page 3", "Page 1"]
    op(client, d, "duplicate", pages=[1, 3])
    assert texts(client, d) == ["Page 5", "Page 5", "Page 3", "Page 1", "Page 1"]
    # copies are independent pages, not the same object twice
    op(client, d, "rotate", pages=[2], angle=90)
    assert [p.rotation for p in cur_pdf(client, d)] == [0, 90, 0, 0, 0]


def test_insert_blank_and_file(client, tmp_path):
    d = open_doc(client, numbered_pdf(tmp_path / "a.pdf", 2))
    r = op(client, d, "insert_blank", after=1, count=2)["doc"]
    assert r["page_count"] == 4 and texts(client, d) == ["Page 1", "", "", "Page 2"]
    assert r["pages"][1]["w"] == 612 and r["pages"][1]["h"] == 792
    r = op(client, d, "insert_blank", after=0, size=[300, 400])["doc"]
    assert r["pages"][0] == {"w": 300.0, "h": 400.0, "rotation": 0}
    other = text_pdf(tmp_path / "o.pdf", [["Other A"], ["Other B"], ["Other C"]])
    op(client, d, "insert_file", after=5, path=str(other), pages=[3, 1])
    assert texts(client, d)[-2:] == ["Other C", "Other A"]
    op(client, d, "insert_file", after=0, path=str(other))
    assert texts(client, d)[:3] == ["Other A", "Other B", "Other C"]
    assert cur_pdf(client, d).page_count == 10
    op(client, d, "insert_file", expect=400, after=0, path=str(tmp_path / "missing.pdf"))


def test_crop(client, tmp_path):
    d = open_doc(client, numbered_pdf(tmp_path / "c.pdf", 2))
    r = op(client, d, "crop", pages=[1], rect=[50, 100, 550, 700])["doc"]
    assert r["pages"][0] == {"w": 500.0, "h": 600.0, "rotation": 0}
    with cur_pdf(client, d) as x:
        assert x.xref_get_key(x[0].xref, "CropBox")[1] == "[50 100 550 700]"
    r = op(client, d, "crop", pages=[1], margins={"top": 10, "right": 20, "bottom": 30, "left": 40})["doc"]
    with cur_pdf(client, d) as x:
        assert x.xref_get_key(x[0].xref, "CropBox")[1] == "[90 130 530 690]"
    # margins follow what the user sees on a rotated page: displayed top = unrotated left (x0)
    op(client, d, "rotate", pages=[2], angle=90)
    op(client, d, "crop", pages=[2], margins={"top": 10})
    with cur_pdf(client, d) as x:
        assert x.xref_get_key(x[1].xref, "CropBox")[1] == "[10 0 612 792]"
    op(client, d, "crop", expect=400, pages=[1], margins={"top": 900})


def test_extract(client, tmp_path):
    d = open_doc(client, numbered_pdf(tmp_path / "Book.pdf", 6))
    r = client.post(f"/api/docs/{d['id']}/extract", json={"pages": [2, 3, 4]}).json()
    assert r["name"] == "Book (pages 2-4).pdf" and r["path"] is None and r["page_count"] == 3
    assert page_texts(r["current_file"]) == ["Page 2", "Page 3", "Page 4"]
    r = client.post(f"/api/docs/{d['id']}/extract", json={"pages": [6]}).json()
    assert r["name"] == "Book (page 6).pdf"


def test_split(client, tmp_path):
    toc = [[1, "Intro", 1], [1, "Part: One", 3], [2, "Sub", 4], [1, "End", 6]]
    d = open_doc(client, numbered_pdf(tmp_path / "S.pdf", 7, toc=toc))
    out = tmp_path / "out"
    out.mkdir()
    r = client.post(f"/api/docs/{d['id']}/split", json={"mode": "every", "value": 3, "out_dir": str(out)}).json()
    assert [os.path.basename(p) for p in r["files"]] == ["S - part 1.pdf", "S - part 2.pdf", "S - part 3.pdf"]
    assert [len(page_texts(f)) for f in r["files"]] == [3, 3, 1]
    r = client.post(f"/api/docs/{d['id']}/split", json={"mode": "ranges", "value": "1-2,5,6-7", "out_dir": str(out)}).json()
    assert [page_texts(f) for f in r["files"]] == [["Page 1", "Page 2"], ["Page 5"], ["Page 6", "Page 7"]]
    assert r["files"][0].endswith("S - part 1 (2).pdf")             # never overwrites
    r = client.post(f"/api/docs/{d['id']}/split", json={"mode": "bookmarks", "value": 1, "out_dir": str(out)}).json()
    names = [os.path.basename(f) for f in r["files"]]
    assert names == ["S - Intro.pdf", "S - Part- One.pdf", "S - End.pdf"]
    assert [len(page_texts(f)) for f in r["files"]] == [2, 3, 2]
    with pymupdf.open(r["files"][1]) as x:
        assert x.get_toc() == [[1, "Part: One", 1], [2, "Sub", 2]]
    assert client.post(f"/api/docs/{d['id']}/split", json={"mode": "every", "value": 2, "out_dir": "/nope"}).status_code == 400


def test_merge(client, tmp_path):
    a = open_doc(client, numbered_pdf(tmp_path / "a.pdf", 2, toc=[[1, "A", 1]]))
    b = text_pdf(tmp_path / "b.pdf", [["B1"], ["B2"], ["B3"]])
    r = client.post("/api/merge", json={"items": [{"doc_id": a["id"]}, {"path": str(b), "pages": [3, 1]}]})
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["name"] == "Merged.pdf" and m["path"] is None and m["page_count"] == 4
    assert page_texts(m["current_file"]) == ["Page 1", "Page 2", "B3", "B1"]
    assert m["outline"] == [[1, "A", 1]]
    assert client.post("/api/merge", json={"items": [{"path": str(tmp_path / "zz.pdf")}]}).status_code == 400
    assert client.post("/api/merge", json={"items": []}).status_code == 400


def test_images_to_pdf(client, tmp_path):
    (tmp_path / "a.png").write_bytes(png_bytes(200, 100))
    (tmp_path / "b.jpg").write_bytes(png_bytes(300, 150, (0, 0, 255), "JPEG", exif_orientation=6))   # portrait as shown
    r = client.post("/api/convert/images", json={"paths": [str(tmp_path / "a.png"), str(tmp_path / "b.jpg")],
                                                  "page_size": "fit", "margin": 0})
    assert r.status_code == 200, r.text
    m = r.json()
    assert m["name"] == "Images.pdf" and m["page_count"] == 2
    assert m["pages"][0] == {"w": 200.0, "h": 100.0, "rotation": 0}
    assert m["pages"][1]["w"] == 150 and m["pages"][1]["h"] == 300            # EXIF orientation applied
    with pymupdf.open(m["current_file"]) as x:
        assert x[1].get_images(full=True)[0][8] == "DCTDecode"                 # JPEG embedded as-is
    r = client.post("/api/convert/images", json={"paths": [str(tmp_path / "a.png")], "page_size": "letter", "margin": 36}).json()
    assert r["pages"][0] == {"w": 792.0, "h": 612.0, "rotation": 0}              # landscape image -> landscape page
    with pymupdf.open(r["current_file"]) as x:
        box = x[0].get_image_rects(x[0].get_images()[0][0])[0]
        assert box.width == pytest.approx(720, abs=0.5) and box.x0 == pytest.approx(36, abs=0.5)
    (tmp_path / "n.txt").write_text("x")
    assert client.post("/api/convert/images", json={"paths": [str(tmp_path / "n.txt")]}).status_code == 400


def test_export(client, tmp_path):
    path = tmp_path / "E.pdf"
    doc = pymupdf.open()
    for i in range(2):
        p = doc.new_page()
        p.insert_text((72, 80), f"Heading {i + 1}", fontsize=24, fontname="hebo")
        p.insert_text((72, 120), f"Body text on page {i + 1}.", fontsize=11)
    doc.save(path)
    d = open_doc(client, path)
    out = tmp_path / "x"
    out.mkdir()
    ex = lambda **b: client.post(f"/api/docs/{d['id']}/export", json=b)  # noqa: E731
    r = ex(format="png", dpi=72, out_dir=str(out)).json()
    assert len(r["files"]) == 2 and r["files"][0].endswith("E - page 1.png")
    assert Image.open(r["files"][0]).size == (595, 842)
    r = ex(format="jpeg", pages=[2], dpi=100, quality=70, out_dir=str(out)).json()
    assert r["files"][0].endswith("E - page 2.jpg") and Image.open(r["files"][0]).format == "JPEG"
    r = ex(format="txt", out_path=str(out / "e.txt")).json()
    t = (out / "e.txt").read_text()
    assert "Heading 1" in t and "Body text on page 2." in t
    ex(format="md", out_path=str(out / "e.md"))
    md = (out / "e.md").read_text()
    assert "# Heading 1" in md and "Body text on page 1." in md
    r = ex(format="docx", out_path=str(out / "e.docx"))
    assert r.status_code == 200, r.text
    with zipfile.ZipFile(out / "e.docx") as z:
        assert "Body text on page 2." in z.read("word/document.xml").decode()
    assert ex(format="txt", out_path=str(out / "e.doc")).status_code == 400
    assert ex(format="png", out_dir="/nonexistent").status_code == 400
    assert ex(format="gif", out_dir=str(out)).status_code == 400
