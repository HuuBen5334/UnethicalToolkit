"""Removed attachments and annotations leave nothing behind in the file."""
import pikepdf
import pytest
from pikepdf import Array, Dictionary, Name, String

from app import ops
from app.errors import ApiError
from conftest import op, open_doc, text_pdf

SECRET = b"TOP-SECRET-PAYLOAD"
NOTE = "PRIVATE-NOTE"


def spec(pdf, typed=True):
    fs = pikepdf.AttachedFileSpec(pdf, SECRET, filename="secret.txt").obj
    if not typed:
        del fs.EF.F["/Type"]
    return fs


def annot(pdf, sub, **kw):
    an = pdf.make_indirect(Dictionary(Type=Name.Annot, Subtype=Name("/" + sub), Rect=[10, 10, 30, 30], **kw))
    page = pdf.pages[0].obj
    page.Annots = Array([*page.get("/Annots", []), an])
    return an


def file_annot(pdf, typed=True):
    return annot(pdf, "FileAttachment", FS=spec(pdf, typed), Contents=String(NOTE))


def r_popup(pdf):
    annot(pdf, "Popup", Parent=file_annot(pdf))


def r_popup_linked(pdf):
    an = file_annot(pdf)
    an.Popup = annot(pdf, "Popup", Parent=an)


def r_popup_untyped(pdf):
    annot(pdf, "Popup", Parent=file_annot(pdf, typed=False))


def r_popup_orphan(pdf):
    """What an earlier sanitize left: the parent is in no page's list."""
    an = file_annot(pdf)
    pdf.pages[0].obj.Annots = Array()
    annot(pdf, "Popup", Parent=an)


def r_reply(pdf):
    annot(pdf, "Text", IRT=file_annot(pdf), RT=Name.R, Contents=String("a reply"))


def r_annot_af(pdf):
    annot(pdf, "Square", AF=Array([spec(pdf)]))


def r_richmedia(pdf):
    annot(pdf, "RichMedia", RichMediaContent=Dictionary(
        Assets=Dictionary(Names=Array([String("a.mp4"), spec(pdf)]))))


def r_structure(pdf):
    root = pdf.make_indirect(Dictionary(Type=Name.StructTreeRoot))
    root.K = pdf.make_indirect(Dictionary(Type=Name.StructElem, S=Name.Annot, P=root, AF=Array([spec(pdf)]),
                                          K=Dictionary(Type=Name.OBJR, Obj=file_annot(pdf))))
    pdf.Root.StructTreeRoot = root


def r_inline_spec(pdf):
    annot(pdf, "Link", A=Dictionary(S=Name.GoToE, F=Dictionary(spec(pdf))))


def r_related(pdf):
    fs = spec(pdf)
    fs.RF = Dictionary(F=Array([String("b"), pdf.make_stream(SECRET)]))
    annot(pdf, "Square", X=fs)


def r_unknown(pdf):
    s = pdf.make_stream(SECRET)
    s.Type = Name.EmbeddedFile
    pdf.Root.Odd = Array([Dictionary(Deep=s)])


ROUTES = [v for k, v in list(globals().items()) if k.startswith("r_")]


def make(path, build):
    text_pdf(path, [["hello"]])
    with pikepdf.open(path, allow_overwriting_input=True) as pdf:
        build(pdf)
        pdf.save(path)
    return path


def contents(path):
    """Every stream and string in the file, and the annotation types on page 1."""
    blobs = []

    def walk(o):
        if isinstance(o, pikepdf.Stream):
            blobs.append(o.read_bytes())
        if isinstance(o, (pikepdf.Stream, Dictionary)):
            kids = [o[k] for k in o.keys()]
        elif isinstance(o, Array):
            kids = list(o)
        else:
            if isinstance(o, String):
                blobs.append(bytes(o))
            return
        for k in kids:
            if not getattr(k, "is_indirect", False):
                walk(k)
    with pikepdf.open(path) as pdf:
        for o in pdf.objects:
            walk(o)
        subs = [str(a.Subtype) for a in pdf.pages[0].obj.get("/Annots", [])]
    return b"\n".join(blobs), subs


@pytest.mark.parametrize("build", ROUTES, ids=lambda f: f.__name__[2:])
def test_sanitize_leaves_no_payload(client, tmp_path, build):
    path = make(tmp_path / "a.pdf", build)
    assert SECRET in contents(path)[0]
    d = open_doc(client, path)
    r = op(client, d, "sanitize")
    assert r["result"]["removed"]["attachments"] >= 1
    assert client.post(f"/api/docs/{d['id']}/save", json={}).status_code == 200
    for f in (r["doc"]["current_file"], path):
        data, subs = contents(f)
        assert SECRET not in data and NOTE.encode() not in data
        assert "/Popup" not in subs and "/FileAttachment" not in subs


def test_sanitize_counts_and_keeps_the_rest(client, tmp_path):
    def build(pdf):
        r_popup(pdf)
        r_reply(pdf)
        annot(pdf, "Popup", Parent=annot(pdf, "Text", Contents=String("mine")))
        pdf.attachments["n.txt"] = pikepdf.AttachedFileSpec(pdf, SECRET)
        pdf.pages[0].Resources.Font.EF = pdf.pages[0].Resources.Font[next(iter(pdf.pages[0].Resources.Font.keys()))]
    d = open_doc(client, make(tmp_path / "k.pdf", build))
    r = op(client, d, "sanitize")
    assert r["result"]["removed"]["attachments"] == 3
    data, subs = contents(r["doc"]["current_file"])
    assert SECRET not in data and b"mine" in data and b"a reply" in data
    assert subs == ["/Text", "/Text", "/Popup"]
    with pikepdf.open(r["doc"]["current_file"]) as pdf:
        assert "/IRT" not in pdf.pages[0].obj.Annots[0] and "/EF" in pdf.pages[0].Resources.Font


