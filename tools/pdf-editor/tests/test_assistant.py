"""AI Assistant: asking about the open PDF, saved chats. The model is faked (no Ollama needed)."""
import asyncio
import json

import pytest

from app import assistant, ollama
from conftest import open_doc, text_pdf


@pytest.fixture
def fake_model(monkeypatch):
    seen = {}

    def chat_stream(messages):
        seen["messages"] = messages
        yield "The deposit is $2,900 "
        yield "[1]."

    def no_embed(texts, kind):
        raise RuntimeError("no embedding model")

    monkeypatch.setattr(ollama, "chat_stream", chat_stream)
    monkeypatch.setattr(ollama, "embed", no_embed)
    return seen


def ask(client, **body):
    r = client.post("/api/assistant/ask", json=body)
    assert r.status_code == 200, r.text
    return [json.loads(line) for line in r.text.splitlines() if line.strip()]


def test_ask_about_pdf_and_saved_chat(client, tmp_path, fake_model):
    d = open_doc(client, text_pdf(tmp_path / "lease.pdf", [["Lease for 12 Harbor Street"], ["Deposit: $2,900"]]))
    ev = ask(client, question="How much is the deposit?", doc_id=d["id"])
    kinds = [e["type"] for e in ev]
    assert kinds[0] == "chat" and kinds[1] == "sources" and kinds[-1] == "done" and "error" not in kinds
    assert "".join(e["text"] for e in ev if e["type"] == "token") == "The deposit is $2,900 [1]."
    assert [s["page"] for s in ev[1]["sources"]] == [1, 2]          # short PDF: read whole
    prompt = fake_model["messages"][-1]["content"]
    assert "Deposit: $2,900" in prompt and "(page 2)" in prompt

    cid = ev[0]["id"]
    chats = client.get("/api/chats").json()["chats"]
    assert chats[0]["id"] == cid and chats[0]["doc_name"] == "lease.pdf" and chats[0]["messages"] == 2
    # A follow-up in the same chat sends the earlier turns along.
    ask(client, question="And the address?", chat_id=cid, doc_id=d["id"])
    assert [m["role"] for m in fake_model["messages"]][1:3] == ["user", "assistant"]
    assert len(client.get(f"/api/chats/{cid}").json()["messages"]) == 4
    assert client.post(f"/api/chats/{cid}/delete", json={}).status_code == 200
    assert client.get(f"/api/chats/{cid}").status_code == 404


def test_general_question_without_pdf(client, fake_model):
    ev = ask(client, question="What is a PDF?")
    assert ev[1]["sources"] == []
    assert fake_model["messages"][0]["content"] == assistant.SYSTEM_FREE


def test_long_pdf_is_searched(client, tmp_path, fake_model, monkeypatch):
    monkeypatch.setattr(assistant, "WHOLE_DOC_CHARS", 200)
    pages = [[f"Filler page {i} about weather and gardening."] for i in range(30)]
    pages[17] = ["The cancellation fee is 75 dollars."]
    d = open_doc(client, text_pdf(tmp_path / "long.pdf", pages))
    ev = ask(client, question="What is the cancellation fee?", doc_id=d["id"])
    pages_sent = [s["page"] for s in ev[1]["sources"]]
    assert 18 in pages_sent and len(pages_sent) <= assistant.TOP_K   # keyword fallback found it


def test_scanned_pdf_without_text(client, tmp_path, fake_model):
    import pymupdf
    p = tmp_path / "scan.pdf"
    doc = pymupdf.open()
    doc.new_page()
    doc.save(p)
    d = open_doc(client, p)
    r = client.post("/api/assistant/ask", json={"question": "Summary?", "doc_id": d["id"]})
    assert r.status_code == 400 and r.json()["code"] == "no_text"


def test_bad_chat_ids(client):
    assert client.get("/api/chats/../../etc").status_code == 404
    assert client.get("/api/chats/zzzzzzzzzzzz").status_code == 404


