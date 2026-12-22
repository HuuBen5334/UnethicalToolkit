"""The search index: reads during indexing, and what gets retried after a failure."""
import os
import sqlite3
import threading
import time
from collections import Counter
from pathlib import Path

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
    idx.add_source(str(docs), "folder")
    for f in (b, a):
        idx.index_file(f)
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
    assert idx.stats()["failed"] == [{"path": path, "error": error, "ai_unavailable": True}]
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
    assert len(failed) == 2 and not any(f["ai_unavailable"] or "local AI" in f["error"] for f in failed)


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


# ---- sources that change meanwhile --------------------------------------------------

def during_embedding(monkeypatch, action) -> None:
    """Runs action() while the first document is being embedded."""
    todo = [action]

    def embed(texts, kind):
        if kind == "document" and todo:
            todo.pop()()
        return fake_embed(texts, kind)
    monkeypatch.setattr(ollama, "embed", embed)


def during_scan(monkeypatch, action) -> list:
    """Runs action() when a folder has been listed, before the result is used.
    Returns [action] until then."""
    todo, real = [action], index_mod.find_files

    def find_files(*args):
        found = real(*args)
        if todo:
            todo.pop()()
        return found
    monkeypatch.setattr(index_mod, "find_files", find_files)
    return todo


def run_background_syncs(start) -> None:
    before = set(threading.enumerate())
    start()
    for t in set(threading.enumerate()) - before:
        t.join(10)
        assert not t.is_alive()


@pytest.mark.parametrize("how", ["sync", "attach"])
def test_a_source_removed_while_embedding_stays_removed(idx, docs, monkeypatch, how):
    path = write(docs / "a.md", "secret", 2)
    idx.add_source(path, "file")

    def remove():
        idx.remove_source(path)
        idx.prune()
    during_embedding(monkeypatch, remove)
    idx.sync() if how == "sync" else idx.index_file(path)
    assert not idx.has_file(path) and idx.search("secret") == []


@pytest.mark.parametrize("folder, kept", [("sub", True), ("node_modules", False), (".hidden", False)])
def test_a_removed_file_can_still_be_in_a_folder_source(idx, docs, monkeypatch, folder, kept):
    (docs / folder).mkdir()
    path = write(docs / folder / "a.md", "words", 2)
    idx.add_source(str(docs), "folder")
    idx.add_source(path, "file")
    during_embedding(monkeypatch, lambda: idx.remove_source(path))
    idx.index_file(path)
    assert idx.has_file(path) is kept


def test_a_file_without_a_source_is_not_indexed(idx, docs):
    path = write(docs / "a.md", "words", 2)
    assert idx.index_file(path) is None and idx.search("words") == []


@pytest.mark.parametrize("how", ["sync", "prune"])
@pytest.mark.parametrize("known", [False, True], ids=["new", "known"])
def test_a_file_attached_during_a_scan_stays(idx, docs, tmp_path, monkeypatch, how, known):
    other = tmp_path / "other"
    other.mkdir()
    path = write(other / "b.md", "bravo", 2)
    idx.add_source(str(docs), "folder")
    if known:                           # its folder is swapped for the file itself
        idx.add_source(str(other), "folder")
        idx.index_file(path)
        idx.remove_source(str(other))

    def attach():
        idx.add_source(path, "file")
        assert idx.index_file(path)["chunks"] == 2
    todo = during_scan(monkeypatch, attach)
    getattr(idx, how)()
    if todo:                            # prune() doesn't have to scan
        attach()
    assert idx.file_info(path) == {"path": path, "chunks": 2, "error": None}


def test_a_folder_added_during_a_sync_is_indexed_after_it(idx, docs, tmp_path, monkeypatch):
    write(docs / "a.md", "alpha", 1)
    other = tmp_path / "other"
    other.mkdir()
    path = write(other / "b.md", "bravo", 1)
    idx.add_source(str(docs), "folder")
    started = []

    def add():
        idx.add_source(str(other), "folder")
        started.append(idx.sync_in_background())
    during_embedding(monkeypatch, add)
    run_background_syncs(idx.sync_in_background)
    assert started == [False]
    assert idx.has_file(path) and idx.progress["state"] == "idle"


