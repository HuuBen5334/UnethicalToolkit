"""PDF Editor backend: a local FastAPI server for viewing and editing PDFs.

Run: python -m app.server   (PORT from the environment, default 47653)
The contract with the front end and Workbench is API.md.
"""
from __future__ import annotations

import gc
import importlib.metadata
import importlib.util
import logging
import mimetypes
import os
import re
import secrets
import sys
import threading
from collections import OrderedDict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pikepdf
import pymupdf
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import assistant, convert, deps, ollama, pick
from .textlayer import MAX_MATCHES, compile_query
from .config import MAX_UPLOAD, STATIC_DIR, Settings
from .errors import ApiError
from .jobs import Jobs
from .pdfutil import check_file, compact_ranges, parse_pages, safe_name
from .workspace import Reader, Workspace

log = logging.getLogger("pdf-editor")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("text/plain", ".ftl")

NO_STORE = {"Cache-Control": "no-store"}
def _remove(path: Path) -> None:
    """Delete a temp file. On Windows a failed PyMuPDF open can hold the file until
    its objects are collected, so collect and retry once; never fail the request."""
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        gc.collect()
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


RAW_PATHS = re.compile(r"^/api/docs/(upload|[^/]+/commit)$")
PLACEHOLDER = """<!doctype html><meta charset="utf-8"><title>PDF Editor</title>
<body style="font:14px -apple-system,sans-serif;padding:2em">PDF Editor backend is running.
The front end (app/static/index.html) isn't installed yet.</body>"""


# ---- request bodies -------------------------------------------------------------------------

class OpenIn(BaseModel):
    path: str
    password: str | None = None


class OpIn(BaseModel):
    op: str
    args: dict[str, Any] = Field(default_factory=dict)


class SaveIn(BaseModel):
    path: str | None = None
    overwrite: bool = False


class ExtractIn(BaseModel):
    pages: list[int]


class SplitIn(BaseModel):
    mode: str
    value: Any = None
    out_dir: str


class ExportIn(BaseModel):
    format: str
    pages: list[int] | None = None
    dpi: float | None = 150
    quality: int | None = 90
    out_dir: str | None = None
    out_path: str | None = None


class MergeIn(BaseModel):
    items: list[dict[str, Any]] = Field(min_length=1, max_length=500)


class ImagesIn(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=2000)
    page_size: str = "fit"
    margin: float = 0


class PickIn(BaseModel):
    kind: str
    types: list[str] | None = None
    multiple: bool = False
    suggested_name: str | None = None
    prompt: str | None = None


# ---- helpers -----------------------------------------------------------------------------------

def _versions(ocr: dict) -> dict:
    return {"pymupdf": pymupdf.VersionBind, "pikepdf": pikepdf.__version__, "ocrmypdf": ocr["ocrmypdf"],
            "tesseract": ocr["tesseract"], "ghostscript": ocr["ghostscript"],
            "docx": importlib.util.find_spec("pdf2docx") is not None}


def _platform() -> dict:
    """What the page needs to adapt: shortcut labels, file-manager name, picker fallbacks."""
    home = Path.home()
    downloads = home / "Downloads"
    return {"os": "mac" if sys.platform == "darwin" else "windows" if sys.platform == "win32" else "linux",
            "native_picker": pick.AVAILABLE, "sep": os.sep,
            "downloads": os.fspath(downloads if downloads.is_dir() else home)}


async def _receive(request: Request, dest: Path) -> int:
    """Stream the request body to `dest` (max 1 GB)."""
    length = request.headers.get("content-length")
    if length and length.isdigit() and int(length) > MAX_UPLOAD:
        raise ApiError(413, "Files over 1 GB aren't supported.", "too_large")
    size = 0
    try:
        with open(dest, "wb") as f:
            async for chunk in request.stream():
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise ApiError(413, "Files over 1 GB aren't supported.", "too_large")
                f.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    if size == 0:
        dest.unlink(missing_ok=True)
        raise ApiError(400, "No data received.", "empty")
    return size


def _flag(v: str | None) -> bool:
    return (v or "").lower() in ("1", "true", "yes", "on")


# ---- the app ---------------------------------------------------------------------------------

