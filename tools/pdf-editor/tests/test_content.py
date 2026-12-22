"""Content ops: text editing, redaction, stamping, annotations, document ops."""
import io
import os
import re
import sys
from pathlib import Path

import pikepdf
import pymupdf
import pytest
from PIL import Image, ImageDraw, ImageFont

from app import coords, deps, textlayer
from conftest import ARIAL, cur_pdf, op, open_doc, png_bytes, text_pdf


def line_of(client, d, page, needle):
    t = client.get(f"/api/docs/{d['id']}/text/{page}").json()
    return next(l for l in t["lines"] if needle in l["text"])


# ---- edit_text / replace_text ------------------------------------------------------------

def test_edit_text_standard_font(client, tmp_path):
    path = text_pdf(tmp_path / "e.pdf", [["Hello, world. First line", "Second line stays put."]], gap=14)
    d = open_doc(client, path)
    old = line_of(client, d, 1, "Hello")
    r = op(client, d, "edit_text", page=1, bbox=old["bbox"], text="Goodbye “moon” – edited")
    if sys.platform == "win32":   # no Helvetica on Windows: a metric twin or Unicode font stands in
        assert r["result"]["font_used"], r["result"]
    else:
        assert r["result"]["fallback"] is False and r["result"]["font_used"] == "Helvetica", r["result"]
    text = cur_pdf(client, d)[0].get_text()
    assert "Hello" not in text and "First line" not in text
    assert "Second line stays put." in text                       # the tight neighbour line is intact
    new = line_of(client, d, 1, "Goodbye")
    assert new["text"] == "Goodbye “moon” – edited"               # typographic characters survive
    assert new["bbox"][0] == pytest.approx(old["bbox"][0], abs=0.5)
    assert new["spans"][0]["size"] == pytest.approx(12)
    base_old = old["bbox"][1]
    assert new["bbox"][1] == pytest.approx(base_old, abs=1.5)


def test_edit_text_reuses_embedded_font(client, tmp_path):
    if not os.path.exists(ARIAL):
        pytest.skip("Arial not installed")
    d = open_doc(client, text_pdf(tmp_path / "f.pdf", [["Embedded Arial text"]], fontfile=ARIAL))
    old = line_of(client, d, 1, "Embedded")
    r = op(client, d, "edit_text", page=1, bbox=old["bbox"], text="Changed Arial words", color="#ff0000", size=14)
    assert r["result"] == {"font_used": r["result"]["font_used"], "fallback": False}
    assert "Arial" in r["result"]["font_used"]
    s = line_of(client, d, 1, "Changed")["spans"][0]
    assert "Arial" in s["font"] and s["color"] == "#ff0000" and s["size"] == pytest.approx(14)


def test_edit_text_falls_back_when_subset_lacks_glyphs(client, tmp_path):
    if not os.path.exists(ARIAL):
        pytest.skip("Arial not installed")
    d = open_doc(client, text_pdf(tmp_path / "s.pdf", [["abc"]], fontfile=ARIAL, subset=True))
    old = line_of(client, d, 1, "abc")
    r = op(client, d, "edit_text", page=1, bbox=old["bbox"], text="XYZ quick")
    assert r["result"]["fallback"] is True and r["result"]["font_used"]
    assert line_of(client, d, 1, "XYZ")["text"] == "XYZ quick"
    assert "abc" not in cur_pdf(client, d)[0].get_text()


def test_edit_text_on_rotated_page_and_errors(client, tmp_path):
    d = open_doc(client, text_pdf(tmp_path / "r.pdf", [["Rotated page text"]]))
    op(client, d, "rotate", angle=90)
    old = line_of(client, d, 1, "Rotated")
    op(client, d, "edit_text", page=1, bbox=old["bbox"], text="Still here")
    new = line_of(client, d, 1, "Still")
    assert new["bbox"][0] == pytest.approx(old["bbox"][0], abs=0.5)
    op(client, d, "edit_text", expect=400, page=1, bbox=[500, 10, 510, 20], text="x")
    op(client, d, "edit_text", page=1, bbox=new["bbox"], text="")         # empty = delete the line
    assert "Still" not in cur_pdf(client, d)[0].get_text()


