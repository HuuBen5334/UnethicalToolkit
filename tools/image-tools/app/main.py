"""Image Tools backend: a local FastAPI server on 127.0.0.1:$PORT (default 47654).

The page sends real file paths (from Workbench's pickers and drops) or, in a plain
browser, uploads. Only files the page added, and results this server wrote, can be
previewed or revealed: the server never serves an arbitrary path.

    GET  /api/health                       {"ok": true}
    GET  /api/info                         formats, HEIC/AVIF support, model status
    POST /api/files      {"paths": [...]}  add files (folders: the images inside)
    POST /api/upload     multipart, header X-Image-Tools: 1   (plain-browser fallback)
    GET  /api/thumb/{id}?size=N            preview of an added file or a result
    GET  /api/file/{id}                    a result itself (plain-browser "open")
    POST /api/jobs       {"ids": [...], "options": {...}}     → {"id": job}
    GET  /api/jobs/{job}                   progress and per-file results
    POST /api/jobs/{job}/cancel
    POST /api/model/download | /api/model/cancel | /api/model/delete
    POST /api/reveal     {"id": ...}       show a file in Finder/Explorer
    POST /api/shutdown                     graceful stop (Workbench on Windows)
"""
from __future__ import annotations

import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi import FastAPI, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import imaging
from .bgremove import Remover

log = logging.getLogger("image-tools")
STATIC_DIR = Path(__file__).parent / "static"
IS_MAC, IS_WIN = sys.platform == "darwin", sys.platform == "win32"
MAX_FILES = 5000
MAX_UPLOAD = 300 << 20
NO_STORE = {"Cache-Control": "no-store"}


def data_dir() -> Path:
    env = os.environ.get("WORKBENCH_DATA_DIR")
    if env:
        return Path(env).expanduser()
    if IS_MAC:
        base = Path.home() / "Library" / "Application Support" / "Workbench"
    elif IS_WIN:
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "Workbench"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "workbench"
    return base / "data" / "image-tools"


class ApiError(Exception):
    def __init__(self, status: int, detail: str, code: str = "error"):
        self.status, self.detail, self.code = status, detail, code


class FilesIn(BaseModel):
    paths: list[str] = Field(max_length=MAX_FILES)


class JobIn(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=MAX_FILES)
    options: dict


class IdIn(BaseModel):
    id: str


class Registry:
    """id → path for files the page added and results we wrote."""

    def __init__(self):
        self._by_id: dict[str, Path] = {}
        self._by_path: dict[str, str] = {}
        self._lock = threading.Lock()

    def add(self, p: Path) -> str:
        key = os.path.normcase(str(p))
        with self._lock:
            if key in self._by_path:
                return self._by_path[key]
            i = secrets.token_hex(6)
            self._by_id[i], self._by_path[key] = p, i
            return i

    def get(self, i: str) -> Path:
        p = self._by_id.get(i)
        if p is None:
            raise ApiError(404, "Unknown file.", "unknown_file")
        return p


class Job:
    def __init__(self, ids: list[str]):
        self.id = secrets.token_hex(6)
        self.items = [{"id": i, "status": "queued"} for i in ids]
        self.cancel = threading.Event()
        self.started = time.time()
        self.finished: float | None = None

    def view(self) -> dict:
        done = sum(1 for it in self.items if it["status"] in ("done", "error", "skipped"))
        return {"id": self.id, "done": done, "total": len(self.items),
                "state": "finished" if self.finished else ("cancelling" if self.cancel.is_set() else "running"),
                "items": self.items}


def _file_info(reg: Registry, p: Path) -> dict:
    info = {"id": reg.add(p), "path": str(p), "name": p.name}
    try:
        info["size"] = p.stat().st_size
        info.update(imaging.probe(p))
    except imaging.ImageError as e:
        info["error"] = str(e)
    except OSError as e:
        info["error"] = f"Can't read: {e.strerror or e}"
    return info


def _expand(paths: list[str]) -> tuple[list[Path], list[str]]:
    out, skipped = [], []
    for raw in paths:
        p = Path(raw).expanduser()
        if p.is_dir():
            found = sorted((f for f in p.rglob("*") if f.is_file() and imaging.is_image_path(f)
                            and not any(part.startswith(".") for part in f.relative_to(p).parts)),
                           key=lambda f: str(f).lower())
            out += found
        elif p.is_file():
            if imaging.is_image_path(p):
                out.append(p)
            else:
                skipped.append(p.name)
        else:
            skipped.append(p.name or raw)
        if len(out) > MAX_FILES:
            raise ApiError(400, f"That's more than {MAX_FILES} images: add fewer at a time.", "too_many")
    return out, skipped


