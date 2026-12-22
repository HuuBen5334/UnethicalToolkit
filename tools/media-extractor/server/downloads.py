"""Download API of Media Extractor (/api/me, /api/formats, /api/downloads, /api/files),
backed by SQLite in the tool's data folder and a small thread pool.

Single user, no accounts, no limits. The converter's security middleware (Host
check, Origin allowlist, X-Media-Converter header on non-GET) covers these too.
"""
from __future__ import annotations

import logging
import shutil
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field
from yt_dlp.utils import DownloadError, ExtractorError

from . import ffbin, osutil
from . import ytmedia as media

log = logging.getLogger("downloads")

DATA_DIR = osutil.data_dir()
MEDIA_DIR = DATA_DIR / "media"
DB_PATH = DATA_DIR / "downloads.sqlite3"
FILE_TTL = 24 * 3600          # finished files are kept a day; Download saves a copy
HISTORY = 50                  # finished rows shown in the list
FINISHED = "status not in ('queued', 'processing')"
WORKERS = 3

router = APIRouter()
_pool = ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="download")
_db_lock = threading.Lock()
_db: sqlite3.Connection | None = None
_stopping = threading.Event()


# --------------------------------------------------------------------- storage
def _conn() -> sqlite3.Connection:
    global _db
    if _db is None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        _db = sqlite3.connect(DB_PATH, check_same_thread=False, isolation_level=None)
        _db.row_factory = sqlite3.Row
        _db.execute("pragma journal_mode=wal")
        _db.execute(
            "create table if not exists downloads ("
            " id text primary key, url text not null, mode text not null,"
            " height integer, status text not null default 'queued',"
            " progress real not null default 0, stage text, error text,"
            " filename text, file_path text, expires_at real, created_at real not null)"
        )
    return _db