def test_replace_text(client, tmp_path):
    d = open_doc(client, text_pdf(tmp_path / "x.pdf", [["foo bar foo", "food is not foo"], ["FOO end"]]))
    r = op(client, d, "replace_text", find=r"(\w+) end", replace=r"\1 END!", regex=True, case=True)
    assert r["result"]["replaced"] == 1 and "FOO END!" in cur_pdf(client, d)[1].get_text()
    r = op(client, d, "replace_text", find="foo", replace="baz", whole=True)
    assert r["result"]["replaced"] == 4
    t = [p.get_text() for p in cur_pdf(client, d)]
    # replaced runs are written where the old glyphs were; extraction lists them after the rest
    assert t[0].count("baz") == 3 and "food" in t[0] and "foo" not in t[0].replace("food", "")
    assert "baz" in t[1] and "END!" in t[1] and "FOO" not in t[1]
    assert op(client, d, "replace_text", find="nothing-here", replace="x")["result"]["replaced"] == 0


def _words(pdf_page):
    return sorted(pdf_page.get_text("words"), key=lambda w: (round(w[3]), w[0]))


@pytest.mark.parametrize("new", ["sleepy cat", "pup"])
def test_replace_text_reflows_rest_of_line(client, tmp_path, new):
    line = "The lazy dog. Contact us today."
    d = open_doc(client, text_pdf(tmp_path / f"r-{len(new)}.pdf", [[line]]))
    before = {w[4]: w for w in _words(cur_pdf(client, d)[0])}
    assert op(client, d, "replace_text", find="lazy dog", replace=new)["result"]["replaced"] == 1
    words = _words(cur_pdf(client, d)[0])
    assert " ".join(w[4] for w in words) == line.replace("lazy dog", new)
    # nothing overlaps: every word starts after the previous one ends
    assert all(b[0] >= a[2] - 0.5 for a, b in zip(words, words[1:]))
    # text after the match moved by the width difference (right if longer, left if shorter)
    after = {w[4]: w for w in words}
    moved = after["Contact"][0] - before["Contact"][0]
    delta = pymupdf.get_text_length(new, "helv", 12) - pymupdf.get_text_length("lazy dog", "helv", 12)
    assert abs(moved - delta) < 1.0
    # text before the match didn't move
    assert abs(after["The"][0] - before["The"][0]) < 0.01


# ---- redaction -----------------------------------------------------------------------------

def _redact_doc(tmp_path):
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((72, 100), "Name: John Secret Smith", fontsize=12)
    p.insert_text((72, 114), "Address line right below", fontsize=12)
    p.insert_image(pymupdf.Rect(72, 300, 272, 400), stream=png_bytes(200, 100, (255, 0, 0)))
    p.draw_rect(pymupdf.Rect(400, 300, 420, 320), color=(0, 1, 0), fill=(0, 1, 0))
    p.add_highlight_annot(pymupdf.Rect(72, 300, 120, 320))
    path = tmp_path / "red.pdf"
    doc.save(path)
    return path


def test_redact_area_removes_text_pixels_and_art(client, tmp_path):
    d = open_doc(client, _redact_doc(tmp_path))
    with pymupdf.open(d["current_file"]) as x:
        pg = x[0]
        word = pg.search_for("Secret")[0]
        area_text = coords.as_list(coords.rect_to_pdf(pg, word))
        area_img = coords.as_list(coords.rect_to_pdf(pg, pymupdf.Rect(72, 300, 172, 400)))   # left half of the image
        area_art = coords.as_list(coords.rect_to_pdf(pg, pymupdf.Rect(395, 295, 425, 325)))
    r = op(client, d, "redact", areas=[{"page": 1, "rect": a} for a in (area_text, area_img, area_art)],
           fill="#000000", label="")
    assert r["result"] == {"areas": 3}
    x = cur_pdf(client, d)
    pg = x[0]
    assert "Secret" not in pg.get_text() and "John" in pg.get_text() and "Smith" in pg.get_text()
    xref = pg.get_images()[0][0]
    pix = pymupdf.Pixmap(x, xref)
    assert pix.pixel(10, 50)[:3] != (255, 0, 0)            # pixels under the area are gone from the image
    assert pix.pixel(190, 50)[:3] == (255, 0, 0)           # the rest of the image is intact
    assert not [g for g in pg.get_drawings() if g.get("fill") == (0.0, 1.0, 0.0)]
    assert list(pg.annots()) == []                          # annotations under the area are removed