def create_app(port: int | None = None, data: Path | None = None, model_url: str | None = None) -> FastAPI:
    port = port or int(os.environ.get("PORT") or 47654)
    data = data or data_dir()
    incoming = data / "incoming"
    shutil.rmtree(incoming, ignore_errors=True)            # uploads from a previous run
    reg = Registry()
    remover = Remover(data / "models", **({"url": model_url} if model_url else {}))
    pool = ThreadPoolExecutor(max_workers=max(2, min(6, (os.cpu_count() or 4) // 2)), thread_name_prefix="img")
    jobs: OrderedDict[str, Job] = OrderedDict()
    thumbs: OrderedDict[tuple, bytes] = OrderedDict()
    thumbs_lock = threading.Lock()
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    app = FastAPI(title="Image Tools", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.remover, app.state.registry, app.state.server = remover, reg, None

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Only this machine's pages: blocks DNS rebinding and cross-site posts.
        if request.headers.get("host") not in allowed_hosts:
            return JSONResponse({"detail": "Forbidden host.", "code": "forbidden_host"}, status_code=403)
        if request.method == "POST":
            if request.url.path == "/api/upload":
                # A custom header can't be sent cross-site without a CORS preflight, which is never approved.
                if request.headers.get("x-image-tools") != "1":
                    return JSONResponse({"detail": "Missing X-Image-Tools header.", "code": "forbidden"}, status_code=403)
            else:
                ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
                if ctype != "application/json":
                    return JSONResponse({"detail": "JSON required.", "code": "json_required"}, status_code=415)
        response = await call_next(request)
        if request.url.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-cache"
        return response

    @app.exception_handler(ApiError)
    async def api_error(_: Request, e: ApiError):
        return JSONResponse({"detail": e.detail, "code": e.code}, status_code=e.status)

    @app.exception_handler(RequestValidationError)
    async def bad_request(_: Request, e: RequestValidationError):
        err = e.errors()[0] if e.errors() else {}
        return JSONResponse({"detail": f"Bad request: {err.get('msg', '')}", "code": "bad_request"}, status_code=400)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_: Request, e: StarletteHTTPException):
        return JSONResponse({"detail": str(e.detail)}, status_code=e.status_code)

    # ---- page

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(STATIC_DIR / "index.html", headers=NO_STORE)

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    # ---- info

    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.get("/api/info")
    def info():
        return {"formats": [{"id": k, "ext": v[1], "lossy": v[2], "alpha": v[3]} for k, v in imaging.FORMATS.items()],
                "read": sorted(imaging.READ_EXT), "heic": imaging.HEIC, "avif": imaging.AVIF,
                "model": remover.status(), "platform": "mac" if IS_MAC else "windows" if IS_WIN else "other",
                "downloads": str(Path.home() / "Downloads")}

    # ---- files

    @app.post("/api/files")
    def add_files(body: FilesIn):
        paths, skipped = _expand(body.paths)
        return {"files": [_file_info(reg, p) for p in paths], "skipped": skipped}

    @app.post("/api/upload")
    async def upload(files: list[UploadFile]):
        out, skipped = [], []
        for uf in files[:MAX_FILES]:
            name = Path(uf.filename or "image").name
            if not imaging.is_image_path(Path(name)):
                skipped.append(name)
                continue
            folder = incoming / secrets.token_hex(4)
            folder.mkdir(parents=True, exist_ok=True)
            dest, size = folder / name, 0
            with open(dest, "wb") as f:
                while chunk := await uf.read(1 << 20):
                    size += len(chunk)
                    if size > MAX_UPLOAD:
                        raise ApiError(413, f"{name} is over {MAX_UPLOAD >> 20} MB.", "too_large")
                    f.write(chunk)
            out.append(dest)
        return {"files": [_file_info(reg, p) | {"uploaded": True} for p in out], "skipped": skipped}

    @app.get("/api/thumb/{fid}")
    def thumb(fid: str, size: int = 160):
        p = reg.get(fid)
        size = max(32, min(1024, size))
        try:
            st = p.stat()
        except OSError:
            raise ApiError(404, "The file is gone.", "gone")
        key = (str(p), st.st_mtime_ns, st.st_size, size)
        with thumbs_lock:
            data = thumbs.get(key)
            if data is not None:
                thumbs.move_to_end(key)
        if data is None:
            try:
                data = imaging.thumbnail(p, size)
            except Exception:
                raise ApiError(415, "No preview.", "no_preview")
            with thumbs_lock:
                thumbs[key] = data
                while len(thumbs) > 600:
                    thumbs.popitem(last=False)
        media = "image/png" if data[:4] == b"\x89PNG" else "image/jpeg"
        return Response(data, media_type=media, headers={"Cache-Control": "private, max-age=3600"})

    @app.get("/api/file/{fid}")
    def get_file(fid: str):
        p = reg.get(fid)
        if not p.is_file():
            raise ApiError(404, "The file is gone.", "gone")
        return FileResponse(p, filename=p.name)

    @app.post("/api/reveal")
    def reveal(body: IdIn):
        p = reg.get(body.id)
        if not p.exists():
            raise ApiError(404, "The file is gone.", "gone")
        if IS_MAC:
            subprocess.Popen(["/usr/bin/open", "-R", str(p)])
        elif IS_WIN:
            subprocess.Popen(["explorer", "/select,", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p.parent)])
        return {"ok": True}

    # ---- jobs

    def run_one(job: Job, idx: int, opts: imaging.Options) -> None:
        item = job.items[idx]
        if job.cancel.is_set():
            item["status"] = "skipped"
            return
        item["status"] = "working"
        src = reg.get(item["id"])
        o = opts
        if not o.out_dir and src.is_relative_to(incoming):
            # Uploaded in a plain browser: there's no "next to the original"; use Downloads.
            o = imaging.Options(**{**opts.__dict__, "out_dir": str(Path.home() / "Downloads")})
        try:
            r = imaging.process(src, o, remover if o.remove_bg else None)
            item.update(status="done", out={"id": reg.add(Path(r.path)), "path": r.path, "name": Path(r.path).name,
                                            "size": r.size, "width": r.width, "height": r.height,
                                            "format": r.format}, notes=r.notes)
        except imaging.ImageError as e:
            item.update(status="error", error=str(e))
        except RuntimeError as e:
            item.update(status="error", error=str(e))
        except Exception as e:
            log.exception("processing %s", src)
            item.update(status="error", error=f"Internal error: {type(e).__name__}: {e}")

    def run_job(job: Job, opts: imaging.Options) -> None:
        try:
            futures = [pool.submit(run_one, job, i, opts) for i in range(len(job.items))]
            for f in futures:
                f.result()
        finally:
            job.finished = time.time()

    @app.post("/api/jobs")
    def start_job(body: JobIn):
        try:
            opts = imaging.Options.from_dict(body.options)
        except (ValueError, TypeError) as e:
            raise ApiError(400, str(e), "bad_options")
        if opts.remove_bg and not remover.installed:
            raise ApiError(409, "Download the background-removal model first.", "model_missing")
        if opts.out_dir:
            d = Path(opts.out_dir).expanduser()
            if not d.is_dir():
                raise ApiError(400, "The output folder doesn't exist.", "bad_folder")
        for i in body.ids:
            reg.get(i)
        job = Job(body.ids)
        jobs[job.id] = job
        while len(jobs) > 20:
            jobs.popitem(last=False)
        threading.Thread(target=run_job, args=(job, opts), daemon=True, name=f"job-{job.id}").start()
        return {"id": job.id}

    def get_job(jid: str) -> Job:
        job = jobs.get(jid)
        if job is None:
            raise ApiError(404, "Unknown job.", "unknown_job")
        return job

    @app.get("/api/jobs/{jid}")
    def job_status(jid: str):
        return JSONResponse(get_job(jid).view(), headers=NO_STORE)

    @app.post("/api/jobs/{jid}/cancel")
    def job_cancel(jid: str):
        get_job(jid).cancel.set()
        return {"ok": True}

    # ---- model

    @app.post("/api/model/download")
    def model_download():
        if not remover.status()["available"]:
            raise ApiError(501, "Background removal isn't available on this computer.", "no_runtime")
        remover.start_download()
        return remover.status()

    @app.post("/api/model/cancel")
    def model_cancel():
        remover.cancel_download()
        return remover.status()

    @app.post("/api/model/delete")
    def model_delete():
        remover.delete()
        return remover.status()

    @app.post("/api/shutdown", include_in_schema=False)
    def shutdown():
        if app.state.server is not None:
            app.state.server.should_exit = True
        return {"ok": True}

    return app
