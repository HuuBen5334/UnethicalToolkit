"""Save never silently replaces a file that another app changed."""
import json
import os
from pathlib import Path

import pymupdf
import pytest
from fastapi.testclient import TestClient

from app import convert, pdfutil
from app.main import create_app
from conftest import BASE, cur, numbered_pdf, op, open_doc, page_texts, text_pdf


def save(client, d, **body):
    return client.post(f"/api/docs/{d['id']}/save", json=body)


def outside_edit(path) -> bytes:
    text_pdf(path, [["Changed elsewhere"]])
    return path.read_bytes()


def assert_refused(r, path, theirs):
    assert r.status_code == 409 and r.json()["code"] == "changed_on_disk", r.text
    assert path.name in r.json()["detail"]
    assert path.read_bytes() == theirs
    assert not [p for p in path.parent.iterdir() if p.name.endswith(".tmp")]


@pytest.mark.parametrize("edited", [False, True])
def test_changed_file_is_kept(client, tmp_path, edited):
    path = numbered_pdf(tmp_path / "a.pdf", 2)
    d = open_doc(client, path)
    if edited:
        op(client, d, "delete", pages=[2])
    theirs = outside_edit(path)
    assert_refused(save(client, d), path, theirs)
    assert cur(client, d)["dirty"] is edited
    assert_refused(save(client, d, path=str(path)), path, theirs)      # Save As onto the same path
    r = save(client, d, overwrite=True)
    assert r.status_code == 200 and r.json()["dirty"] is False
    assert page_texts(path) == (["Page 1"] if edited else ["Page 1", "Page 2"])
    assert save(client, d).status_code == 200                          # the new file is on record


def test_changed_after_save(client, tmp_path):
    path = numbered_pdf(tmp_path / "b.pdf", 2)
    d = open_doc(client, path)
    op(client, d, "rotate", angle=90)
    assert save(client, d).status_code == 200
    op(client, d, "rotate", angle=90)
    assert save(client, d).status_code == 200
    theirs = outside_edit(path)
    assert_refused(save(client, d), path, theirs)


def test_same_size_and_time_is_still_a_change(client, tmp_path):
    path = numbered_pdf(tmp_path / "c.pdf", 1)
    d = open_doc(client, path)
    st = path.stat()
    theirs = path.read_bytes()[:-1] + b" "
    path.write_bytes(theirs)
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert_refused(save(client, d), path, theirs)


def test_touched_file_is_not_a_change(client, tmp_path):
    path = numbered_pdf(tmp_path / "t.pdf", 1)
    d = open_doc(client, path)
    os.utime(path, (1, 1))
    assert save(client, d).status_code == 200


def test_deleted_file_is_saved_again(client, tmp_path):
    path = numbered_pdf(tmp_path / "d.pdf", 2)
    d = open_doc(client, path)
    path.unlink()
    assert save(client, d).status_code == 200
    assert page_texts(path) == ["Page 1", "Page 2"]


def test_save_as_elsewhere_moves_the_record(client, tmp_path):
    path, other = numbered_pdf(tmp_path / "e.pdf", 2), numbered_pdf(tmp_path / "other.pdf", 1)
    d = open_doc(client, path)
    outside_edit(path)
    assert save(client, d, path=str(other)).status_code == 200         # the picker already asked
    assert page_texts(other) == ["Page 1", "Page 2"]
    theirs = outside_edit(other)
    assert_refused(save(client, d), other, theirs)


def _restart(client, path, edit, old_meta):
    """A document restored by a second server, optionally from metadata without the record."""
    d = open_doc(client, path)
    edit(d)
    if old_meta:
        mf = Path(d["current_file"]).parent / "meta.json"
        meta = json.loads(mf.read_text())
        meta.pop("disk", None)
        mf.write_text(json.dumps(meta))
    return d, TestClient(create_app(), base_url=BASE)


@pytest.mark.parametrize("old_meta", [False, True])
def test_restored_document(client, tmp_path, old_meta):
    path = numbered_pdf(tmp_path / "r.pdf", 2)
    d, again = _restart(client, path, lambda d: op(client, d, "delete", pages=[2]), old_meta)
    with again as c2:
        ours = path.read_bytes()
        theirs = outside_edit(path)
        assert_refused(save(c2, d), path, theirs)
        path.write_bytes(ours)
        assert save(c2, d).status_code == 200
        assert page_texts(path) == ["Page 1"]


def test_old_metadata_after_a_save_asks_once(client, tmp_path):
    path = numbered_pdf(tmp_path / "o.pdf", 2)

    def edit(d):
        op(client, d, "delete", pages=[2])
        assert save(client, d).status_code == 200
    d, again = _restart(client, path, edit, True)
    with again as c2:
        assert_refused(save(c2, d), path, path.read_bytes())
        assert save(c2, d, overwrite=True).status_code == 200
        assert save(c2, d).status_code == 200


@pytest.mark.parametrize("password", [None, "pw"])
def test_change_during_open(tmp_path, monkeypatch, password):
    """The working copy and the record describe the same bytes, whenever the file changes."""
    src, ddir = numbered_pdf(tmp_path / "x.pdf", 2), tmp_path / "work"
    ddir.mkdir()
    kw = {"encryption": pymupdf.PDF_ENCRYPT_AES_256, "user_pw": "pw", "owner_pw": "pw"} if password else {}

    def write(n):
        doc = pymupdf.open()
        for i in range(n):
            doc.new_page()
        src.write_bytes(doc.tobytes(**kw))
    write(2)
    real = convert.open_pdf

    def racing(path, *a, **k):
        out = real(path, *a, **k)
        out[0].page_count
        if Path(path) == src:
            data = out[0].tobytes(encryption=pymupdf.PDF_ENCRYPT_KEEP)
            out[0].close()
            write(3)
            doc = pymupdf.open(stream=data, filetype="pdf")
            if password:
                doc.authenticate(password)
            return doc, out[1]
        return out
    monkeypatch.setattr(convert, "open_pdf", racing)
    res = convert.prepare_open(str(src), str(ddir), password, "x.pdf")
    kept = ddir / ("orig.pdf" if password else "v0001.pdf")
    assert res["disk"]["sha256"] == pdfutil.disk_id(kept)["sha256"]
    with pymupdf.open(ddir / "v0001.pdf") as v1:
        assert v1.page_count == res["info"]["page_count"] == 3


def test_change_while_waiting_for_a_lock(client, tmp_path, monkeypatch):
    path = numbered_pdf(tmp_path / "w.pdf", 1)
    d = open_doc(client, path)
    theirs = []

    def busy(src, dst):
        theirs.append(outside_edit(path))
        raise PermissionError(13, "in use", str(dst))
    monkeypatch.setattr(pdfutil, "_replace", busy)
    monkeypatch.setattr(pdfutil.sys, "platform", "win32")
    r = save(client, d)
    monkeypatch.undo()
    assert len(theirs) == 1
    assert_refused(r, path, theirs[0])
