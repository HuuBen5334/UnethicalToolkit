"""AI Assistant: asking about the open PDF, saved chats. The model is faked (no Ollama needed)."""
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