def test_redact_search(client, tmp_path):
    d = open_doc(client, _redact_doc(tmp_path))
    r = op(client, d, "redact_search", query="secret|smith", regex=True)
    assert r["result"] == {"redacted": 2}
    t = cur_pdf(client, d)[0].get_text()
    assert "Secret" not in t and "Smith" not in t and "Name: John" in t
    assert "Address line right below" in t                 # next line untouched


# ---- stamping --------------------------------------------------------------------------------

def test_watermark(client, tmp_path):
    d = open_doc(client, text_pdf(tmp_path / "w.pdf", [["one"], ["two"], ["three"]]))
    op(client, d, "rotate", pages=[2], angle=90)
    op(client, d, "watermark", text="CONFIDENTIAL", pages=[1, 2], opacity=0.3, rotation=45, size=60, color="#ff0000")
    x = cur_pdf(client, d)
    assert "CONFIDENTIAL" in x[0].get_text() and "CONFIDENTIAL" in x[1].get_text()
    assert "CONFIDENTIAL" not in x[2].get_text()
    b = x[1].search_for("CONFIDENTIAL")[0] * x[1].rotation_matrix       # centred on the displayed page
    c = (b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2
    assert c == pytest.approx((x[1].rect.width / 2, x[1].rect.height / 2), abs=40)
    (tmp_path / "logo.png").write_bytes(png_bytes(100, 50, (0, 0, 255)))
    op(client, d, "watermark", image_path=str(tmp_path / "logo.png"), pages=[3], behind=True, opacity=0.5)
    assert cur_pdf(client, d)[2].get_images() or cur_pdf(client, d)[2].get_xobjects()


def test_header_footer_tokens(client, tmp_path):
    d = open_doc(client, text_pdf(tmp_path / "Doc.pdf", [["a"], ["b"], ["c"]]))
    op(client, d, "header_footer", header={"left": "{name}"}, footer={"center": "{page} / {pages}", "right": "{date}"},
       pages=[2, 3], start=1)
    x = cur_pdf(client, d)
    assert "Doc.pdf" not in x[0].get_text()
    assert "Doc.pdf" in x[1].get_text() and "1 / 2" in x[1].get_text() and "2 / 2" in x[2].get_text()
    hit = x[2].search_for("2 / 2")[0]
    assert hit.y1 > 792 - 40 and abs((hit.x0 + hit.x1) / 2 - 306) < 3


def test_bates_upright_on_rotated_page(client, tmp_path):
    d = open_doc(client, text_pdf(tmp_path / "b.pdf", [["a"], ["b"]]))
    op(client, d, "rotate", pages=[2], angle=90)
    r = op(client, d, "bates", prefix="ABC", start=7, digits=6, position="bottom-right")
    assert r["result"] == {"first": "ABC000007", "last": "ABC000008"}
    x = cur_pdf(client, d)
    pg = x[1]
    line = next(l for b in pg.get_text("dict")["blocks"] for l in b["lines"] if "ABC000008" in l["spans"][0]["text"])
    m = pg.rotation_matrix
    shown_dir = pymupdf.Point(line["dir"]) * pymupdf.Matrix(m.a, m.b, m.c, m.d, 0, 0)
    assert (round(shown_dir.x), round(shown_dir.y)) == (1, 0)                    # reads left-to-right as shown
    box = pymupdf.Rect(line["bbox"]) * m
    assert box.x1 > pg.rect.width - 40 and box.y1 > pg.rect.height - 40       # bottom-right as shown


def test_add_image_and_text(client, tmp_path):
    d = open_doc(client, text_pdf(tmp_path / "i.pdf", [["x"]]))
    (tmp_path / "p.png").write_bytes(png_bytes(100, 100, (0, 255, 0)))
    op(client, d, "add_image", page=1, rect=[100, 500, 200, 600], path=str(tmp_path / "p.png"))
    x = cur_pdf(client, d)
    pg = x[0]
    got = pg.get_image_rects(pg.get_images()[0][0])[0]
    assert tuple(got) == pytest.approx(tuple(coords.rect_to_page(pg, [100, 500, 200, 600])), abs=0.5)
    op(client, d, "add_text", page=1, rect=[300, 600, 500, 700], text="Added note\nsecond line", size=12,
       color="#0000ff", font="tiro", align="center")
    t = client.get(f"/api/docs/{d['id']}/text/1").json()
    ln = next(l for l in t["lines"] if "Added note" in l["text"])
    assert ln["spans"][0]["color"] == "#0000ff" and "Times" in ln["spans"][0]["font"]
    assert 300 <= ln["bbox"][0] and ln["bbox"][2] <= 500 and 600 <= ln["bbox"][1] and ln["bbox"][3] <= 700
    op(client, d, "add_text", page=1, rect=[300, 100, 340, 110], text="Too long for this tiny box, but kept")
    assert "kept" in cur_pdf(client, d)[0].get_text()


# ---- annotations -----------------------------------------------------------------------------

def _annot_doc(tmp_path):
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_text((72, 72), "Hello")
    p.add_highlight_annot(pymupdf.Rect(70, 60, 120, 76))
    p.add_freetext_annot(pymupdf.Rect(100, 200, 300, 250), "Free text note", fontsize=14)
    p.add_ink_annot([[(100, 300), (150, 350), (200, 300)]])
    p.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 400, 200, 420), "uri": "https://example.com"})
    w = pymupdf.Widget()
    w.field_name, w.field_type, w.rect, w.field_value = "name", pymupdf.PDF_WIDGET_TYPE_TEXT, pymupdf.Rect(72, 500, 300, 520), "John Doe"
    p.add_widget(w)
    path = tmp_path / "an.pdf"
    doc.save(path)
    return path


