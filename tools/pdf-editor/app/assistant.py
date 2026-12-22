"""AI Assistant: chat about the open PDF with a model running in Ollama on this computer
(the same local models Doc Chat uses). Chats are saved so the Start tab can list them.

- Short PDFs are given to the model whole; long ones are searched (embeddings when the
  embedding model is there, word matching otherwise) and the best passages are sent.
- Ollama is only looked for / started when the assistant is first opened, and stopped
  on quit if (and only if) PDF Editor started it.
"""
from __future__ import annotations

import json
import math
import os
import re
import secrets
import threading
import time
from collections import Counter
from pathlib import Path

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import ollama
from .errors import ApiError
from .workspace import same_file_key

WHOLE_DOC_CHARS = 24_000      # PDFs with less text than this are read in full
CHUNK_CHARS = 1_200
TOP_K = 6
MAX_CHATS = 200
HISTORY_TURNS = 6

SYSTEM_DOC = """You are the AI assistant in a PDF editor. Answer questions about the user's PDF.
Use ONLY the numbered passages given with each question. Cite them inline like [1] or [2][3] right after the facts they support.
If the passages don't contain the answer, say so clearly and don't guess.
Answer in the user's language. Be concise; use short lists when they help."""

SYSTEM_FREE = """You are the AI assistant in a PDF editor, running locally on the user's computer.
No PDF is open, so answer from general knowledge, and say when you aren't sure.
Answer in the user's language. Be concise; use short lists when they help."""

_ID = re.compile(r"^[a-f0-9]{12}$")
_WORD = re.compile(r"\w{2,}", re.UNICODE)


# ---- saved chats -------------------------------------------------------------------------

class ChatStore:
    """One JSON file per chat in DATA/chats."""

    def __init__(self, root: Path):
        self.root = root
        self.lock = threading.Lock()
        self.deleted: set[str] = set()      # an answer still being written must not bring its chat back

    def _file(self, cid: str) -> Path:
        if not _ID.match(cid or ""):
            raise ApiError(404, "No such chat.", "no_chat")
        return self.root / f"{cid}.json"

    def get(self, cid: str) -> dict:
        try:
            return json.loads(self._file(cid).read_text("utf-8"))
        except (OSError, ValueError):
            raise ApiError(404, "No such chat.", "no_chat") from None

    def put(self, chat: dict) -> None:
        with self.lock:
            self.root.mkdir(parents=True, exist_ok=True)
            f = self._file(chat["id"])
            if chat["id"] in self.deleted:
                return
            tmp = f.with_suffix(".part")
            tmp.write_text(json.dumps(chat, ensure_ascii=False), "utf-8")
            tmp.replace(f)
            self._prune()

    def delete(self, cid: str) -> None:
        with self.lock:
            self._file(cid).unlink(missing_ok=True)
            self.deleted.add(cid)

    def list(self) -> list[dict]:
        out = []
        for f in self.root.glob("*.json") if self.root.is_dir() else []:
            try:
                c = json.loads(f.read_text("utf-8"))
            except (OSError, ValueError):
                continue
            out.append({k: c.get(k) for k in ("id", "title", "doc_name", "doc_path", "created", "updated")}
                       | {"messages": len(c.get("messages", []))})
        return sorted(out, key=lambda c: c.get("updated") or 0, reverse=True)

    def _prune(self) -> None:
        files = sorted(self.root.glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)
        for f in files[MAX_CHATS:]:
            f.unlink(missing_ok=True)


# ---- the PDF's text ----------------------------------------------------------------------

class DocText:
    """Page text and passage embeddings per PDF file version (cached)."""

    def __init__(self, reader):
        self.reader = reader
        self.lock = threading.Lock()
        self.cache: dict[tuple, dict] = {}

    def get(self, path: Path) -> dict:
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
        with self.lock:
            if key in self.cache:
                return self.cache[key]
        pages = []
        for i, text in enumerate(self.reader.plain_text(os.fspath(path)), 1):
            text = re.sub(r"[ \t]+", " ", text).strip()
            if text:
                pages.append((i, text))
        chunks = []
        for pno, text in pages:
            for start in range(0, len(text), CHUNK_CHARS):
                chunks.append({"page": pno, "text": text[start:start + CHUNK_CHARS + 200]})
        entry = {"pages": pages, "chars": sum(len(t) for _, t in pages), "chunks": chunks, "vectors": None}
        with self.lock:
            if len(self.cache) > 8:
                self.cache.pop(next(iter(self.cache)))
            self.cache[key] = entry
        return entry

    def passages(self, path: Path, query: str) -> list[dict]:
        """[{page, text}] to answer `query` from: the whole text or the best chunks."""
        d = self.get(path)
        if not d["pages"]:
            return []
        if d["chars"] <= WHOLE_DOC_CHARS:
            return [{"page": p, "text": t} for p, t in d["pages"]]
        chunks = d["chunks"]
        order = None
        try:
            if d["vectors"] is None:
                vecs = []
                for i in range(0, len(chunks), 32):
                    vecs += ollama.embed([c["text"] for c in chunks[i:i + 32]], "document")
                d["vectors"] = [_unit(v) for v in vecs]
            q = _unit(ollama.embed([query], "query")[0])
            sims = [sum(a * b for a, b in zip(v, q)) for v in d["vectors"]]
            order = sorted(range(len(chunks)), key=lambda i: sims[i], reverse=True)
        except Exception:  # noqa: BLE001 - no embedding model yet: match words instead
            order = _keyword_order(chunks, query)
        best = sorted(order[:TOP_K], key=lambda i: (chunks[i]["page"], i))
        return [chunks[i] for i in best]


