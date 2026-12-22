"""Endpoints: documents, versions, saving, security middleware, search, restart."""
import os
import sys
from urllib.parse import quote

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from conftest import BASE, RAW, cur, cur_pdf, numbered_pdf, op, open_doc, page_texts, text_pdf

DOC_KEYS = {"id", "name", "path", "version", "saved_version", "dirty", "can_undo", "can_redo", "page_count",
            "pages", "file_url", "current_file", "size_bytes", "encrypted", "security", "metadata",
            "has_signatures", "has_forms", "outline", "last_op"}


def test_health_is_fast(client):
    import time
    client.get("/api/health")
    t = time.perf_counter()
    r = client.get("/api/health")
    assert (time.perf_counter() - t) < 0.5   # shared CI runners are slow
    v = r.json()
    assert v["ok"] is True
    assert set(v["versions"]) == {"pymupdf", "pikepdf", "ocrmypdf", "tesseract", "ghostscript", "docx"}
    assert set(v["ocr"]) == {"available", "missing", "install", "needs_ghostscript"}
    assert v["platform"]["os"] in ("mac", "windows", "linux") and os.path.isdir(v["platform"]["downloads"])
    assert v["versions"]["pymupdf"] and v["versions"]["pikepdf"]


def test_index_and_static(client):
    r = client.get("/")
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    assert r.headers["cache-control"] == "no-store"


def test_security_middleware(client, tmp_path):
    assert client.get("/api/health", headers={"host": "evil.example:47668"}).status_code == 403
    assert client.get("/api/health", headers={"host": "127.0.0.1:9999"}).status_code == 403
    assert client.get("/api/health", headers={"host": "localhost:47668"}).status_code == 200
    r = client.post("/api/docs/open", data={"path": "/etc/hosts"})
    assert r.status_code == 415
    r = client.post("/api/docs/open", content=b'{"path":"x"}', headers={"content-type": "text/plain"})
    assert r.status_code == 415
    pdf = numbered_pdf(tmp_path / "a.pdf", 1).read_bytes()
    assert client.post("/api/docs/upload", content=pdf).status_code == 403
    d = open_doc(client, tmp_path / "a.pdf")
    assert client.post(f"/api/docs/{d['id']}/commit", content=pdf).status_code == 403


def test_open_errors(client, tmp_path):
    r = client.post("/api/docs/open", json={"path": str(tmp_path / "missing.pdf")})
    assert r.status_code == 400 and "detail" in r.json()
    (tmp_path / "x.pdf").write_text("not a pdf")
    assert client.post("/api/docs/open", json={"path": str(tmp_path / "x.pdf")}).status_code == 400
    assert client.post("/api/docs/open", json={"path": str(tmp_path)}).status_code == 400
    assert client.post("/api/docs/open", json={}).status_code == 400
    assert client.get("/api/docs/nope").status_code == 404


def test_open_doc_shape_and_reopen(client, tmp_path):
    path = numbered_pdf(tmp_path / "Report.pdf", 3)
    before = path.read_bytes()
    d = open_doc(client, path)
    assert set(d) == DOC_KEYS
    assert d["name"] == "Report.pdf" and d["path"] == str(path.resolve())
    assert d["version"] == 1 and d["saved_version"] == 1 and d["dirty"] is False
    assert d["page_count"] == 3 and d["pages"][0] == {"w": 612.0, "h": 792.0, "rotation": 0}
    assert d["file_url"] == f"/api/docs/{d['id']}/file?v=1"
    assert os.path.isfile(d["current_file"]) and d["size_bytes"] == len(before)
    assert d["security"] == {"on_save": False} and d["encrypted"] is False
    assert set(d["metadata"]) == {"title", "author", "subject", "keywords", "creator", "producer"}
    assert open_doc(client, path)["id"] == d["id"]           # same path -> same doc
    assert d["id"] in [x["id"] for x in client.get("/api/docs").json()["docs"]]
    assert str(path.resolve()) in [f["path"] for f in client.get("/api/recent").json()["files"]]
    op(client, d, "rotate", pages=[1], angle=90)
    assert path.read_bytes() == before                         # original untouched until Save