def _exec(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    with _db_lock:
        return _conn().execute(sql, params).fetchall()


def _update(did: str, **fields: Any) -> None:
    cols = ", ".join(f"{k} = ?" for k in fields)  # keys are fixed literals in this file
    _exec(f"update downloads set {cols} where id = ?", (*fields.values(), did))


def _serialize(row: sqlite3.Row) -> dict[str, Any]:
    done = row["status"] == "done"
    exp = row["expires_at"]
    return {
        "id": row["id"], "url": row["url"], "mode": row["mode"], "status": row["status"],
        "progress": row["progress"], "stage": row["stage"], "error": row["error"],
        "filename": row["filename"],
        "download_url": f"/api/files/{row['id']}" if done else None,
        "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(exp)) if exp else None,
    }


def startup() -> None:
    # Jobs that were running when the app last closed can't resume.
    _exec("update downloads set status = 'error', stage = 'Failed', "
          "error = 'Interrupted when Media Extractor closed. Please try again.' "
          "where status in ('queued', 'processing')")
    cleanup()
    threading.Thread(target=_cleanup_loop, daemon=True, name="download-cleanup").start()


def cleanup() -> None:
    now = time.time()
    for row in _exec("select id from downloads where status = 'done' and expires_at < ?", (now,)):
        shutil.rmtree(MEDIA_DIR / row["id"], ignore_errors=True)
        _update(row["id"], status="expired", file_path=None)
    # Keep the history short; delete files of rows that fall off it.
    for row in _exec(f"select id from downloads where {FINISHED} order by created_at desc limit -1 offset {HISTORY}"):
        shutil.rmtree(MEDIA_DIR / row["id"], ignore_errors=True)
        _exec("delete from downloads where id = ?", (row["id"],))
    # Folders left without a row (e.g. a crash mid-download).
    if MEDIA_DIR.is_dir():
        dirs = list(MEDIA_DIR.iterdir())  # before the rows: a new job adds its row first
        known = {r["id"] for r in _exec("select id from downloads where status in ('done','queued','processing')")}
        for d in dirs:
            if d.name not in known:
                shutil.rmtree(d, ignore_errors=True)


def _cleanup_loop() -> None:
    while True:
        time.sleep(300)
        try:
            cleanup()
        except Exception:  # pragma: no cover
            log.exception("cleanup failed")


def shutdown() -> None:
    # Running downloads stop at their next progress update (yt-dlp aborts when a
    # progress hook raises), so the process can exit promptly.
    _stopping.set()
    _pool.shutdown(wait=False, cancel_futures=True)


# ------------------------------------------------------------------------ work
def _process(did: str) -> None:
    rows = _exec("select * from downloads where id = ?", (did,))
    if not rows:
        return
    job = rows[0]
    out_dir = MEDIA_DIR / did
    last = 0.0
    if not ffbin.is_ready():
        # First launch: ffmpeg may still be downloading in the background.
        def waiting(pct: float | None) -> None:
            _update(did, status="processing",
                    stage="Downloading ffmpeg" + (f" ({pct:.0f}%)" if pct is not None else ""))
        try:
            ffbin.wait_ready(timeout=30 * 60, on_wait=waiting)
        except ffbin.NotReady as exc:
            _update(did, status="error", stage="Failed", error=str(exc))
            return
    _update(did, status="processing", stage="Fetching info")

    def on_progress(pct: float, stage: str) -> None:
        nonlocal last
        if _stopping.is_set():
            raise media.UserFacingError("Interrupted when Media Extractor closed. Please try again.")
        now = time.monotonic()
        if now - last >= 0.5 or pct >= 90:
            last = now
            _update(did, progress=round(pct, 1), stage=stage)

    try:
        path, filename = media.download(job["url"], job["mode"], job["height"],
                                        media.MAX_HEIGHT, out_dir, on_progress)
        _update(did, status="done", progress=100, stage="Ready", file_path=str(path),
                filename=filename, expires_at=time.time() + FILE_TTL)
        return
    except media.UserFacingError as exc:
        message = str(exc)
    except (DownloadError, ExtractorError) as exc:
        message = media.friendly_error(exc)
    except Exception:
        log.exception("Download %s failed", did)
        message = "An unexpected error occurred while processing this link."
    shutil.rmtree(out_dir, ignore_errors=True)
    _update(did, status="error", stage="Failed", error=message)


# ---------------------------------------------------------------------- routes
class FormatsRequest(BaseModel):
    url: str = Field(max_length=media.MAX_URL_LENGTH)


class DownloadRequest(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=50)
    mode: Literal["audio", "video"] = "audio"
    quality: int | None = Field(default=None, ge=media.MIN_HEIGHT, le=media.MAX_HEIGHT)


def _user_error(exc: Exception, status: int = 400) -> JSONResponse:
    return JSONResponse({"error": "invalid_request", "message": str(exc)}, status_code=status)


@router.get("/api/me")
def me() -> dict[str, Any]:
    # Same shape as the hosted API; locally there are no accounts or limits.
    return {"signed_in": False, "email": None, "is_premium": False,
            "limits": {"max_height": media.MAX_HEIGHT, "batch_max": 50,
                       "daily_limit": None, "used_last_24h": 0}}


@router.post("/api/formats")
def formats(req: FormatsRequest):
    try:
        url = media.validate_url(req.url)
        info = media.fetch_info(url)
    except media.UserFacingError as exc:
        return _user_error(exc)
    except (DownloadError, ExtractorError) as exc:
        return _user_error(media.friendly_error(exc), 422)
    for q in info["qualities"]:
        q["locked"] = False
    return info


@router.post("/api/downloads", status_code=202)
def create_downloads(req: DownloadRequest):
    try:
        urls = list(dict.fromkeys(media.validate_url(u) for u in req.urls))
    except media.UserFacingError as exc:
        return _user_error(exc)
    height = req.quality if req.mode == "video" else None
    out = []
    for url in urls:
        did = str(uuid.uuid4())
        _exec("insert into downloads (id, url, mode, height, created_at) values (?, ?, ?, ?, ?)",
              (did, url, req.mode, height, time.time()))
        _pool.submit(_process, did)
        out.append(_serialize(_exec("select * from downloads where id = ?", (did,))[0]))
    return {"downloads": out}


@router.get("/api/downloads")
def list_downloads() -> dict[str, Any]:
    rows = _exec(f"select * from downloads where not ({FINISHED}) or id in (select id from downloads"
                 f" where {FINISHED} order by created_at desc limit {HISTORY}) order by created_at desc")
    return {"downloads": [_serialize(r) for r in rows]}


@router.get("/api/downloads/{download_id}")
def get_download(download_id: uuid.UUID) -> dict[str, Any]:
    rows = _exec("select * from downloads where id = ?", (str(download_id),))
    if not rows:
        raise HTTPException(404, "Not found.")
    return _serialize(rows[0])


@router.get("/api/files/{download_id}", include_in_schema=False)
def get_file(download_id: uuid.UUID) -> FileResponse:
    rows = _exec("select mode, file_path, filename from downloads where id = ? and status = 'done'",
                 (str(download_id),))
    if not rows or not rows[0]["file_path"]:
        raise HTTPException(410, "This file has expired.")
    path = Path(rows[0]["file_path"]).resolve()
    if MEDIA_DIR.resolve() not in path.parents or not path.is_file():
        raise HTTPException(410, "This file has expired.")
    return FileResponse(path, media_type="audio/mpeg" if rows[0]["mode"] == "audio" else "video/mp4",
                        filename=rows[0]["filename"])