def test_chat_stays_with_its_pdf(client, tmp_path, fake_model):
    a = open_doc(client, text_pdf(tmp_path / "a.pdf", [["Alpha"]]))
    b = open_doc(client, text_pdf(tmp_path / "b.pdf", [["Beta"]]))
    cid = ask(client, question="What is this?", doc_id=a["id"])[0]["id"]
    free = ask(client, question="Hello?")[0]["id"]
    for chat in (cid, free):
        before = client.get(f"/api/chats/{chat}").json()
        r = client.post("/api/assistant/ask", json={"question": "And this?", "chat_id": chat, "doc_id": b["id"]})
        assert r.status_code == 409 and r.json()["code"] == "other_doc"
        assert client.get(f"/api/chats/{chat}").json() == before
    # The same PDF saved under another name, or closed and opened again, keeps its chat.
    client.post(f"/api/docs/{a['id']}/save", json={"path": str(tmp_path / "a2.pdf")})
    ask(client, question="Still here?", chat_id=cid, doc_id=a["id"])
    client.post(f"/api/docs/{a['id']}/close", json={})
    again = open_doc(client, tmp_path / "a2.pdf")
    ask(client, question="Back?", chat_id=cid, doc_id=again["id"])
    c = client.get(f"/api/chats/{cid}").json()
    assert c["doc_name"] == "a2.pdf" and len(c["messages"]) == 6


def test_stopped_answer_is_saved(client, monkeypatch):
    def endless(messages):
        while True:
            yield "word "
    monkeypatch.setattr(ollama, "chat_stream", endless)
    body = json.dumps({"question": "Stop me half-way"}).encode()
    sent = []

    async def go():
        gone = asyncio.Event()

        async def receive():
            if not sent:
                sent.append(b"")
                return {"type": "http.request", "body": body, "more_body": False}
            await gone.wait()
            return {"type": "http.disconnect"}

        async def send(m):
            sent.append(m.get("body", b""))
            if len(sent) > 6:
                gone.set()
                await asyncio.sleep(0)

        await asyncio.wait_for(client.app({
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"}, "http_version": "1.1", "method": "POST",
            "scheme": "http", "path": "/api/assistant/ask", "raw_path": b"/api/assistant/ask", "query_string": b"",
            "root_path": "", "headers": [(b"host", b"127.0.0.1:47668"), (b"content-type", b"application/json")],
            "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 47668), "state": {}}, receive, send), 10)
        cid = json.loads(b"".join(sent).splitlines()[0])["id"]
        f = client.app.state.settings.data_dir / "chats" / f"{cid}.json"
        return json.loads(f.read_text("utf-8"))["messages"] if f.exists() else []

    q, a = asyncio.run(go())
    assert q["content"] == "Stop me half-way" and a["content"].startswith("word ")


def test_pdf_text_is_read_under_the_reader_lock(client, tmp_path, fake_model, monkeypatch):
    import pymupdf
    ws = client.app.state.ws
    d = open_doc(client, text_pdf(tmp_path / "lock.pdf", [["One"], ["Two"]]))
    held, real = [], pymupdf.Page.get_text
    monkeypatch.setattr(pymupdf.Page, "get_text",
                        lambda *a, **k: (held.append(ws.reader.lock._is_owned()), real(*a, **k))[1])
    ask(client, question="What?", doc_id=d["id"])
    assert held == [True, True]


def test_chat_deleted_while_answering_stays_deleted(client, monkeypatch):
    monkeypatch.setattr(ollama, "chat_stream", lambda m: iter(["hi"]))
    cid = ask(client, question="First")[0]["id"]

    def deleted_meanwhile(messages):
        yield "one "
        assert client.post(f"/api/chats/{cid}/delete", json={}).status_code == 200
        yield "two"
    monkeypatch.setattr(ollama, "chat_stream", deleted_meanwhile)
    ask(client, question="Second", chat_id=cid)
    assert client.get(f"/api/chats/{cid}").status_code == 404