def test_flatten_keeps_appearance(client, tmp_path):
    d = open_doc(client, _annot_doc(tmp_path))
    assert d["has_forms"] is True
    before = cur_pdf(client, d)[0].get_pixmap(dpi=50)
    r = op(client, d, "flatten", annotations=True, forms=True)["doc"]
    assert r["has_forms"] is False
    x = cur_pdf(client, d)
    pg = x[0]
    assert list(pg.annots()) == [] and list(pg.widgets()) == []
    assert "Free text note" in pg.get_text() and "John Doe" in pg.get_text()
    after = pg.get_pixmap(dpi=50)
    diff = sum(1 for a, b in zip(before.samples, after.samples) if abs(a - b) > 40)
    assert diff / len(before.samples) < 0.01


def test_remove_annotations(client, tmp_path):
    d = open_doc(client, _annot_doc(tmp_path))
    r = op(client, d, "remove_annotations", types=["Highlight"])
    assert r["result"] == {"removed": 1}
    assert sorted(a.type[1] for a in cur_pdf(client, d)[0].annots()) == ["FreeText", "Ink"]
    r = op(client, d, "remove_annotations")
    x = cur_pdf(client, d)
    assert list(x[0].annots()) == [] and x[0].get_links() and list(x[0].widgets())   # links/fields kept


# ---- document ops --------------------------------------------------------------------------

def test_sanitize(client, tmp_path):
    path = tmp_path / "js.pdf"
    text_pdf(path, [["hello"]])
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        js = pdf.make_indirect(pikepdf.Dictionary(S=pikepdf.Name.JavaScript, JS=pikepdf.String("app.alert(1)")))
        pdf.Root.OpenAction = js
        pdf.Root.Names = pikepdf.Dictionary(JavaScript=pikepdf.Dictionary(
            Names=pikepdf.Array([pikepdf.String("x"), js])))
        pdf.attachments["secret.txt"] = pikepdf.AttachedFileSpec(pdf, b"top secret", mime_type="text/plain")
        pdf.docinfo["/Author"] = "Someone"
        pdf.save(path)
    d = open_doc(client, path)
    r = op(client, d, "sanitize")
    rem = r["result"]["removed"]
    assert rem["javascript"] >= 2 and rem["attachments"] == 1 and rem["metadata"] >= 1
    with pikepdf.open(r["doc"]["current_file"]) as pdf:
        assert "/OpenAction" not in pdf.Root and len(pdf.attachments) == 0
        assert "/JavaScript" not in pdf.Root.get("/Names", {})
        assert not any(isinstance(o, pikepdf.Dictionary) and o.get("/S") == "/JavaScript" for o in pdf.objects)
    assert r["doc"]["metadata"]["author"] == ""