def _unit(v: list[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def _keyword_order(chunks: list[dict], query: str) -> list[int]:
    terms = [w.lower() for w in _WORD.findall(query)]
    n = len(chunks)
    df = Counter()
    toks = []
    for c in chunks:
        words = Counter(w.lower() for w in _WORD.findall(c["text"]))
        toks.append(words)
        df.update(words.keys())

    def score(i: int) -> float:
        return sum(toks[i][t] / (1 + toks[i][t]) * math.log(1 + n / (1 + df[t])) for t in terms)

    return sorted(range(n), key=score, reverse=True)


# ---- API -----------------------------------------------------------------------------------

class Answer(StreamingResponse):
    """Closes its generator when the page stops reading, so what was answered so far is saved right away."""

    def __init__(self, events, **kw):
        super().__init__(events, **kw)
        self.events = events

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.events.close()


class AskIn(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    chat_id: str | None = None
    doc_id: str | None = None


def register(app: FastAPI, ws, data_dir: Path) -> None:
    store = ChatStore(data_dir / "chats")
    texts = DocText(ws.reader)
    ollama.manager.log_dir = data_dir / "logs"

    @app.get("/api/assistant/status")
    def status():
        return ollama.status()

    @app.post("/api/assistant/start")
    def start(_: dict | None = None):
        """Opening the assistant (or its Retry button): find/start Ollama, pull the models."""
        return {"started": ollama.manager.ensure()}

    @app.post("/api/assistant/install-ollama")
    def install_ollama(_: dict | None = None):
        """The Install Ollama button: download, verify and install it, then start it."""
        return {"started": ollama.installer.start()}

    @app.get("/api/chats")
    def chats():
        return {"chats": store.list()}

    @app.get("/api/chats/{cid}")
    def chat(cid: str):
        return store.get(cid)

    @app.post("/api/chats/{cid}/delete")
    def delete(cid: str, _: dict | None = None):
        store.delete(cid)
        return {"ok": True}

    @app.post("/api/assistant/ask")
    async def ask(body: AskIn):
        if body.chat_id:
            c = store.get(body.chat_id)
        else:
            c = {"id": secrets.token_hex(6), "title": _title(body.question), "created": time.time(),
                 "doc_id": body.doc_id, "doc_name": None, "doc_path": None, "messages": []}
        path = None
        if body.doc_id:
            doc = ws.get(body.doc_id)
            if not _same_doc(c, doc):
                raise ApiError(409, "That chat is about another document. Start a new chat for this one.", "other_doc")
            path = doc.current_file
            c["doc_id"], c["doc_name"], c["doc_path"] = doc.id, doc.name, doc.path
        passages = await run_in_threadpool(texts.passages, path, body.question) if path else []
        if path and not passages:
            raise ApiError(400, "This PDF has no text to read (it may be a scan). Run Convert ▸ OCR first.",
                           "no_text")
        history = [{"role": m["role"], "content": m["content"]} for m in c["messages"][-HISTORY_TURNS:]]
        messages = [{"role": "system", "content": SYSTEM_DOC if path else SYSTEM_FREE}] + history
        if path:
            context = "\n\n".join(f"[{i}] (page {p['page']})\n{p['text']}" for i, p in enumerate(passages, 1))
            messages.append({"role": "user", "content": f"Passages from “{c['doc_name']}”:\n{context}\n\n"
                                                        f"Question: {body.question}"})
        else:
            messages.append({"role": "user", "content": body.question})
        sources = [{"n": i, "page": p["page"], "snippet": p["text"][:240]} for i, p in enumerate(passages, 1)]

        def events():
            yield json.dumps({"type": "chat", "id": c["id"], "title": c["title"]}) + "\n"
            yield json.dumps({"type": "sources", "sources": sources}) + "\n"
            answer, error = [], None
            try:
                for piece in ollama.chat_stream(messages):
                    answer.append(piece)
                    yield json.dumps({"type": "token", "text": piece}) + "\n"
            except Exception as e:  # noqa: BLE001
                error = _friendly(e)
                yield json.dumps({"type": "error", "error": error}) + "\n"
            finally:
                # Saved even if the page stops reading half-way (Stop button).
                if answer or not error:
                    now = time.time()
                    c["messages"] += [{"role": "user", "content": body.question, "at": now},
                                      {"role": "assistant", "content": "".join(answer), "sources": sources,
                                       "at": now}]
                    c["updated"] = now
                    store.put(c)
            yield json.dumps({"type": "done"}) + "\n"

        return Answer(events(), media_type="application/x-ndjson")


def _same_doc(chat: dict, doc) -> bool:
    """Document ids change when a PDF is closed and opened again; its path doesn't."""
    if chat.get("doc_id") == doc.id:
        return True
    return bool(chat.get("doc_path") and doc.path) and same_file_key(chat["doc_path"]) == same_file_key(doc.path)


def _title(question: str) -> str:
    q = " ".join(question.split())
    return q if len(q) <= 60 else q[:57].rstrip() + "…"


def _friendly(e: Exception) -> str:
    text = str(e)
    if "Connection refused" in text or "urlopen error" in text:
        return "Can't reach Ollama. Open the assistant again to start it, or install it from ollama.com."
    if "not found" in text and "model" in text:
        return f"The model {ollama.CHAT_MODEL} isn't downloaded yet. Wait for the download, then try again."
    return text
