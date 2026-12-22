"""The HTTP API with fake models: sources, uploads, chat, security."""
import json
import shutil
import sys
import time
from types import SimpleNamespace
from urllib.parse import quote

import pytest

from conftest import BASE, SAMPLES, post, wait_synced


def test_health_and_status(client):
    assert client.get("/api/health").json() == {"ok": True}
    s = client.get("/api/status").json()
    assert set(s) >= {"native_picker", "ollama", "sources", "index", "progress"}
    assert s["native_picker"] is (sys.platform == "darwin")
    o = s["ollama"]
    assert o["running"] is False and o["chat_ready"] is False
    assert o["download_url"] == "https://ollama.com/download"
    assert o["chat_model"] and o["embed_model"]


def test_security(client):
    assert client.get("/api/status", headers={"host": "evil.example:47660"}).status_code == 403
    assert client.get("/api/status", headers={"host": "127.0.0.1:8765"}).status_code == 403
    assert client.get("/api/status", headers={"host": "localhost:47660"}).status_code == 200
    assert client.post("/api/sources/files", data={"paths": "x"}).status_code == 415
    assert client.post("/api/upload", content=b"hi").status_code == 403


def test_attach_files_and_chat(client, tmp_path, monkeypatch):
    docs = tmp_path / "docs"
    shutil.copytree(SAMPLES, docs)
    paths = [str(p) for p in sorted(docs.iterdir())]
    r = post(client, "/api/sources/files", {"paths": paths})
    assert [f["error"] for f in r["files"]] == [None, None, None]
    names = {f["name"] for f in r["files"]}
    assert names == {"Apartment-lease.pdf", "Lisbon-trip.md", "Q1-planning-notes.docx"}
    lease = next(f["path"] for f in r["files"] if f["name"].endswith(".pdf"))

    from app import ollama
    seen = {}

    def fake_chat(messages):
        seen["messages"] = messages
        yield "Rent is $2,150 "
        yield "a month [1]."
    monkeypatch.setattr(ollama, "chat_stream", fake_chat)

    with client.stream("POST", "/api/chat", json={"question": "How much is the rent?", "paths": [lease]}) as resp:
        assert resp.status_code == 200
        events = [json.loads(line) for line in resp.iter_lines() if line]
    assert [e["type"] for e in events] == ["chat", "sources", "token", "saved", "token", "done"]
    assert all(s["path"] == lease for s in events[1]["sources"])
    assert events[1]["sources"][0]["page"] == 1
    assert "".join(e["text"] for e in events if e["type"] == "token") == "Rent is $2,150 a month [1]."
    assert "2,150" in seen["messages"][-1]["content"]          # the lease was read in full

    # Without attachments: hybrid search over every source.
    with client.stream("POST", "/api/chat", json={"question": "Pena Palace tickets in Sintra"}) as resp:
        events = [json.loads(line) for line in resp.iter_lines() if line]
    found = [s["name"] for s in events[1]["sources"]]
    assert len(found) == 3 and "Lisbon-trip.md" in found[:2]     # every source searched (fake embeddings)

    for p in paths:
        post(client, "/api/sources/remove", {"path": p})
    assert client.get("/api/status").json()["index"]["files"] == 0


def test_folder_source(client, tmp_path):
    root = tmp_path / "Folder with spaces"
    (root / "sub").mkdir(parents=True)
    (root / "a.md").write_text("# Alpha\nThe alpha project ships in May.", encoding="utf-8")
    (root / "sub" / "b.txt").write_text("Beta notes: budget is 4,500 dollars.", encoding="utf-8")
    (root / "skip.bin").write_bytes(b"\0\1")
    (root / ".hidden.md").write_text("hidden", encoding="utf-8")
    (root / "node_modules").mkdir()
    (root / "node_modules" / "x.md").write_text("ignored", encoding="utf-8")
    sibling = tmp_path / "Folder with spaces2"           # shares a name prefix: not counted
    sibling.mkdir()
    (sibling / "c.md").write_text("Other folder entirely.", encoding="utf-8")

    t0 = time.time()
    post(client, "/api/sources/folder", {"paths": [str(root)]})
    s = wait_synced(client, t0)
    t1 = time.time()
    post(client, "/api/sources/folder", {"paths": [str(sibling)]})
    s = wait_synced(client, t1)
    folders = {x["name"]: x for x in s["sources"] if x["kind"] == "folder"}
    assert folders["Folder with spaces"]["files"] == 2
    assert folders["Folder with spaces2"]["files"] == 1

    t2 = time.time()
    (root / "sub" / "b.txt").write_text("Beta notes changed: budget is 9,000 dollars.", encoding="utf-8")
    post(client, "/api/reindex", {})
    wait_synced(client, t2)

    for f in (root, sibling):
        post(client, "/api/sources/remove", {"path": str(f.resolve())})
    s = client.get("/api/status").json()
    assert s["sources"] == [] and s["index"]["files"] == 0
    post(client, "/api/reindex", {}, expect=400)


