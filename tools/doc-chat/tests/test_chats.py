"""Saved chats: what is kept, what the model sees, and answers that stop half-way."""
import asyncio
import json
import time
from pathlib import Path

import pytest

from app import chats, ollama
from conftest import post


@pytest.fixture(autouse=True)
def no_chats(client):
    for c in client.get("/api/chats").json()["chats"]:
        post(client, f"/api/chats/{c['id']}/delete")


@pytest.fixture
def doc(client, tmp_path):
    p = tmp_path / "lease.md"
    p.write_text("The rent is 2,150 a month.", encoding="utf-8")
    path = post(client, "/api/sources/files", {"paths": [str(p)]})["files"][0]["path"]
    yield path
    client.post("/api/sources/remove", json={"path": path})


@pytest.fixture
def model(monkeypatch):
    """The messages of each call; `say` sets the next answers."""
    calls = []

    def say(*pieces):
        def stream(messages):
            calls.append(messages)
            for p in pieces:
                if isinstance(p, Exception):
                    raise p
                yield p() if callable(p) else p
        monkeypatch.setattr(ollama, "chat_stream", stream)
    calls_say = type("Model", (), {"calls": calls, "say": staticmethod(say)})
    say("It is ", "2,150 [1].")
    return calls_say


def ask(client, question, expect=200, **body):
    r = client.post("/api/chat", json={"question": question, **body})
    assert r.status_code == expect, r.text
    return [json.loads(line) for line in r.text.splitlines()] if expect == 200 else r.json()


def test_chat_is_saved_and_continued(client, doc, model):
    cid = ask(client, "How much\n is the rent?", paths=[doc])[0]["id"]
    ask(client, "And yearly?", chat_id=cid, paths=[doc])
    assert [m["content"] for m in model.calls[1][1:3]] == ["How much\n is the rent?", "It is 2,150 [1]."]
    c = client.get(f"/api/chats/{cid}").json()
    assert c["title"] == "How much is the rent?"
    assert c["files"] == [{"path": doc, "name": "lease.md", "error": None}]
    assert [(m["role"], m["content"]) for m in c["messages"]] == [
        ("user", "How much\n is the rent?"), ("assistant", "It is 2,150 [1]."),
        ("user", "And yearly?"), ("assistant", "It is 2,150 [1].")]
    a = c["messages"][1]
    assert a["incomplete"] is None and a["sources"][0]["path"] == doc and "2,150" in a["sources"][0]["snippet"]
    assert [x["id"] for x in client.get("/api/chats").json()["chats"]] == [cid]


def test_long_chats_keep_working(client, doc, model):
    model.say("a" * 25_000)
    cid = ask(client, "0")[0]["id"]
    for i in range(1, 25):
        ask(client, str(i), chat_id=cid)
    assert len(client.get(f"/api/chats/{cid}").json()["messages"]) == 50
    assert [m["content"] for m in model.calls[-1] if m["role"] == "user"][:-1] == ["21", "22", "23"]


def test_newest_first(client, doc, model):
    a, b = ask(client, "a")[0]["id"], ask(client, "b")[0]["id"]
    ask(client, "again", chat_id=a)
    assert [c["id"] for c in client.get("/api/chats").json()["chats"]] == [a, b]


def test_removed_file_is_marked(client, doc, model):
    cid = ask(client, "q", paths=[doc])[0]["id"]
    post(client, "/api/sources/remove", {"path": doc})
    assert client.get(f"/api/chats/{cid}").json()["files"][0]["error"] == "No longer in your sources."


def test_failed_answers(client, doc, model):
    model.say(RuntimeError("model gone"))
    ev = ask(client, "nothing")
    assert [e["type"] for e in ev] == ["chat", "sources", "error", "done"] and ev[2]["error"] == "model gone"
    model.say()
    assert "no answer" in ask(client, "silence")[2]["error"]
    assert client.get("/api/chats").json()["chats"] == []            # nothing worth keeping
    model.say("Half ", RuntimeError("model gone"))
    cid = ask(client, "half")[0]["id"]
    last = client.get(f"/api/chats/{cid}").json()["messages"][-1]
    assert (last["content"], last["incomplete"]) == ("Half ", "model gone")


def test_deleted_while_answering_stays_deleted(client, doc, model):
    cid = ask(client, "first")[0]["id"]
    model.say("one ", lambda: post(client, f"/api/chats/{cid}/delete") and "two")
    ask(client, "second", chat_id=cid)
    assert client.get(f"/api/chats/{cid}").status_code == 404
    assert ask(client, "third", expect=404, chat_id=cid)["detail"] == "This chat was deleted."


