"""Doc Chat: ask questions about your documents (folders and single files),
answered by a model running in Ollama on this computer.

Run: python -m app.server   (PORT from the environment, default 47651)
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import subprocess
from collections.abc import Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import unquote

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import ollama, sysutil
from .chats import ChatStore, NoSuchChat, new_chat
from .extract import MAX_FILE_MB, SUPPORTED
from .index import Index

log = logging.getLogger("doc-chat")
PORT = int(os.environ.get("PORT") or 47651)
DATA_DIR = sysutil.data_dir()
UPLOADS = DATA_DIR / "attachments"   # copies of files dropped onto the window
STATIC = Path(__file__).parent / "static"
WHOLE_FILE_CHARS = 24_000            # attached files this small are read in full
NATIVE_PICKER = sysutil.IS_MAC       # osascript pickers; elsewhere the page uses Workbench or the browser
UNSUPPORTED = "Unsupported type. Use PDF, Word (.docx), Markdown or text."

STOPPED = "Stopped before it finished."

index = Index(DATA_DIR / "index.db")
chats = ChatStore(DATA_DIR / "chats")
ollama.manager.log_dir = DATA_DIR / "logs"


def _models_ready() -> None:
    if index.sources:
        index.sync_in_background()  # pick up files changed since last run


@asynccontextmanager
async def lifespan(_: FastAPI):
    ollama.manager.on_models_ready = _models_ready
    if os.environ.get("DOC_CHAT_NO_OLLAMA") != "1":   # tests
        ollama.manager.ensure()  # find/start Ollama, pull missing models, then sync
    yield
    await run_in_threadpool(ollama.manager.stop)


app = FastAPI(title="Doc Chat", lifespan=lifespan, docs_url=None, redoc_url=None)

ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}"}


@app.middleware("http")
async def local_only(request: Request, call_next):
    # Blocks DNS-rebinding (another website reading your documents through
    # this server) and cross-site posts: only this page can use the API.
    if request.headers.get("host") not in ALLOWED_HOSTS:
        return JSONResponse({"detail": "Forbidden host"}, status_code=403)
    if request.method == "POST":
        ctype = request.headers.get("content-type", "")
        if request.url.path == "/api/upload":
            # A custom header can't be sent cross-site without a CORS preflight,
            # which this server never approves.
            if request.headers.get("x-doc-chat") != "1":
                return JSONResponse({"detail": "Forbidden"}, status_code=403)
        elif not ctype.startswith("application/json"):
            return JSONResponse({"detail": "JSON required"}, status_code=415)
    return await call_next(request)


@app.get("/")
def home() -> FileResponse:
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/app.css")
def css() -> FileResponse:
    return FileResponse(STATIC / "app.css", media_type="text/css", headers={"Cache-Control": "no-store"})


@app.get("/app.js")
def js() -> FileResponse:
    return FileResponse(STATIC / "app.js", media_type="text/javascript", headers={"Cache-Control": "no-store"})


@app.get("/api/health")
def health() -> dict:
    return {"ok": True}


@app.post("/api/shutdown")
def shutdown(request: Request) -> dict:
    """Graceful stop, for Workbench on Windows (where a GUI app can't send Ctrl+Break)."""
    server = getattr(request.app.state, "server", None)
    if server is None:
        raise HTTPException(409, "Not started with `python -m app.server`.")
    server.should_exit = True
    return {"ok": True}


@app.get("/api/status")
def status() -> dict:
    progress = index.progress   # read first, so "idle" never comes with counts from before it
    return {
        "native_picker": NATIVE_PICKER,
        "ollama": ollama.status(),
        "sources": index.sources_summary(),
        "index": index.stats(),
        "progress": progress,
    }


# ---- adding and removing sources -------------------------------------------

def _pick(script: str) -> list[str] | None:
    """Show a native macOS picker; None if cancelled. Elsewhere the page passes paths
    (from Workbench's pickers) or uploads files (in a plain browser)."""
    if not NATIVE_PICKER:
        raise HTTPException(501, "No file picker here: drop files onto the window, or attach them in Workbench.")
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        return None
    return [line for line in r.stdout.splitlines() if line.strip()]


class PathsIn(BaseModel):
    paths: list[str] | None = Field(default=None, max_length=200)  # None = show the picker


@app.post("/api/sources/folder")
def add_folder(body: PathsIn) -> dict:
    paths = body.paths or _pick(
        'activate\nPOSIX path of (choose folder with prompt "Choose a folder of documents")'
    )
    if not paths:
        return {"cancelled": True}
    p = Path(paths[0]).expanduser().resolve()
    if not p.is_dir():
        raise HTTPException(400, f"Not a folder: {p}")
    index.add_source(str(p), "folder")
    index.sync_in_background()
    return {"added": str(p)}


def _add_files(paths: list[str]) -> list[dict]:
    added, folders = [], False
    for raw in paths:
        p = Path(raw).expanduser().resolve()
        if p.is_dir():  # a folder dropped onto the window: search it in every chat
            index.add_source(str(p), "folder")
            folders = True
            added.append({"path": str(p), "name": p.name, "error": None, "folder": True})
            continue
        if not p.is_file():
            added.append({"path": str(p), "name": p.name, "error": "File not found."})
            continue
        if p.suffix.lower() not in SUPPORTED:
            added.append({"path": str(p), "name": p.name, "error": UNSUPPORTED})
            continue
        index.add_source(str(p), "file")
        info = index.index_file(str(p))  # read now, so it can be asked about right away
        added.append({"path": str(p), "name": p.name, "error": info["error"] if info else None})
    if folders:
        index.sync_in_background()
    return added


@app.post("/api/sources/files")
def add_files(body: PathsIn) -> dict:
    paths = body.paths or _pick(
        'activate\n'
        'set fs to choose file with prompt "Choose documents to attach" with multiple selections allowed\n'
        'set out to ""\n'
        'repeat with f in fs\nset out to out & POSIX path of f & linefeed\nend repeat\n'
        'return out'
    )
    if not paths:
        return {"cancelled": True}
    return {"files": _add_files(paths)}


@app.post("/api/upload")
async def upload(request: Request) -> dict:
    """A file dropped onto the window: the page only gets its bytes, so keep a copy."""
    raw = unquote(request.headers.get("x-filename", "")).replace("\\", "/")
    name = sysutil.safe_filename(raw.rsplit("/", 1)[-1])
    if Path(name).suffix.lower() not in SUPPORTED:
        raise HTTPException(400, UNSUPPORTED)
    UPLOADS.mkdir(parents=True, exist_ok=True)
    dest, n = UPLOADS / name, 2
    while dest.exists():
        dest = UPLOADS / f"{Path(name).stem} {n}{Path(name).suffix}"
        n += 1
    size, limit = 0, MAX_FILE_MB * 1024 * 1024
    with open(dest, "wb") as f:
        async for chunk in request.stream():
            size += len(chunk)
            if size > limit:
                f.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(413, f"Files over {MAX_FILE_MB} MB aren't supported.")
            f.write(chunk)
    return {"files": await run_in_threadpool(_add_files, [str(dest)])}


class PathIn(BaseModel):
    path: str


@app.post("/api/sources/remove")
def remove_source(body: PathIn) -> dict:
    gone = index.remove_source(body.path)
    if not gone:
        raise HTTPException(404, "Not a source.")
    p = Path(body.path)
    if p.parent.resolve() == UPLOADS.resolve():  # our own copy of a dropped file
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass  # Windows: still open in another app; harmless leftover
    index.prune()
    return {"removed": body.path}


@app.post("/api/reindex")
def reindex(_: dict | None = None) -> dict:
    if not index.sources:
        raise HTTPException(400, "Add a folder or files first.")
    return {"started": index.sync_in_background()}


@app.post("/api/open")
def open_file(body: PathIn) -> dict:
    # Only files that are in the index, so this can't open arbitrary paths.
    if not index.has_file(body.path):
        raise HTTPException(404, "Not an indexed file.")
    try:
        sysutil.open_in_default_app(body.path)
    except OSError as e:
        raise HTTPException(500, f"Couldn't open the file: {e}") from None
    return {"ok": True}


@app.post("/api/ollama/retry")
def ollama_retry(_: dict | None = None) -> dict:
    """The page's Retry button: look for Ollama again (start it, pull models)."""
    return {"started": ollama.manager.ensure()}


@app.post("/api/ollama/install")
def ollama_install(_: dict | None = None) -> dict:
    """The page's Install Ollama button: download, verify and install it, then start it."""
    return {"started": ollama.installer.start()}


# ---- chat -----------------------------------------------------------------

HISTORY = 6                          # earlier messages the model sees


@app.get("/api/chats")
def list_chats() -> dict:
    return {"chats": chats.list()}


def _chat(cid: str) -> dict:
    try:
        return chats.get(cid)
    except NoSuchChat:
        raise HTTPException(404, "This chat was deleted.") from None
    except OSError as e:
        raise HTTPException(500, f"This chat can't be read: {e}.") from None


@app.get("/api/chats/{cid}")
def get_chat(cid: str) -> dict:
    c = _chat(cid)
    for f in c["files"]:
        f["error"] = None if index.has_file(f["path"]) else "No longer in your sources."
    return c


@app.post("/api/chats/{cid}/delete")
def delete_chat(cid: str, _: dict | None = None) -> dict:
    try:
        chats.delete(cid)
    except NoSuchChat:
        raise HTTPException(404, "No such chat.") from None
    except OSError as e:
        raise HTTPException(500, f"This chat couldn't be deleted: {e}") from None
    return {"deleted": cid}


class ChatIn(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    chat_id: str | None = None                                    # None = start a chat
    paths: list[str] | None = Field(default=None, max_length=50)  # attached files = scope


class Answer(StreamingResponse):
    """Closes its generator when the page stops reading, so what was answered so far is saved right away."""

    def __init__(self, events: Iterator[str], **kw) -> None:
        super().__init__(events, **kw)
        self.events = events

    async def __call__(self, scope, receive, send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.events.close()


SYSTEM = """You are a helpful assistant that answers questions about the user's own documents.
Use ONLY the numbered sources given with each question. Cite them inline like [1] or [2][3] right after the facts they support.
If the sources don't contain the answer, say clearly that you couldn't find it in the documents, and don't guess.
Answer in the user's language. Be concise; use short lists when they help."""


def _label(src: dict) -> str:
    name = Path(src["path"]).name
    return f"{name}, page {src['page']}" if src["page"] else name


@app.post("/api/chat")
def chat(body: ChatIn) -> StreamingResponse:
    c = _chat(body.chat_id) if body.chat_id else new_chat(body.question)
    if not index.sources:
        raise HTTPException(400, "Add a folder or attach files first.")
    scope = None
    if body.paths:
        scope = [p for p in body.paths if index.has_file(p)]
        if not scope:
            raise HTTPException(400, "The attached files aren't readable yet.")
    history = [{"role": m["role"], "content": m["content"]} for m in c["messages"][-HISTORY:]]
    # Follow-ups ("what about the second one?") search better with the previous question.
    prev = [m["content"] for m in history if m["role"] == "user"][-1:]
    query = " ".join(prev + [body.question])
    # Small attached files are read whole (best for "summarize this"); otherwise
    # the best passages, from the attached files only if there are any.
    found = (index.full_text(scope, WHOLE_FILE_CHARS) if scope else None) \
        or index.search(query, k=8 if scope else 6, paths=scope)

    context = "\n\n".join(
        f"[{i}] ({_label(s)})\n{s['text']}" for i, s in enumerate(found, 1)
    ) or "(no matching passages found)"
    messages = [{"role": "system", "content": SYSTEM}, *history,
                {"role": "user", "content": f"Sources:\n{context}\n\nQuestion: {body.question}"}]
    sources = [{"n": i, "path": s["path"], "name": Path(s["path"]).name, "page": s["page"],
                "snippet": s["text"][:300]} for i, s in enumerate(found, 1)]
    files = [{"path": p, "name": Path(p).name} for p in scope or []]
    asked = {"id": secrets.token_hex(4), "role": "user", "content": body.question,
             "files": [f["name"] for f in files]}
    reply = {"id": secrets.token_hex(4), "role": "assistant", "content": "", "sources": sources,
             "incomplete": STOPPED}

    def events() -> Iterator[str]:
        def event(kind: str, **data) -> str:
            return json.dumps({"type": kind, **data}) + "\n"

        answer: list[str] = []
        incomplete, saved, unsaved = STOPPED, False, None
        yield event("chat", id=c["id"], title=c["title"])
        yield event("sources", sources=sources)
        try:
            for piece in ollama.chat_stream(messages):
                answer.append(piece)
                yield event("token", text=piece)
                if len(answer) == 1:        # saved once the page has the first word; it may stop or close any time
                    try:
                        chats.add(c, files, [asked, {**reply, "content": piece}])
                        saved = True
                    except OSError as e:
                        unsaved = e
                    if saved:
                        yield event("saved")
            incomplete = None if answer else "The AI model gave no answer."
        except Exception as e:  # noqa: BLE001 - shown in the page
            incomplete = str(e) or type(e).__name__
        finally:
            if saved:
                try:
                    chats.finish(c["id"], reply["id"], "".join(answer), incomplete)
                except (OSError, NoSuchChat) as e:
                    unsaved = e
        if incomplete:
            yield event("error", error=incomplete)
        if unsaved:
            log.warning("couldn't save chat %s: %s", c["id"], unsaved)
            yield event("unsaved", error=f"This answer couldn't be saved: {unsaved}")
        yield event("done")

    return Answer(events(), media_type="application/x-ndjson")
