"""The search index: reads during indexing, and what gets retried after a failure."""
import os
import sqlite3
import threading
import time
from collections import Counter

import httpx
import pytest

from app import index as index_mod
from app import ollama
from app.index import Index
from conftest import fake_embed


@pytest.fixture
def docs(tmp_path):
    d = tmp_path / "docs"
    d.mkdir()
    return d


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / "data" / "index.db"


@pytest.fixture
def idx(db_path):
    i = Index(db_path)
    yield i
    i.close()
    db_path.unlink()                    # Windows refuses if a connection is still open


def write(path, word: str, n: int) -> str:
    """A file that becomes n passages, all made of `word`."""
    path.write_text("\n\n".join([f"{word} " * (1000 // (len(word) + 1))] * n), encoding="utf-8")
    return str(path)


def fail_with(monkeypatch, make_error, only: str = "") -> list[str]:
    """Embedding documents fails (only those containing `only`). Returns the texts tried."""
    tried = []

    def embed(texts, kind):
        if kind == "document":
            tried.append(texts[0])
            if only in texts[0]:
                raise make_error()
        return fake_embed(texts, kind)
    monkeypatch.setattr(ollama, "embed", embed)
    return tried


def http_error(status: int) -> httpx.HTTPStatusError:
    req = httpx.Request("POST", "http://127.0.0.1/api/embed")
    return httpx.HTTPStatusError(str(status), request=req, response=httpx.Response(status, request=req))


# ---- reading while indexing ---------------------------------------------------------

def test_reads_during_indexing(idx, docs):
    p, other = docs / "a.md", write(docs / "b.md", "steady", 3)
    path = write(p, "old", 8)
    for f in (path, other):
        idx.add_source(f, "file")
        idx.index_file(f)
    problems, reads, stop = Counter(), Counter(), threading.Event()

    def check_status():
        assert [s["files"] for s in idx.sources_summary()] == [1, 1]
        s = idx.stats()
        assert s["files"] == 2 and s["chunks"] in (8, 15) and s["failed"] == []
        assert idx.file_info(path)["chunks"] in (5, 12)

    def check_search():
        assert {r["path"] for r in idx.search("steady", paths=[other])} == {other}
        assert idx.search("old new steady")

    def check_full_text():
        rows = idx.full_text([path], 100_000)
        assert (len(rows), {r["text"].split()[1] for r in rows}) in ((5, {"old"}), (12, {"new"}))

    def reader(check):
        while not stop.is_set():
            try:
                check()
                reads[check.__name__] += 1
            except Exception as e:  # noqa: BLE001
                problems[f"{check.__name__}: {type(e).__name__}"] += 1

    write(p, "old", 5)
    idx.index_file(path)
    threads = [threading.Thread(target=reader, args=(c,)) for c in (check_status, check_search, check_full_text)]
    for t in threads:
        t.start()
    try:
        end, n = time.monotonic() + 2, 0
        while time.monotonic() < end:
            n += 1
            write(p, *(("new", 12) if n % 2 else ("old", 5)))
            try:
                assert idx.index_file(path)["error"] is None
            except Exception as e:  # noqa: BLE001
                problems[f"index_file: {type(e).__name__}"] += 1
    finally:
        stop.set()
        for t in threads:
            t.join(10)
    assert not problems, dict(problems)
    assert len(reads) == 3 and n > 3


def test_status_answers_while_embedding(idx, docs, monkeypatch):
    path = write(docs / "a.md", "slow", 2)
    idx.add_source(path, "file")
    started, finish = threading.Event(), threading.Event()

    def embed(texts, kind):
        started.set()
        finish.wait(10)
        return fake_embed(texts, kind)
    monkeypatch.setattr(ollama, "embed", embed)
    t = threading.Thread(target=idx.sync)
    t.start()
    try:
        assert started.wait(5)
        got = []
        poll = threading.Thread(target=lambda: got.append((idx.sources_summary(), idx.stats())), daemon=True)
        poll.start()
        poll.join(2)
        assert got and got[0][1]["files"] == 0
    finally:
        finish.set()
        t.join(10)
    assert idx.stats()["files"] == 1


def test_scoped_search_during_sync_stays_in_scope(idx, docs, monkeypatch):
    b, a = write(docs / "b.md", "bravo", 1), write(docs / "a.md", "alpha", 6)
    for f in (b, a):
        idx.index_file(f)
    idx.add_source(str(docs), "folder")
    write(docs / "a.md", "alpha", 1)
    write(docs / "b.md", "bravo", 5)
    write(docs / "c.md", "charlie", 1)
    found = []

    def embed(texts, kind):
        if kind == "document" and "charlie" in texts[0]:        # a and b are done, c isn't
            found.extend(r["path"] for r in idx.search("alpha", paths=[a]))
        return fake_embed(texts, kind)
    monkeypatch.setattr(ollama, "embed", embed)
    idx.sync()
    assert set(found) == {a}


# ---- failures -----------------------------------------------------------------------

@pytest.mark.parametrize("make_error", [
    lambda: httpx.ConnectError("refused"), lambda: httpx.ReadTimeout("slow"),
    lambda: http_error(404), lambda: http_error(500), lambda: KeyError("embeddings"),
], ids=["down", "timeout", "no-model", "server-error", "bad-answer"])
@pytest.mark.parametrize("again", ["sync", "attach"])
def test_embed_failure_is_retried(idx, docs, monkeypatch, make_error, again):
    path = write(docs / "a.md", "words", 2)
    idx.add_source(path, "file")
    with monkeypatch.context() as m:
        fail_with(m, make_error)
        error = idx.index_file(path)["error"]
    assert idx.stats()["failed"] == [{"path": path, "error": error}]
    idx.sync() if again == "sync" else idx.index_file(path)
    assert idx.file_info(path) == {"path": path, "chunks": 2, "error": None}
    assert idx.search("words")
    assert "local AI" in error and "retried" in error and "Error" not in error


def test_unreadable_files_stay_cached(db_path, docs, monkeypatch):
    (docs / "empty.md").write_text("", encoding="utf-8")
    (docs / "broken.pdf").write_bytes(b"not a pdf")
    read = []
    real = index_mod.extract_chunks
    monkeypatch.setattr(index_mod, "extract_chunks", lambda p: read.append(p.name) or real(p))
    for _ in range(2):                                          # also after a restart
        i = Index(db_path)
        i.add_source(str(docs), "folder")
        i.sync()
        i.sync()
        failed = i.stats()["failed"]
        i.close()
    assert sorted(read) == ["broken.pdf", "empty.md"]
    assert len(failed) == 2 and not any("local AI" in f["error"] for f in failed)


def test_failures_from_older_versions_are_retried(db_path, docs):
    path = write(docs / "a.md", "words", 2)
    st = os.stat(path)
    db_path.parent.mkdir()
    db = sqlite3.connect(db_path)
    db.execute("create table files (path text primary key, mtime real, size integer, n_chunks integer, error text)")
    db.execute("insert into files values (?,?,?,0,'ConnectError: refused')", (path, st.st_mtime, st.st_size))
    db.commit()
    db.close()
    i = Index(db_path)
    i.add_source(path, "file")
    i.sync()
    try:
        assert i.file_info(path) == {"path": path, "chunks": 2, "error": None}
    finally:
        i.close()


@pytest.mark.parametrize("make_error", [lambda: httpx.ReadTimeout("slow"), lambda: http_error(404)],
                         ids=["timeout", "no-model"])
def test_sync_stops_when_the_ai_is_unavailable(idx, docs, monkeypatch, make_error):
    for n in range(5):
        write(docs / f"{n}.md", f"word{n}", 1)
    idx.add_source(str(docs), "folder")
    with monkeypatch.context() as m:
        tried = fail_with(m, make_error)
        idx.sync()
    assert len(tried) == 1
    assert idx.progress["state"] == "error" and "local AI" in idx.progress["error"]
    idx.sync()
    assert idx.progress["state"] == "idle"
    assert idx.stats() == {"files": 5, "chunks": 5, "failed": []}


def test_one_bad_file_does_not_block_the_rest(idx, docs, monkeypatch):
    for n in range(4):
        write(docs / f"{n}.md", f"word{n}", 1)
    idx.add_source(str(docs), "folder")
    fail_with(monkeypatch, lambda: http_error(400), only="word0")
    idx.sync()
    assert idx.progress["state"] == "idle" and idx.stats()["files"] == 3


def test_a_file_that_always_times_out_goes_last(idx, docs, monkeypatch):
    for n in range(4):
        write(docs / f"{n}.md", f"word{n}", 1)
    idx.add_source(str(docs), "folder")
    fail_with(monkeypatch, lambda: httpx.ReadTimeout("slow"), only="word0")
    idx.sync()
    idx.sync()
    assert idx.stats()["files"] == 3