def test_compress(client, tmp_path):
    small = open_doc(client, text_pdf(tmp_path / "small.pdf", [["tiny"]]))
    for preset in ("lossless", "balanced", "small"):
        res = op(client, small, "compress", preset=preset)["result"]
        assert res["after"] <= res["before"]
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_image(pymupdf.Rect(72, 72, 72 + 432, 72 + 288), stream=png_bytes(2400, 1600, noise=True))
    doc.save(tmp_path / "photo.pdf")
    d = open_doc(client, tmp_path / "photo.pdf")
    res = op(client, d, "compress", preset="balanced")["result"]
    assert res["after"] < res["before"] * 0.5
    x = cur_pdf(client, d)
    assert x[0].get_images(full=True)[0][2] <= 1000                            # ~150 dpi on a 6" wide image
    op(client, d, "compress", expect=400, preset="ultra")


def _image_only_pdf(path):
    font = None
    if ARIAL:
        font = ImageFont.truetype(ARIAL, 64)
    else:
        font = ImageFont.load_default(size=64)
    im = Image.new("L", (1700, 2200), 255)
    dr = ImageDraw.Draw(im)
    dr.text((150, 300), "HELLO OCR WORLD", fill=0, font=font)
    dr.text((150, 450), "Invoice number 4821", fill=0, font=font)
    b = io.BytesIO()
    im.save(b, "PNG")
    doc = pymupdf.open()
    p = doc.new_page()
    p.insert_image(p.rect, stream=b.getvalue())
    doc.save(path)
    return path


@pytest.mark.skipif(not deps.ocr_status()["available"], reason="Tesseract (or, for OCRmyPDF < 17, Ghostscript) not installed")
def test_ocr(client, tmp_path):
    d = open_doc(client, _image_only_pdf(tmp_path / "scan.pdf"))
    assert client.get(f"/api/docs/{d['id']}/search", params={"q": "hello"}).json()["count"] == 0
    r = op(client, d, "ocr", language="eng", mode="skip")
    assert r["result"] == {"pages": 1}
    s = client.get(f"/api/docs/{d['id']}/search", params={"q": "hello"}).json()
    assert s["count"] == 1
    assert client.get(f"/api/docs/{d['id']}/search", params={"q": "4821"}).json()["count"] == 1
    op(client, d, "ocr", expect=400, language="xx_nolang")


def test_ocr_unavailable(monkeypatch, tmp_path):
    from app import ops
    from app.errors import ApiError
    monkeypatch.setattr(ops, "_tesseract", lambda: None)
    with pytest.raises(ApiError) as e:
        ops.op_ocr(str(tmp_path / "a.pdf"), str(tmp_path / "b.pdf"), {}, {})
    assert e.value.status == 501 and e.value.code == "ocr_unavailable"


def _wrapped_doc(tmp_path):
    return text_pdf(tmp_path / "w.pdf", [["The buyer is John", "Smith of Harbor Street.", "A confi-", "dential memo, code AB-",
                                          "1234, ends here.", "Name: Ann", "Address: none"]], gap=15)


@pytest.mark.parametrize("args, count, gone, kept", [
    ({"query": "john smith"}, 1, ["John", "Smith"], ["buyer", "Harbor"]),
    ({"query": "is John Smith of", "case": True, "whole": True}, 1, ["John", "Smith"], ["buyer", "Harbor"]),
    ({"query": r"John Smith|\w+ here", "regex": True}, 2, ["John", "Smith", "ends"], ["buyer", "Harbor", "1234"]),
    ({"query": "confidential"}, 1, ["confi", "dential"], ["memo"]),
    ({"query": r"[A-Z]{2}-\d{4}", "regex": True}, 1, ["AB", "1234"], ["code", "ends"]),
    ({"query": "Name:.*", "regex": True}, 1, ["Ann"], ["Address: none"]),
    ({"query": "smith john"}, 0, [], ["John", "Smith"])])
