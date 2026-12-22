"""FastAPI app: security middleware + endpoints from API.md."""
from __future__ import annotations

import asyncio
import atexit
import email.message
import logging
import mimetypes
import os
import shutil
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import ffbin, osutil
from . import config
from .jobs import Job, Manager
from .media import (ApiError, commit_output, encoders, ffmpeg_version, hw_family, part_path,
                    path_for_token, probe, release_output, reserve_output, resolve_dir, resolve_input,
                    token_for, expand_folder)
from .plans import OPTION_MODELS, PLANNERS, JobSpec, presets, validation_message

log = logging.getLogger("mediaconv")

mimetypes.add_type("video/x-matroska", ".mkv")
mimetypes.add_type("audio/x-matroska", ".mka")
mimetypes.add_type("video/webm", ".webm")
mimetypes.add_type("audio/ogg", ".opus")
mimetypes.add_type("audio/flac", ".flac")
mimetypes.add_type("video/mp2t", ".ts")
mimetypes.add_type("image/webp", ".webp")

manager = Manager()
_imported: set[str] = set()


def _err(status: int, code: str, message: str, headers: dict | None = None) -> JSONResponse:
    return JSONResponse({"error": code, "message": message}, status_code=status, headers=headers)


def _warm() -> None:
    """Find ffmpeg (or start its download) and fill the capability caches."""
    ffbin.ensure_started()
    if ffbin.is_ready():
        encoders()
        hw_family()  # Windows: runs the tiny hardware test encodes once


@asynccontextmanager
async def lifespan(app: FastAPI):
    manager.startup()
    await asyncio.to_thread(_warm)
    yield
    await manager.shutdown()


atexit.register(manager.kill_all_sync)