def test_sanitize_can_keep_attachments(client, tmp_path):
    d = open_doc(client, make(tmp_path / "keep.pdf", r_popup))
    data, subs = contents(op(client, d, "sanitize", attachments=False)["doc"]["current_file"])
    assert SECRET in data and subs == ["/FileAttachment", "/Popup"]


def test_sanitize_annotations_drops_structure_copies(client, tmp_path):
    def build(pdf):
        an = annot(pdf, "Text", Contents=String(NOTE))
        annot(pdf, "Popup", Parent=an)
        pdf.Root.StructTreeRoot = pdf.make_indirect(Dictionary(
            Type=Name.StructTreeRoot, K=Dictionary(Type=Name.OBJR, Obj=an)))
    d = open_doc(client, make(tmp_path / "s.pdf", build))
    r = op(client, d, "sanitize", annotations=True, attachments=False)
    assert r["result"]["removed"]["annotations"] == 1
    data, subs = contents(r["doc"]["current_file"])
    assert NOTE.encode() not in data and subs == []


def test_sanitize_refuses_when_a_file_is_left(tmp_path, monkeypatch):
    path = make(tmp_path / "f.pdf", r_annot_af)
    monkeypatch.setattr(ops, "_strip_files", lambda pdf: 0)
    with pytest.raises(ApiError) as e:
        ops.op_sanitize(str(path), str(tmp_path / "out.pdf"), {}, {})
    assert e.value.code == "attachments_left"


@pytest.mark.parametrize("build", [r_popup, r_popup_linked], ids=["one_way", "linked"])
def test_remove_annotations_takes_the_popup(client, tmp_path, build):
    d = open_doc(client, make(tmp_path / "p.pdf", build))
    r = op(client, d, "remove_annotations")
    assert r["result"] == {"removed": 1}
    data, subs = contents(r["doc"]["current_file"])
    assert SECRET not in data and subs == []


def test_redact_takes_the_popup(client, tmp_path):
    d = open_doc(client, make(tmp_path / "x.pdf", r_popup))
    r = op(client, d, "redact", areas=[{"page": 1, "rect": [0, 0, 60, 60]}])
    data, subs = contents(r["doc"]["current_file"])
    assert SECRET not in data and NOTE.encode() not in data and subs == []


def r_thread(pdf):
    """A highlight, a reply to it, a reply to that reply (each with a popup), and a note of its own."""
    top = annot(pdf, "Highlight", QuadPoints=[10, 30, 30, 30, 10, 10, 30, 10], Contents=String(NOTE))
    reply = annot(pdf, "Text", IRT=top, Contents=String(NOTE))
    nested = annot(pdf, "Text", IRT=reply, Contents=String(NOTE))
    for an in (top, reply, nested):
        annot(pdf, "Popup", Parent=an)
    annot(pdf, "Square", Contents=String("mine")).Rect = Array([300, 300, 340, 340])


@pytest.mark.parametrize("types, removed, left", [(None, 4, []), (["Highlight"], 3, ["/Square"]),
                                                  (["Highlight", "Text"], 3, ["/Square"]),
                                                  (["Square"], 1, ["/Highlight", "/Text", "/Text"] + ["/Popup"] * 3)])
def test_remove_annotations_with_replies(client, tmp_path, types, removed, left):
    d = open_doc(client, make(tmp_path / "t.pdf", r_thread))
    r = op(client, d, "remove_annotations", **({"types": types} if types else {}))
    assert r["result"] == {"removed": removed}
    data, subs = contents(r["doc"]["current_file"])
    assert subs == left and (NOTE.encode() in data) == ("/Highlight" in left)


def test_redact_takes_the_replies(client, tmp_path):
    def build(pdf):
        r_thread(pdf)
        pdf.pages[0].obj.Annots[2].Rect = Array([500, 500, 520, 520])      # a reply shown elsewhere
    d = open_doc(client, make(tmp_path / "rr.pdf", build))
    r = op(client, d, "redact", areas=[{"page": 1, "rect": [0, 0, 60, 60]}])
    data, subs = contents(r["doc"]["current_file"])
    assert NOTE.encode() not in data and subs == ["/Square"]


def r_junk(pdf):
    an = annot(pdf, "Text", Contents=String("mine"))
    pdf.pages[0].obj.Annots = Array([None, 7, Name.X, an, pdf.make_indirect(Array([]))])


@pytest.mark.parametrize("annotations, left", [(False, ["/Text"]), (True, [])])
def test_sanitize_skips_bad_annots(tmp_path, annotations, left):
    path, out = make(tmp_path / "j.pdf", r_junk), tmp_path / "out.pdf"
    res, _ = ops.op_sanitize(str(path), str(out), {"annotations": annotations}, {})
    assert res["removed"].get("annotations", 0) == int(annotations)
    with pikepdf.open(out) as pdf:
        assert [str(a.Subtype) for a in pdf.pages[0].obj.Annots] == left