def test_redact_search_across_lines(client, tmp_path, args, count, gone, kept):
    d = open_doc(client, _wrapped_doc(tmp_path))
    flags = {k: int(args.get(k, False)) for k in ("regex", "case", "whole")}
    found = client.get(f"/api/docs/{d['id']}/search", params={"q": args["query"], "wrap": 1, **flags}).json()
    assert found["count"] == count                                # what the preview outlines
    r = op(client, d, "redact_search", **args)
    assert r["result"] == {"redacted": count}
    text = cur_pdf(client, d)[0].get_text()
    assert not [w for w in gone if w in text] and not [w for w in kept if w not in text]


def test_search_across_lines_only_when_asked(client, tmp_path):
    d = open_doc(client, _wrapped_doc(tmp_path))
    q = f"/api/docs/{d['id']}/search?q=John+Smith"
    assert client.get(q).json()["count"] == 0                     # what replace_text would change
    m = client.get(q + "&wrap=1").json()["matches"]
    assert [x["text"] for x in m] == ["John Smith"] and len(m[0]["rects"]) == 2


@pytest.mark.parametrize("name, args", [
    ("redact", {"areas": [{"page": 1, "rect": [60, 690, 300, 740]}]}),
    ("redact_search", {"query": "secretname"}),
    ("remove_annotations", {})])
def test_annotations_written_inside_the_page(client, tmp_path, name, args):
    """/Annots may hold the annotations themselves, not only references to them."""
    import pikepdf
    from pikepdf import Array, Dictionary, Name, String
    text_pdf(tmp_path / "plain.pdf", [["SECRETNAME here"]])
    src = tmp_path / "inline.pdf"
    with pikepdf.open(tmp_path / "plain.pdf") as f:
        f.pages[0].obj.Annots = Array([
            Dictionary(Type=Name.Annot, Subtype=Name.Text, Rect=Array([72, 700, 92, 725]), Contents=String("NOTESECRET")),
            Dictionary(Type=Name.Annot, Subtype=Name.Link, Rect=Array([300, 300, 350, 320]),
                       A=Dictionary(S=Name.URI, URI=String("http://keep.test")))])
        f.save(src)
    d = open_doc(client, src)
    op(client, d, name, **args)
    out = tmp_path / "out.pdf"
    assert client.post(f"/api/docs/{d['id']}/save", json={"path": str(out)}).status_code == 200
    with pikepdf.open(out) as f:
        raw = b"".join(o.unparse(resolved=True) for o in f.objects)
    assert b"NOTESECRET" not in raw and b"http://keep.test" in raw


@pytest.mark.parametrize("lines, query, count, kept", [
    (["Name: Ann Lee", "Keep this line", "and this one"], r"Name: [^,]+", 1, ["Keep this line", "and this one"]),
    (["Total 12", "Keep this line"], r"12\D*", 1, ["Keep this line"]),
    (["Write to ann@", "example.com today"], r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", 1, ["Write to", "today"])])
def test_redact_regex_stops_at_the_right_line(client, tmp_path, lines, query, count, kept):
    d = open_doc(client, text_pdf(tmp_path / "r.pdf", [lines], gap=15))
    assert op(client, d, "redact_search", query=query, regex=True)["result"] == {"redacted": count}
    text = cur_pdf(client, d)[0].get_text()
    assert not [w for w in kept if w not in text] and "Ann Lee" not in text and "example" not in text


def test_card_preset_leaves_columns_of_amounts(client, tmp_path):
    js = (Path(textlayer.__file__).parent / "static" / "js" / "tools.js").read_text("utf-8")
    preset = re.search(r'"Credit card": String\.raw`(.+?)`', js).group(1)
    amounts = ["1200", "3400", "5600", "7800", "9900", "1100"]
    d = open_doc(client, text_pdf(tmp_path / "c.pdf", [amounts, ["Card 4111 1111", "1111 1111 ok"], ["4111-1111-1111-1111"]]))
    assert op(client, d, "redact_search", query=preset, regex=True)["result"] == {"redacted": 2}
    pages = [p.get_text() for p in cur_pdf(client, d)]
    assert pages[0].split() == amounts and pages[1].split() == ["Card", "ok"] and not pages[2].strip()