app = FastAPI(title="Media Extractor", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


# ---------------------------------------------------------------- security

CORS_METHODS = "GET, POST, DELETE"
CORS_HEADERS = "Content-Type, X-Media-Converter"


@app.middleware("http")
async def security(request: Request, call_next):
    host = request.headers.get("host", "")
    if host not in config.allowed_hosts():
        return _err(403, "forbidden_host", "Requests must be addressed to localhost.")
    origin = request.headers.get("origin")
    if origin is not None and origin not in config.ALLOWED_ORIGINS:
        return _err(403, "forbidden_origin", "This origin isn't allowed.")
    cors = {}
    if origin:
        cors = {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}
    if request.method == "OPTIONS":
        h = dict(cors, **{"Access-Control-Allow-Methods": CORS_METHODS,
                          "Access-Control-Allow-Headers": CORS_HEADERS,
                          "Access-Control-Max-Age": "600"})
        if request.headers.get("access-control-request-private-network") == "true":
            h["Access-Control-Allow-Private-Network"] = "true"
        return Response(status_code=204, headers=h)
    if request.method not in ("GET", "HEAD"):
        if request.headers.get("x-media-converter") != "1":
            return _err(403, "missing_header", "Missing X-Media-Converter header.", cors)
        if request.url.path != "/api/upload":
            ctype = request.headers.get("content-type", "").split(";")[0].strip().lower()
            clen = request.headers.get("content-length")
            has_body = (clen not in (None, "0")) or request.headers.get("transfer-encoding")
            if has_body and ctype != "application/json":
                return _err(415, "unsupported_media_type", "Send JSON (Content-Type: application/json).", cors)
    response = await call_next(request)
    for k, v in cors.items():
        response.headers[k] = v
    return response


@app.exception_handler(ApiError)
async def _api_error(request: Request, e: ApiError):
    return _err(e.status, e.code, e.message)


@app.exception_handler(RequestValidationError)
async def _validation(request: Request, e: RequestValidationError):
    parts = []
    for err in e.errors()[:3]:
        loc = ".".join(str(x) for x in err.get("loc", ()) if x != "body")
        parts.append(f"{loc}: {err.get('msg')}" if loc else str(err.get("msg")))
    return _err(400, "bad_request", "; ".join(parts) or "Invalid request.")


@app.exception_handler(StarletteHTTPException)
async def _http(request: Request, e: StarletteHTTPException):
    code = {404: "not_found", 405: "method_not_allowed"}.get(e.status_code, "error")
    return _err(e.status_code, code, str(e.detail) if e.detail else code)


@app.exception_handler(Exception)
async def _unexpected(request: Request, e: Exception):  # pragma: no cover
    log.exception("unhandled")
    return _err(500, "internal", f"Internal error: {e}")


# ---------------------------------------------------------------- helpers

def _source(path: str) -> str:
    up = osutil.path_key(str(config.UPLOADS_DIR.resolve()) + os.sep)
    if osutil.path_key(path).startswith(up):
        return "upload"
    if osutil.path_key(path) in _imported:
        return "import"
    return "local"


def file_info(path: str) -> dict:
    info = {"path": path, "name": os.path.basename(path), "size": 0, "token": "", "source": "local",
            "kind": None, "duration": None, "format": "", "video": None, "audio": None, "error": None, "error_code": None}
    try:
        rp = resolve_input(path)
    except ApiError as e:
        info["error"], info["error_code"] = e.message, e.code
        return info
    info["path"] = rp
    info["name"] = os.path.basename(rp)
    info["source"] = _source(rp)
    try:
        info["size"] = os.path.getsize(rp)
        m = probe(rp)
    except ApiError as e:
        info["error"], info["error_code"] = e.message, e.code
        return info
    except OSError as e:
        info["error"] = f"Can't read the file ({e.strerror})."
        return info
    info.update(m.info())
    info["token"] = token_for(rp)
    return info


async def _infos(paths: list[str]) -> list[dict]:
    sem = asyncio.Semaphore(8)

    async def one(p: str) -> dict:
        async with sem:
            return await asyncio.to_thread(file_info, p)

    return list(await asyncio.gather(*(one(p) for p in paths)))


async def _json(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:
        raise ApiError(400, "bad_json", "Body must be JSON.")
    if not isinstance(body, dict):
        raise ApiError(400, "bad_json", "Body must be a JSON object.")
    return body


# ---------------------------------------------------------------- endpoints

def _health() -> dict:
    st = ffbin.status()
    ready = st["state"] == "ready"
    fam = hw_family() if ready else None
    return {"ok": True, "ffmpeg": ffmpeg_version() if ready else None,
            "ffmpeg_state": st["state"], "ffmpeg_progress": st["progress"],
            "ffmpeg_message": st["message"] or None, "ffmpeg_source": st["source"],
            "hardware": fam is not None, "encoder": fam,
            "downloads_dir": os.path.realpath(config.DOWNLOADS_DIR)}


@app.get("/api/health")
async def health():
    # ok = the server answers. ffmpeg_state: ready | downloading | error | missing.
    return await asyncio.to_thread(_health)


@app.post("/api/ffmpeg/retry")
async def ffmpeg_retry():
    """Look for ffmpeg again, or restart its download after an error."""
    st = ffbin.status()
    if st["state"] in ("error", "missing"):
        await asyncio.to_thread(ffbin.ensure_started)
        if ffbin.is_ready():
            await asyncio.to_thread(_warm)
    return await asyncio.to_thread(_health)


@app.get("/api/presets")
async def get_presets():
    return {"presets": presets()}


@app.post("/api/probe")
async def api_probe(request: Request):
    body = await _json(request)
    paths = body.get("paths")
    recursive = bool(body.get("recursive", False))
    extra = set(body) - {"paths", "recursive"}
    if extra:
        raise ApiError(400, "bad_request", f"Unknown field: {sorted(extra)[0]}")
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        raise ApiError(400, "bad_request", "paths must be a list of strings.")
    expanded: list[str] = []
    for p in paths:
        if len(expanded) >= config.MAX_FOLDER_FILES:
            break
        if isinstance(p, str) and osutil.is_abs(p) and "\x00" not in p and os.path.isdir(p):
            expanded += expand_folder(os.path.realpath(p), recursive, config.MAX_FOLDER_FILES - len(expanded))
        else:
            expanded.append(p)
    seen: set[str] = set()
    uniq = []
    for p in expanded[: config.MAX_FOLDER_FILES]:
        key = osutil.path_key(p)
        if key not in seen:
            seen.add(key)
            uniq.append(p)
    return {"files": await _infos(uniq)}


def _safe_name(name: str | None, fallback: str) -> str:
    return osutil.safe_name(name, fallback)


@app.post("/api/upload")
async def upload(files: list[UploadFile]):
    out = []
    for f in files:
        d = config.UPLOADS_DIR / uuid.uuid4().hex[:12]
        d.mkdir(parents=True, exist_ok=True)
        dest = d / _safe_name(f.filename, "upload")
        with open(dest, "xb") as fh:
            while chunk := await f.read(1 << 20):
                fh.write(chunk)
        out.append(str(dest.resolve()))
    return {"files": await _infos(out)}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _filename_from_cd(cd: str | None) -> str | None:
    if not cd:
        return None
    msg = email.message.Message()
    msg["content-disposition"] = cd
    return msg.get_filename()


def _fetch_import(url: str) -> str:
    parts = urllib.parse.urlsplit(url)
    if (parts.scheme or parts.netloc or not parts.path.startswith("/api/files/")
            or any(c in url for c in "\\\r\n\t ") or ".." in parts.path.split("/")
            or "//" in parts.path or "%2f" in parts.path.lower() or "%2e" in parts.path.lower()):
        raise ApiError(400, "bad_url", "Only Media Extractor download links (/api/files/…) can be imported.")
    full = config.IMPORT_BASE + url
    opener = urllib.request.build_opener(_NoRedirect)
    req = urllib.request.Request(full, headers={"User-Agent": "media-converter"})
    try:
        resp = opener.open(req, timeout=30)
    except urllib.error.HTTPError as e:
        raise ApiError(400 if e.code < 500 else 502, "import_failed",
                       f"Media Extractor refused the download (HTTP {e.code}); the link may have expired.")
    except (urllib.error.URLError, OSError):
        raise ApiError(502, "import_failed", f"Media Extractor isn't answering at {config.IMPORT_BASE}.")
    with resp:
        if resp.status != 200:
            raise ApiError(502, "import_failed", f"Unexpected response from Media Extractor (HTTP {resp.status}).")
        fallback = _safe_name(parts.path.rsplit("/", 1)[-1], "download")
        name = _safe_name(_filename_from_cd(resp.headers.get("Content-Disposition")), fallback)
        stem, ext = os.path.splitext(name)
        config.DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
        final = reserve_output(str(config.DOWNLOADS_DIR), stem, ext.lstrip(".") or "bin")
        temp = part_path(final)
        try:
            with open(temp, "xb") as fh:
                shutil.copyfileobj(resp, fh, 1 << 20)
            final = commit_output(temp, final)
        except BaseException:
            try:
                os.unlink(temp)
            except OSError:
                pass
            raise
        finally:
            release_output(final)
    return os.path.realpath(final)


@app.post("/api/import")
async def api_import(request: Request):
    body = await _json(request)
    url = body.get("url")
    if not isinstance(url, str) or set(body) - {"url"}:
        raise ApiError(400, "bad_request", "Send {\"url\": \"/api/files/…\"}.")
    path = await asyncio.to_thread(_fetch_import, url)
    _imported.add(osutil.path_key(path))
    return {"files": await _infos([path])}


@app.get("/api/preview")
async def preview(token: str = ""):
    path = path_for_token(token) if token else None
    if not path:
        raise ApiError(403, "bad_token", "Invalid or missing preview token.")
    if not os.path.isfile(path):
        raise ApiError(404, "not_found", "The file is gone.")
    mt = mimetypes.guess_type(path)[0] or "application/octet-stream"
    return FileResponse(path, media_type=mt, headers={"Cache-Control": "no-store"},
                        content_disposition_type="inline", filename=os.path.basename(path))


# ---- jobs

@app.post("/api/jobs", status_code=202)
async def create_jobs(request: Request):
    body = await _json(request)
    if set(body) - {"jobs"} or not isinstance(body.get("jobs"), list) or not body["jobs"]:
        raise ApiError(400, "bad_request", "Send {\"jobs\": [JobSpec, …]}.")
    if len(body["jobs"]) > config.MAX_FOLDER_FILES:
        raise ApiError(400, "bad_request", "Too many jobs at once.")
    specs = []
    for raw in body["jobs"]:
        name = os.path.basename(raw.get("input", "")) if isinstance(raw, dict) and isinstance(raw.get("input"), str) else "job"
        try:
            spec = JobSpec.model_validate(raw)
            opts = OPTION_MODELS[spec.op].model_validate(spec.options)
        except ValidationError as e:
            raise ApiError(400, "bad_request", f"{name}: {validation_message(e)}")
        try:
            inp = resolve_input(spec.input)
            if spec.output_dir is not None:
                out_dir = resolve_dir(spec.output_dir)
            elif _source(inp) == "upload":
                config.DOWNLOADS_DIR.mkdir(parents=True, exist_ok=True)
                out_dir = os.path.realpath(config.DOWNLOADS_DIR)
            else:
                out_dir = resolve_dir(os.path.dirname(inp))
        except ApiError as e:
            raise ApiError(e.status, e.code, e.message if name in e.message else f"{name}: {e.message}")
        if spec.op == "trim" and spec.start is None and spec.end is None:
            raise ApiError(400, "bad_request", f"{name}: set a start or end time to trim.")
        if spec.start is not None and spec.end is not None and spec.end <= spec.start:
            raise ApiError(400, "bad_request", f"{name}: the end must be after the start.")
        specs.append((spec, opts, inp, out_dir, name))

    async def probe_one(inp: str):
        try:
            return await asyncio.to_thread(probe, inp)
        except ApiError as e:
            return e

    sem = asyncio.Semaphore(8)

    async def guarded(inp: str):
        async with sem:
            return await probe_one(inp)

    probes = await asyncio.gather(*(guarded(s[2]) for s in specs))

    jobs: list[Job] = []
    for (spec, opts, inp, out_dir, name), m in zip(specs, probes):
        job = Job(inp, spec.op, os.path.getsize(inp))
        jobs.append(job)
        if isinstance(m, ApiError):
            if m.status >= 500:
                raise ApiError(m.status, m.code, f"{name}: {m.message}")
            job.status, job.error, job.finished_at = "error", m.message, job.created_at
            job.label = spec.op
            continue
        dur = m.duration
        start = spec.start or 0.0
        end = spec.end
        if dur and start >= dur:
            raise ApiError(400, "bad_request", f"{name}: the start is past the end of the file.")
        if end is not None and dur and end > dur:
            end = dur
        trimmed = end is not None and (dur is None or end < dur - 0.001)
        stop = end if end is not None else dur
        clip = (stop - start) if stop else None
        try:
            plan = PLANNERS[spec.op](opts, m, out_dir, start, clip, trimmed)
        except ApiError as e:
            if e.status == 422:
                job.status, job.error, job.finished_at = "error", e.message, job.created_at
                job.label = spec.op
                continue
            raise ApiError(e.status, e.code, f"{name}: {e.message}")
        job.plan = plan
        job.label = plan.label
    for job in jobs:
        manager.submit(job)
    return {"jobs": [j.public() for j in jobs]}


@app.get("/api/jobs")
async def list_jobs():
    return {"jobs": manager.list()}


@app.post("/api/jobs/clear")
async def clear_jobs():
    manager.clear()
    return {"jobs": manager.list()}


@app.get("/api/jobs/{job_id}")
async def get_job(job_id: str):
    return manager.get(job_id).public()


@app.delete("/api/jobs/{job_id}")
async def cancel_job(job_id: str):
    return (await manager.cancel(job_id)).public()