def test_file_thumb_text(client, tmp_path):
    d = open_doc(client, numbered_pdf(tmp_path / "t.pdf", 2))
    r = client.get(f"/api/docs/{d['id']}/file?v=1")
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"
    assert r.headers["cache-control"] == "no-store" and r.content.startswith(b"%PDF")
    r = client.get(f"/api/docs/{d['id']}/file", headers={"Range": "bytes=0-9"})
    assert r.status_code == 206 and len(r.content) == 10 and r.content.startswith(b"%PDF")
    r = client.get(f"/api/docs/{d['id']}/thumb/2?w=120&v=1")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png"
    pix = pymupdf.Pixmap(r.content)
    assert pix.width == 120
    assert client.get(f"/api/docs/{d['id']}/thumb/3").status_code == 404
    t = client.get(f"/api/docs/{d['id']}/text/2").json()
    assert t["page"] == 2 and t["lines"][0]["text"] == "Page 2"
    s = t["lines"][0]["spans"][0]
    assert set(s) == {"bbox", "text", "font", "size", "color", "bold", "italic"}
    assert s["size"] == 12 and s["color"] == "#000000" and s["bold"] is False
    assert s["bbox"][0] == pytest.approx(72, abs=0.5) and s["bbox"][1] < 720 < s["bbox"][3]


def test_upload(client, tmp_path):
    data = numbered_pdf(tmp_path / "u.pdf", 2).read_bytes()
    r = client.post("/api/docs/upload", content=data, headers={**RAW, "X-Filename": quote("Café report.pdf")})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["name"] == "Café report.pdf" and d["path"] is None and d["dirty"] is True and d["page_count"] == 2
    r = client.post("/api/docs/upload", content=b"hello", headers={**RAW, "X-Filename": "x.pdf"})
    assert r.status_code == 400


def test_undo_redo_truncation(client, tmp_path):
    d = open_doc(client, numbered_pdf(tmp_path / "u.pdf", 2))
    d2 = op(client, d, "rotate", pages=[1], angle=90)["doc"]
    assert d2["version"] == 2 and d2["can_undo"] and not d2["can_redo"] and d2["dirty"]
    assert d2["last_op"] == "Rotated 1 page"
    d3 = op(client, d, "rotate", pages=[2], angle=180)["doc"]
    u = client.post(f"/api/docs/{d['id']}/undo", json={}).json()
    assert u["version"] == 2 and u["can_redo"] and u["pages"][1]["rotation"] == 0
    u = client.post(f"/api/docs/{d['id']}/undo", json={}).json()
    assert u["version"] == 1 and not u["can_undo"] and u["dirty"] is False
    assert client.post(f"/api/docs/{d['id']}/undo", json={}).status_code == 409
    r = client.post(f"/api/docs/{d['id']}/redo", json={}).json()
    assert r["version"] == 2 and r["pages"][0]["rotation"] == 90
    d4 = op(client, d, "delete", pages=[2])["doc"]                 # truncates the redo branch (v3)
    assert d4["version"] > d3["version"] and not d4["can_redo"] and d4["page_count"] == 1
    assert client.post(f"/api/docs/{d['id']}/redo", json={}).status_code == 409
    assert not os.path.exists(d3["current_file"])


def test_version_pruning(client, tmp_path):
    d = open_doc(client, numbered_pdf(tmp_path / "p.pdf", 1))
    for _ in range(55):
        last = op(client, d, "rotate", angle=90)["doc"]
    files = [f for f in os.listdir(os.path.dirname(last["current_file"])) if f.endswith(".pdf")]
    assert len(files) == 50
    assert "v0001.pdf" in files            # the saved version is never pruned
    n = 0
    while client.post(f"/api/docs/{d['id']}/undo", json={}).status_code == 200:
        n += 1
    assert n == 49