def test_status_is_never_done_with_older_counts(client, monkeypatch):
    from app.main import index
    real = index.sources_summary

    def finishes_meanwhile():
        counts = real()
        index.progress = {"state": "idle", "finished_at": time.time(), "indexed": 1}
        return counts
    monkeypatch.setattr(index, "progress", {"state": "indexing", "done": 0, "total": 1, "current": None})
    monkeypatch.setattr(index, "sources_summary", finishes_meanwhile)
    assert client.get("/api/status").json()["progress"]["state"] == "indexing"


def test_upload_copy_and_remove(client):
    data = (SAMPLES / "Lisbon-trip.md").read_bytes()
    r = client.post("/api/upload", content=data,
                    headers={"X-Doc-Chat": "1", "X-Filename": quote("CON.md"), "Content-Type": "application/octet-stream"})
    assert r.status_code == 200, r.text
    f = r.json()["files"][0]
    assert f["error"] is None and f["name"] == "_CON.md"          # a reserved name on Windows
    r2 = client.post("/api/upload", content=data,
                     headers={"X-Doc-Chat": "1", "X-Filename": quote("C:\\Users\\x\\trip notes.md")})
    f2 = r2.json()["files"][0]
    assert f2["name"] == "trip notes.md"                          # Windows path stripped to the name
    from pathlib import Path
    for x in (f, f2):
        assert Path(x["path"]).is_file()
        post(client, "/api/sources/remove", {"path": x["path"]})
        assert not Path(x["path"]).exists()                      # our copy is deleted


def test_unsupported_and_missing(client, tmp_path):
    r = client.post("/api/upload", content=b"x", headers={"X-Doc-Chat": "1", "X-Filename": "a.exe"})
    assert r.status_code == 400
    (tmp_path / "a.xyz").write_text("x")
    files = post(client, "/api/sources/files", {"paths": [str(tmp_path / "a.xyz"), str(tmp_path / "none.md")]})["files"]
    assert "Unsupported" in files[0]["error"] and files[1]["error"] == "File not found."
    post(client, "/api/sources/folder", {"paths": [str(tmp_path / "nope")]}, expect=400)
    post(client, "/api/sources/remove", {"path": str(tmp_path / "nope")}, expect=404)
    post(client, "/api/open", {"path": str(tmp_path / "a.xyz")}, expect=404)     # only indexed files
    post(client, "/api/chat", {"question": "hi", "paths": [str(tmp_path / "none.md")]}, expect=400)


@pytest.mark.skipif(sys.platform == "darwin", reason="would show the macOS picker")
def test_no_native_picker_off_mac(client):
    post(client, "/api/sources/files", {}, expect=501)
    post(client, "/api/sources/folder", {}, expect=501)


def test_shutdown_endpoint(client):
    from app.main import app
    post(client, "/api/shutdown", {}, expect=409)
    fake = SimpleNamespace(should_exit=False)
    app.state.server = fake
    try:
        post(client, "/api/shutdown", {})
        assert fake.should_exit is True
    finally:
        del app.state.server
    assert client.post("/api/shutdown", content=b"{}", headers={"content-type": "text/plain"}).status_code == 415


def test_ollama_retry_endpoint(client, monkeypatch):
    from app import ollama
    monkeypatch.setattr(ollama, "find_binary", lambda: None)
    r = post(client, "/api/ollama/retry", {})
    assert "started" in r
    ollama.manager._thread.join(10)
    o = client.get("/api/status").json()["ollama"]
    assert o["state"] == "missing" and o["installed"] is False


def test_page_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "Doc Chat" in r.text
    js, css = client.get("/app.js"), client.get("/app.css")
    assert "ollama/retry" in js.text and "window.workbench" in js.text and js.headers["content-type"].startswith("text/javascript")
    assert ":root" in css.text and css.headers["content-type"].startswith("text/css")