def test_two_windows_on_one_chat_lose_nothing(client, doc, model):
    cid = ask(client, "first")[0]["id"]

    def other_window():
        model.say("inner")
        ask(client, "second window", chat_id=cid)
        return "outer"
    model.say("start ", other_window)
    ask(client, "first window", chat_id=cid)
    got = [m["content"] for m in client.get(f"/api/chats/{cid}").json()["messages"]]
    assert got[2:] == ["first window", "start outer", "second window", "inner"]


def test_unsaved_answer_is_reported(client, doc, model, monkeypatch):
    def full(*_a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(chats.ChatStore, "_write", full)
    ev = ask(client, "q")
    assert [e["type"] for e in ev] == ["chat", "sources", "token", "token", "unsaved", "done"]
    assert client.get("/api/chats").json()["chats"] == []
    assert "No space left" in ev[4]["error"]


def test_damaged_and_bad_ids(client, doc, model):
    cid = ask(client, "good")[0]["id"]
    from app.main import DATA_DIR
    bad = DATA_DIR / "chats" / "aaaaaaaaaaaa.json"
    for text in ("{", "[]", "{}"):
        bad.write_text(text, encoding="utf-8")
        listed = {c["id"]: c for c in client.get("/api/chats").json()["chats"]}
        assert set(listed) == {cid, bad.stem} and listed[bad.stem]["error"] and not listed[cid]["error"]
        assert client.get(f"/api/chats/{bad.stem}").status_code == 500
        ask(client, "hello", expect=500, chat_id=bad.stem)
        assert bad.read_text("utf-8") == text
    post(client, f"/api/chats/{bad.stem}/delete")
    assert not bad.exists()
    for x in ("zzzzzzzzzzzz", "..%5C..%5Cindex", "a" * 12 + "%0A"):
        assert client.get(f"/api/chats/{x}").status_code == 404
        assert client.post(f"/api/chats/{x}/delete", json={}).status_code == 404


def ask_and_stop(client, monkeypatch, stream, after):
    """Ask, and close the connection once `after(body so far)`. Returns the events received."""
    monkeypatch.setattr(ollama, "chat_stream", stream)
    body, sent = json.dumps({"question": "Stop me half-way"}).encode(), []

    async def go():
        gone, asked = asyncio.Event(), []

        async def receive():
            if not asked:
                asked.append(1)
                return {"type": "http.request", "body": body, "more_body": False}
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(m):
            sent.append(m.get("body", b""))
            if after(b"".join(sent)):
                gone.set()
                await asyncio.sleep(0)

        await asyncio.wait_for(client.app({
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1", "method": "POST",
            "scheme": "http", "path": "/api/chat", "raw_path": b"/api/chat", "query_string": b"", "root_path": "",
            "headers": [(b"host", b"127.0.0.1:47660"), (b"content-type", b"application/json")],
            "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 47660), "state": {}}, receive, send), 10)
    asyncio.run(go())
    return [json.loads(line) for line in b"".join(sent).splitlines()]


def test_stopped_answer_is_saved(client, doc, monkeypatch):
    def endless(messages):
        while True:
            yield "word "
    ev = ask_and_stop(client, monkeypatch, endless, lambda got: got.count(b"token") == 3)
    a = client.get(f"/api/chats/{ev[0]['id']}").json()["messages"][-1]
    assert a["content"].startswith("word word") and a["incomplete"] == "Stopped before it finished."


def test_stopped_while_thinking_saves_nothing(client, doc, monkeypatch):
    def slow(messages):
        time.sleep(0.5)
        yield "late "
        yield "answer"
    ev = ask_and_stop(client, monkeypatch, slow, lambda got: b'"sources"' in got)
    assert [e["type"] for e in ev][:2] == ["chat", "sources"] and "saved" not in [e["type"] for e in ev]
    assert client.get("/api/chats").json()["chats"] == []


def test_unreadable_moment_never_replaces_a_chat(client, doc, model, monkeypatch):
    """A virus scanner, say, may hold the file: that isn't a missing chat."""
    cid = ask(client, "first")[0]["id"]
    real, calls = Path.read_text, []

    def busy(self, *a, **k):
        if self.suffix == ".json" and len(calls) < 2:
            calls.append(1)
            if len(calls) == 2:                         # the read in add()
                raise PermissionError(13, "in use")
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "read_text", busy)
    ev = ask(client, "second", chat_id=cid)
    assert "unsaved" in [e["type"] for e in ev]
    assert [m["content"] for m in client.get(f"/api/chats/{cid}").json()["messages"]] == ["first", "It is 2,150 [1]."]


def test_disk_full_at_the_end_keeps_the_start(client, doc, model, monkeypatch):
    def full(*_a):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(chats.ChatStore, "finish", full)
    ev = ask(client, "q")
    assert ev[-2]["type"] == "unsaved"
    assert client.get(f"/api/chats/{ev[0]['id']}").json()["messages"][1]["content"] == "It is "