def test_save_and_save_as(client, tmp_path):
    path = numbered_pdf(tmp_path / "s.pdf", 3)
    d = open_doc(client, path)
    op(client, d, "delete", pages=[3])
    r = client.post(f"/api/docs/{d['id']}/save", json={})
    assert r.status_code == 200 and r.json()["dirty"] is False and r.json()["saved_version"] == r.json()["version"]
    assert page_texts(path) == ["Page 1", "Page 2"]
    out = tmp_path / "out" / "copy.pdf"
    out.parent.mkdir()
    op(client, d, "rotate", pages=[1], angle=90)
    s = client.post(f"/api/docs/{d['id']}/save", json={"path": str(out)}).json()
    assert s["path"] == str(out.resolve()) and s["name"] == "copy.pdf" and not s["dirty"]
    with pymupdf.open(out) as x:
        assert x[0].rotation == 90
    assert page_texts(path) == ["Page 1", "Page 2"]              # Save As leaves the old file alone
    assert [f for f in os.listdir(out.parent) if f != "copy.pdf"] == []   # no temp files left
    assert client.post(f"/api/docs/{d['id']}/save", json={"path": str(tmp_path / "x.txt")}).status_code == 400
    assert client.post(f"/api/docs/{d['id']}/save", json={"path": str(tmp_path / "no/x.pdf")}).status_code == 400


def test_save_unchanged_writes_original_bytes(client, tmp_path):
    path = numbered_pdf(tmp_path / "o.pdf", 2)
    before = path.read_bytes()
    d = open_doc(client, path)
    op(client, d, "rotate", angle=90)
    client.post(f"/api/docs/{d['id']}/undo", json={})
    client.post(f"/api/docs/{d['id']}/save", json={"path": str(tmp_path / "same.pdf")})
    assert (tmp_path / "same.pdf").read_bytes() == before


def test_save_needs_path(client, tmp_path):
    a = open_doc(client, numbered_pdf(tmp_path / "a.pdf", 1))
    m = client.post("/api/merge", json={"items": [{"doc_id": a["id"]}]}).json()
    assert m["path"] is None and m["name"] == "Merged.pdf"
    r = client.post(f"/api/docs/{m['id']}/save", json={})
    assert r.status_code == 409 and r.json()["code"] == "needs_path"
    r = client.post(f"/api/docs/{m['id']}/save", json={"path": str(tmp_path / "a.pdf")})
    assert r.status_code == 409 and r.json()["code"] == "path_in_use"


def test_close(client, tmp_path):
    d = open_doc(client, numbered_pdf(tmp_path / "c.pdf", 1))
    folder = os.path.dirname(d["current_file"])
    assert client.post(f"/api/docs/{d['id']}/close", json={}).json() == {"ok": True}
    assert not os.path.exists(folder)
    assert client.get(f"/api/docs/{d['id']}").status_code == 404


def test_commit(client, tmp_path):
    d = open_doc(client, numbered_pdf(tmp_path / "k.pdf", 1))
    with pymupdf.open(d["current_file"]) as x:
        x[0].add_highlight_annot(pymupdf.Rect(70, 60, 130, 76))
        data = x.tobytes()
    r = client.post(f"/api/docs/{d['id']}/commit", content=data, headers=RAW)
    assert r.status_code == 200, r.text
    c = r.json()
    assert c["version"] == 2 and c["dirty"] and c["last_op"]
    with pymupdf.open(c["current_file"]) as x:
        assert [a.type[1] for a in x[0].annots()] == ["Highlight"]
    assert client.post(f"/api/docs/{d['id']}/commit", content=b"junk", headers=RAW).status_code == 400


def test_search(client, tmp_path):
    path = text_pdf(tmp_path / "q.pdf", [["Alpha beta gamma", "alphabet soup"], ["ALPHA again", "Pay 1234 now"]])
    d = open_doc(client, path)
    s = lambda **q: client.get(f"/api/docs/{d['id']}/search", params=q).json()  # noqa: E731
    assert s(q="alpha")["count"] == 3
    assert s(q="alpha", case=1)["count"] == 1
    assert s(q="alpha", whole=1)["count"] == 2
    r = s(q=r"\d{4}", regex=1)
    assert r["count"] == 1 and r["matches"][0]["page"] == 2 and r["matches"][0]["text"] == "1234"
    rect = r["matches"][0]["rects"][0]
    assert 72 < rect[0] < rect[2] < 200 and rect[1] < 792 - 90 < rect[3]
    assert s(q="")["count"] == 0
    assert client.get(f"/api/docs/{d['id']}/search", params={"q": "(", "regex": 1}).status_code == 400