def test_not_done_while_another_sync_is_waiting(idx, docs, monkeypatch):
    idx.add_source(write(docs / "a.md", "alpha", 1), "file")
    real, after = idx.sync, []

    def sync():
        real()
        after.append(idx.progress["state"])
    monkeypatch.setattr(idx, "sync", sync)
    during_embedding(monkeypatch, idx.sync_in_background)
    run_background_syncs(idx.sync_in_background)
    assert after == ["scanning", "idle"]


def test_one_sync_at_a_time(idx, monkeypatch):
    go, lock, running, most, runs = threading.Event(), threading.Lock(), [], [], []

    def sync():
        with lock:
            running.append(1)
            most.append(len(running))
            runs.append(1)
        go.wait(10)
        with lock:
            running.pop()
    monkeypatch.setattr(idx, "sync", sync)
    started = []

    def ask_three_times():
        started.extend(idx.sync_in_background() for _ in range(3))
        go.set()
    run_background_syncs(ask_three_times)
    assert started == [True, False, False]
    assert max(most) == 1 and len(runs) == 2        # the later requests share one more run


# ---- deleted or out of reach --------------------------------------------------------

def unplug(monkeypatch, docs) -> None:
    docs.rename(docs.with_name("unplugged"))
    monkeypatch.setattr(index_mod, "volume", lambda path: docs.with_name("no drive"), raising=False)


@pytest.mark.parametrize("kind", ["folder", "file"])
def test_files_on_an_unavailable_drive_stay_indexed(idx, docs, monkeypatch, kind):
    path = write(docs / "a.md", "words", 2)
    idx.add_source(str(docs) if kind == "folder" else path, kind)
    idx.sync()
    with monkeypatch.context() as m:
        unplug(m, docs)
        idx.sync()
        idx.prune()
        assert idx.file_info(path)["chunks"] == 2 and idx.search("words")
        docs.with_name("unplugged").rename(docs)
    tried = fail_with(monkeypatch, lambda: AssertionError("embedded again"))
    idx.sync()
    assert tried == [] and idx.stats() == {"files": 1, "chunks": 2, "failed": []}


def test_a_source_on_an_unavailable_drive_can_be_removed(idx, docs, monkeypatch):
    path = write(docs / "a.md", "words", 2)
    idx.add_source(str(docs), "folder")
    idx.sync()
    unplug(monkeypatch, docs)
    idx.remove_source(str(docs))
    idx.prune()
    assert not idx.has_file(path)


@pytest.mark.parametrize("what", ["file", "subfolder", "source"])
def test_deleted_files_are_dropped(idx, docs, what):
    (docs / "sub").mkdir()
    path = write(docs / "sub" / "a.md", "words", 2)
    idx.add_source(str(docs), "folder")
    idx.sync()
    os.unlink(path)
    if what != "file":
        (docs / "sub").rmdir()
    if what == "source":
        docs.rmdir()
    idx.sync()
    assert idx.stats()["files"] == 0


def test_files_in_a_folder_that_cannot_be_listed_stay_indexed(idx, docs, monkeypatch):
    sub = docs / "sub"
    sub.mkdir()
    kept, deleted = write(sub / "a.md", "words", 2), write(docs / "b.md", "bravo", 1)
    idx.add_source(str(docs), "folder")
    idx.sync()
    os.unlink(deleted)
    real = os.scandir

    def scandir(path="."):
        if str(path) == str(sub):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path)
    monkeypatch.setattr(os, "scandir", scandir)
    idx.sync()
    assert idx.has_file(kept) and not idx.has_file(deleted)


@pytest.mark.skipif(os.name != "nt", reason="drive letters")
def test_a_missing_drive_is_not_a_deleted_folder(docs):
    free = next(d for d in "QRSTUVWXYZ" if not os.path.exists(f"{d}:\\"))
    assert not index_mod.deleted(f"{free}:\\docs") and not index_mod.deleted(f"{free}:\\")
    assert index_mod.deleted(str(docs / "gone")) and not index_mod.deleted(str(docs))


def test_a_volume_on_a_mac_is_not_the_whole_disk(monkeypatch):
    monkeypatch.setattr(index_mod.sysutil, "IS_MAC", True)
    assert index_mod.volume("/Volumes/USB/docs/a.md") == Path("/Volumes/USB")
    assert index_mod.volume("/Users/u/docs") == Path("/")