def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    jobs = Jobs(settings.workers)
    reader = Reader()
    ws = Workspace(settings, jobs, reader)
    allowed_hosts = {f"127.0.0.1:{settings.port}", f"localhost:{settings.port}"}
    ocr_info = deps.Cached()
    platform = _platform()
    threading.Thread(target=ocr_info.get, daemon=True).start()      # warm (runs tesseract --version)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        threading.Thread(target=jobs.warm, daemon=True).start()
        yield
        await run_in_threadpool(ollama.manager.stop)     # only if the assistant started it
        await run_in_threadpool(jobs.shutdown)

    app = FastAPI(title="PDF Editor", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.ws = ws
    app.state.settings = settings

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Only this machine's pages: blocks DNS rebinding and cross-site posts.
        if request.headers.get("host") not in allowed_hosts:
            return JSONResponse({"detail": "Forbidden host.", "code": "forbidden_host"}, status_code=403)
        if request.method == "POST":
            if RAW_PATHS.match(request.url.path):
                # A custom header can't be sent cross-site without a CORS preflight, which is never approved.
                if request.headers.get("x-pdf-editor") != "1":
                    return JSONResponse({"detail": "Missing X-PDF-Editor header.", "code": "forbidden"}, status_code=403)
            else:
                ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
                if ctype != "application/json":
                    return JSONResponse({"detail": "JSON required.", "code": "json_required"}, status_code=415)
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            # Revalidate every time (a cheap 304 via ETag) so an updated front end is never stale.
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.exception_handler(ApiError)
    async def api_error(_: Request, e: ApiError):
        return JSONResponse(e.body(), status_code=e.status)

    @app.exception_handler(RequestValidationError)
    async def bad_request(_: Request, e: RequestValidationError):
        parts = []
        for err in e.errors()[:3]:
            loc = ".".join(str(x) for x in err.get("loc", ()) if x != "body")
            parts.append(f"{loc}: {err.get('msg')}" if loc else str(err.get("msg")))
        return JSONResponse({"detail": "Bad request: " + "; ".join(parts), "code": "bad_request"}, status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, e: StarletteHTTPException):
        return JSONResponse({"detail": str(e.detail)}, status_code=e.status_code)

    @app.exception_handler(Exception)
    async def crash(_: Request, e: Exception):
        log.exception("Unhandled error")
        return JSONResponse({"detail": f"Internal error: {type(e).__name__}: {e}", "code": "internal"}, status_code=500)

    # ---- static
    @app.get("/")
    def index():
        f = STATIC_DIR / "index.html"
        if f.is_file():
            return FileResponse(f, headers=NO_STORE)
        return HTMLResponse(PLACEHOLDER, headers=NO_STORE)

    app.mount("/static", StaticFiles(directory=STATIC_DIR, check_dir=False), name="static")

    # ---- general
    @app.get("/api/health")
    def health(fresh: str = "0"):
        ocr = ocr_info.refresh() if _flag(fresh) else ocr_info.get()   # fresh=1: re-check OCR programs now
        return {"ok": True, "versions": _versions(ocr), "platform": platform,
                "ocr": {k: ocr[k] for k in ("available", "missing", "install", "needs_ghostscript")}}

    @app.post("/api/shutdown")
    def shutdown(request: Request):
        """Graceful stop, for Workbench on Windows (where a GUI app can't send Ctrl+Break)."""
        server = getattr(request.app.state, "server", None)
        if server is None:
            raise ApiError(409, "Not started with `python -m app.server`.", "no_server")
        server.should_exit = True
        return {"ok": True}

    assistant.register(app, ws, settings.data_dir)

    @app.get("/api/recent")
    def recent():
        return {"files": ws.recent()}

    @app.post("/api/pick")
    def do_pick(body: PickIn):
        return {"paths": pick.pick(body.kind, body.types, body.multiple, body.suggested_name, body.prompt)}

    # ---- documents
    @app.post("/api/docs/open")
    def open_doc(body: OpenIn):
        return ws.open_path(body.path, body.password).to_json()

    @app.post("/api/docs/upload")
    async def upload(request: Request):
        raw = unquote(request.headers.get("x-filename") or "").replace("\\", "/")
        name = safe_name(raw.rsplit("/", 1)[-1] or "Untitled.pdf")
        password = unquote(request.headers.get("x-password") or "") or None
        tmp = settings.incoming_dir / f"{secrets.token_hex(8)}.pdf"
        await _receive(request, tmp)
        try:
            doc = await run_in_threadpool(ws.open_upload, tmp, name, password)
            return await run_in_threadpool(doc.to_json)
        finally:
            _remove(tmp)

    @app.get("/api/docs")
    def list_docs():
        return {"docs": ws.list()}

    @app.get("/api/docs/{doc_id}")
    def get_doc(doc_id: str):
        return ws.get(doc_id).to_json()

    @app.get("/api/docs/{doc_id}/file")
    def get_file(doc_id: str, v: int | None = None):
        doc = ws.get(doc_id)
        return FileResponse(doc.current_file, media_type="application/pdf", headers=NO_STORE,
                            filename=doc.name, content_disposition_type="inline")

    @app.get("/api/docs/{doc_id}/thumb/{page}")
    def thumb(doc_id: str, page: int, w: int = 180, v: int | None = None):
        doc = ws.get(doc_id)
        n = doc.cur
        if not 1 <= page <= doc.info()["page_count"]:
            raise ApiError(404, f"No page {page}.", "not_found")
        w = max(16, min(int(w), 600))
        cache = doc.dir / "thumbs" / f"{n}-{page}-{w}.png"
        try:
            png = cache.read_bytes()
        except FileNotFoundError:
            png = reader.thumb(os.fspath(doc.file(n)), page - 1, w)
            try:
                tmp = cache.with_suffix(f".{secrets.token_hex(3)}.part")
                tmp.write_bytes(png)
                os.replace(tmp, cache)
            except OSError:
                pass
        headers = {"Cache-Control": "private, max-age=31536000, immutable"} if v == n else NO_STORE
        return Response(png, media_type="image/png", headers=headers)

    @app.get("/api/docs/{doc_id}/text/{page}")
    def text(doc_id: str, page: int):
        doc = ws.get(doc_id)
        if not 1 <= page <= doc.info()["page_count"]:
            raise ApiError(404, f"No page {page}.", "not_found")
        return reader.text(os.fspath(doc.current_file), page - 1)

    search_cache: OrderedDict = OrderedDict()

    @app.get("/api/docs/{doc_id}/search")
    def search(doc_id: str, q: str = "", regex: str = "0", case: str = "0", whole: str = "0", wrap: str = "0"):
        doc = ws.get(doc_id)
        if not q:
            return {"count": 0, "matches": []}
        src = os.fspath(doc.current_file)
        key = (src, q, _flag(regex), _flag(case), _flag(whole), _flag(wrap))
        if key in search_cache:
            search_cache.move_to_end(key)
            return search_cache[key]
        compile_query(*key[1:5])                    # bad regex -> 400 before fanning out
        n = doc.info()["page_count"]
        step = max(25, -(-n // jobs.workers))
        parts = jobs.run_many(convert.search, [(*key, a, a + step) for a in range(0, n, step)])
        matches = [m for p in parts for m in p["matches"]][:MAX_MATCHES]
        out = {"count": len(matches), "matches": matches}
        search_cache[key] = out
        while len(search_cache) > 32:
            search_cache.popitem(last=False)
        return out

    @app.post("/api/docs/{doc_id}/commit")
    async def commit(doc_id: str, request: Request):
        doc = ws.get(doc_id)
        tmp = doc.dir / f"commit-{secrets.token_hex(4)}.part.pdf"
        await _receive(request, tmp)
        try:
            doc = await run_in_threadpool(ws.commit, doc_id, tmp)
            return await run_in_threadpool(doc.to_json)
        finally:
            _remove(tmp)

    @app.post("/api/docs/{doc_id}/op")
    def op(doc_id: str, body: OpIn):
        return ws.run_op(doc_id, body.op, body.args)

    @app.post("/api/docs/{doc_id}/undo")
    def undo(doc_id: str):
        return ws.undo(doc_id).to_json()

    @app.post("/api/docs/{doc_id}/redo")
    def redo(doc_id: str):
        return ws.redo(doc_id).to_json()

    @app.post("/api/docs/{doc_id}/save")
    def save(doc_id: str, body: SaveIn | None = None):
        body = body or SaveIn()
        return ws.save(doc_id, body.path, body.overwrite).to_json()

    @app.post("/api/docs/{doc_id}/close")
    def close(doc_id: str):
        ws.close(doc_id)
        return {"ok": True}

    def stem_of(doc) -> str:
        return Path(doc.name).stem if doc.name.lower().endswith(".pdf") else doc.name

    @app.post("/api/docs/{doc_id}/extract")
    def extract(doc_id: str, body: ExtractIn):
        doc = ws.get(doc_id)
        src = os.fspath(doc.current_file)
        sel = parse_pages(body.pages, doc.info()["page_count"], keep_order=True)
        label = compact_ranges(sel)
        name = f"{stem_of(doc)} ({'page' if len(sel) == 1 else 'pages'} {label}).pdf"
        return ws.create(name, convert.extract, src, [p + 1 for p in sel], op=f"Extracted pages {label}").to_json()

    @app.post("/api/docs/{doc_id}/split")
    def split(doc_id: str, body: SplitIn):
        doc = ws.get(doc_id)
        return jobs.run(convert.split, os.fspath(doc.current_file), stem_of(doc), body.mode, body.value, body.out_dir)

    @app.post("/api/docs/{doc_id}/export")
    def export(doc_id: str, body: ExportIn):
        doc = ws.get(doc_id)
        fmt = body.format.lower()
        if fmt == "docx" and not importlib.util.find_spec("pdf2docx"):
            raise ApiError(501, "Word export isn't installed (pdf2docx).", "docx_unavailable")
        return jobs.run(convert.export, os.fspath(doc.current_file), stem_of(doc), fmt, body.pages,
                        body.dpi, body.quality, body.out_dir, body.out_path)

    @app.post("/api/merge")
    def merge(body: MergeIn):
        items = []
        for it in body.items:
            if it.get("doc_id"):
                d = ws.get(str(it["doc_id"]))
                items.append({"path": os.fspath(d.current_file), "pages": it.get("pages"), "name": d.name})
            else:
                p = check_file(it.get("path"), "PDF")
                items.append({"path": os.fspath(p), "pages": it.get("pages"), "password": it.get("password"),
                              "name": p.name})
        return ws.create("Merged.pdf", convert.merge, items, op=f"Merged {len(items)} files").to_json()

    @app.post("/api/convert/images")
    def images(body: ImagesIn):
        paths = [os.fspath(check_file(p, "Image")) for p in body.paths]
        return ws.create("Images.pdf", convert.images_to_pdf, paths, body.page_size, body.margin,
                         op=f"Made from {len(paths)} image{'s' if len(paths) != 1 else ''}").to_json()

    return app


app = create_app()