def test_metadata_and_bookmarks(client, tmp_path):
    d = open_doc(client, numbered_pdf(tmp_path / "m.pdf", 3))
    m = op(client, d, "metadata", title="My Title", author="Ann", keywords="a, b")["doc"]["metadata"]
    assert m["title"] == "My Title" and m["author"] == "Ann" and m["keywords"] == "a, b"
    outline = [[1, "Intro", 1], [2, "Detail", 2], [1, "End", 3]]
    assert op(client, d, "bookmarks", outline=outline)["doc"]["outline"] == outline
    assert op(client, d, "bookmarks", outline=[])["doc"]["outline"] == []
    op(client, d, "bookmarks", expect=400, outline=[[1, "Bad", 9]])


def test_bad_op(client, tmp_path):
    d = open_doc(client, numbered_pdf(tmp_path / "b.pdf", 2))
    r = client.post(f"/api/docs/{d['id']}/op", json={"op": "nope", "args": {}})
    assert r.status_code == 400 and r.json()["detail"]
    op(client, d, "rotate", expect=400, angle=45)
    op(client, d, "delete", expect=400, pages=[1, 2])
    op(client, d, "rotate", expect=400, pages=[5], angle=90)


def test_encryption_round_trip(client, tmp_path):
    d = open_doc(client, numbered_pdf(tmp_path / "e.pdf", 2))
    r = op(client, d, "set_security", user_password="open1", owner_password="own1",
           allow={"print": False, "copy": False, "modify": True, "annotate": True, "forms": True})
    assert r["doc"]["security"] == {"on_save": True}
    assert not pymupdf.open(r["doc"]["current_file"]).needs_pass        # working copy never encrypted
    out = tmp_path / "locked.pdf"
    client.post(f"/api/docs/{d['id']}/save", json={"path": str(out)})
    x = pymupdf.open(out)
    assert x.needs_pass and x.authenticate("open1")
    assert not x.permissions & pymupdf.PDF_PERM_PRINT and not x.permissions & pymupdf.PDF_PERM_COPY
    assert x.permissions & pymupdf.PDF_PERM_MODIFY
    assert "AES" in (x.metadata.get("encryption") or "") and "256" in x.metadata["encryption"]
    x.close()
    client.post(f"/api/docs/{d['id']}/close", json={})
    r = client.post("/api/docs/open", json={"path": str(out)})
    assert r.status_code == 401 and r.json()["code"] == "password_required"
    r = client.post("/api/docs/open", json={"path": str(out), "password": "wrong"})
    assert r.status_code == 401 and r.json()["code"] == "password_required"
    e = open_doc(client, out, password="open1")
    assert e["encrypted"] is True and e["security"] == {"on_save": True} and e["page_count"] == 2
    assert not pymupdf.open(e["current_file"]).needs_pass
    # unchanged + Save keeps the protected original bytes; remove_security then Save decrypts
    before = out.read_bytes()
    client.post(f"/api/docs/{e['id']}/save", json={})
    assert out.read_bytes() == before
    op(client, e, "remove_security")
    client.post(f"/api/docs/{e['id']}/save", json={})
    assert not pymupdf.open(out).needs_pass


def test_restart_keeps_open_docs(client, tmp_path):
    d = open_doc(client, numbered_pdf(tmp_path / "r.pdf", 3))
    op(client, d, "delete", pages=[2])
    with TestClient(create_app(), base_url=BASE) as c2:
        docs = {x["id"]: x for x in c2.get("/api/docs").json()["docs"]}
        assert d["id"] in docs
        again = docs[d["id"]]
        assert again["page_count"] == 2 and again["version"] == 2 and again["can_undo"] and again["dirty"]
        u = c2.post(f"/api/docs/{d['id']}/undo", json={}).json()
        assert u["page_count"] == 3
    assert cur(client, d)["page_count"] == 2      # the first instance's in-memory state is its own


def test_pick_command_builds():
    from app import pick
    cmd = pick.command("open", ["pdf"], True, prompt="Open")
    assert cmd[0] == "/usr/bin/osascript" and cmd[-1] == "com.adobe.pdf" and cmd[-2] == "1"
    assert pick.command("save", ["pdf"], suggested_name="a.pdf")[-1] == "a.pdf"
    assert os.path.isfile(pick.command("folder")[1])


@pytest.mark.skipif(sys.platform == "darwin", reason="would show the macOS picker")
def test_pick_unavailable_off_mac(client):
    r = client.post("/api/pick", json={"kind": "open", "types": ["pdf"]})
    assert r.status_code == 501 and r.json()["code"] == "picker_unavailable"


def test_shutdown_endpoint(client):
    from types import SimpleNamespace
    app = client.app
    assert client.post("/api/shutdown", json={}).status_code == 409
    fake = SimpleNamespace(should_exit=False)
    app.state.server = fake
    try:
        assert client.post("/api/shutdown", json={}).status_code == 200 and fake.should_exit
    finally:
        del app.state.server


def test_upload_windows_name(client, tmp_path):
    data = numbered_pdf(tmp_path / "w.pdf", 1).read_bytes()
    r = client.post("/api/docs/upload", content=data, headers={**RAW, "X-Filename": quote("C:\\Users\\x\\CON.pdf")})
    assert r.status_code == 200 and r.json()["name"] == "_CON.pdf"
    client.post(f"/api/docs/{r.json()['id']}/close", json={})


def test_save_reports_locked_destination(client, tmp_path, monkeypatch):
    """A destination that can't be replaced (Windows: open in another app) gives a clear 409."""
    from app import pdfutil
    path = numbered_pdf(tmp_path / "locked.pdf", 2)
    d = open_doc(client, path)
    op(client, d, "rotate", pages=[1], angle=90)

    def deny(src, dst):
        raise PermissionError(13, "in use", str(dst))
    monkeypatch.setattr(pdfutil, "_replace", deny)
    r = client.post(f"/api/docs/{d['id']}/save", json={})
    assert r.status_code == 409 and r.json()["code"] == "file_locked" and "locked.pdf" in r.json()["detail"]
    monkeypatch.undo()
    assert not [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]   # temp file cleaned up
    assert client.post(f"/api/docs/{d['id']}/save", json={}).status_code == 200


def test_same_file_key_case():
    from app.workspace import same_file_key
    if os.name == "nt":
        assert same_file_key(r"C:\A\B.pdf") == same_file_key(r"c:\a\b.PDF")
    else:
        assert same_file_key("/a/b.pdf") == same_file_key("/a/./b.pdf")


@pytest.mark.parametrize("method", ["RC4_128", "AES_128", "AES_256"])
@pytest.mark.parametrize("user, owner, opened_with", [("user1", "own1", "own1"), ("user1", "own1", "user1"),
                                                      ("", "own1", None), ("usér", "ownér", "ownér")])
def test_save_keeps_both_passwords(client, tmp_path, method, user, owner, opened_with):
    src = tmp_path / "p.pdf"
    doc = pymupdf.open()
    for _ in range(2):
        doc.new_page().insert_text((72, 72), "hello")
    doc.save(src, encryption=getattr(pymupdf, f"PDF_ENCRYPT_{method}"), user_pw=user, owner_pw=owner,
             permissions=pymupdf.PDF_PERM_ACCESSIBILITY | pymupdf.PDF_PERM_COPY)
    with pymupdf.open(src) as x:
        x.authenticate(user)
        before = x.permissions, x.metadata["encryption"]
    d = open_doc(client, src, **({"password": opened_with} if opened_with else {}))
    op(client, d, "delete", pages=[2])
    r = client.post(f"/api/docs/{d['id']}/save", json={})
    assert r.status_code == 200, r.text
    with pymupdf.open(src) as x:
        assert bool(x.needs_pass) == bool(user)
        assert x.authenticate(user) == 2 and x.page_count == 1
        assert (x.permissions, x.metadata["encryption"]) == before
    with pymupdf.open(src) as x:
        assert x.authenticate(owner) == 4 and x[0].get_text().strip() == "hello"
    assert not list(tmp_path.glob(".p.pdf*"))


def test_needless_password_does_not_break_save(client, tmp_path):
    src = tmp_path / "perm.pdf"
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Open to all")
    doc.save(src, encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="", owner_pw="own")
    d = open_doc(client, src, password="not needed")
    op(client, d, "rotate", pages=[1], angle=90)
    r = client.post(f"/api/docs/{d['id']}/save", json={"path": str(tmp_path / "perm2.pdf")})
    assert r.status_code == 200, r.text
    out = pymupdf.open(tmp_path / "perm2.pdf")
    assert not out.needs_pass and out.authenticate("own") & 4
