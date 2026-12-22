"""Media Extractor: one process on 127.0.0.1:$PORT (default 47652) that serves the page
(web/dist), the download API (downloads.py) and the converter API (mediaconv).

    python -m server            # from the tool folder

Environment: PORT, WORKBENCH_DATA_DIR, WORKBENCH_BIN_DIR (set by the Workbench shell),
MEDIA_EXTRACTOR_DIST (built page), MEDIA_EXTRACTOR_DOWNLOADS_DIR, MEDIA_EXTRACTOR_FFMPEG +
MEDIA_EXTRACTOR_FFPROBE, MEDIA_EXTRACTOR_HW=off, MEDIA_EXTRACTOR_EXTRA_ORIGINS.
"""
from __future__ import annotations

import atexit
import logging
import os
import socket
import sys
from pathlib import Path

import uvicorn
from fastapi import HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from . import downloads, ffbin
from .mediaconv import config
from .mediaconv.app import app

TOOL_DIR = Path(__file__).resolve().parent.parent
DIST = Path(os.environ.get("MEDIA_EXTRACTOR_DIST") or TOOL_DIR / "web" / "dist").resolve()

NOT_BUILT = """<!doctype html><meta charset="utf-8"><title>Media Extractor</title>
<body style="font:15px system-ui;margin:3em;max-width:40em;color:#333">
<h1 style="font-size:1.3em">The page isn't built</h1>
<p>Media Extractor's server is running, but <code>web/dist</code> is missing.
Build it with Node.js:</p>
<pre style="background:#f4f4f5;padding:1em;border-radius:6px">cd tools/media-extractor/web
npm ci
npm run build</pre>
<p>Release builds of Workbench include the built page.</p></body>"""

app.include_router(downloads.router)
if (DIST / "assets").is_dir():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

_server: uvicorn.Server | None = None


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict:
    return {"ok": True}


@app.post("/api/shutdown", include_in_schema=False)
def shutdown_endpoint() -> dict:
    """Graceful stop for the Workbench shell (Windows has no SIGTERM)."""
    if _server is not None:
        _server.should_exit = True
    return {"ok": True}


def dist_file(path: str) -> Path | None:
    """The file in dist/ for a URL path. Checked as text first: on Windows, looking at
    a \\\\host\\share path already connects to that host."""
    parts = path.split("/")
    if any(p in ("", ".", "..") or "\\" in p or ":" in p for p in parts):
        return None
    file = DIST.joinpath(*parts)
    return file if file.is_file() and DIST in file.resolve().parents else None


@app.get("/{path:path}", include_in_schema=False)
def page(path: str):
    """The single-page app: real files from dist/, index.html for its routes."""
    if path.startswith("api/"):
        raise HTTPException(404, "Not found.")
    index = DIST / "index.html"
    if not index.is_file():
        return HTMLResponse(NOT_BUILT, status_code=503, headers={"Cache-Control": "no-cache"})
    if file := dist_file(path):
        return FileResponse(file)
    return FileResponse(index, headers={"Cache-Control": "no-cache"})


def main() -> None:
    global _server
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Bound before startup(), which resets data that a copy already running still uses.
    try:
        sock = socket.create_server((config.HOST, config.PORT))
    except OSError as e:
        sys.exit(f"Can't listen on {config.HOST}:{config.PORT} (already running?): {e}")
    logging.info("Media Extractor: http://%s:%s", config.HOST, config.PORT)
    ffbin.put_deno_on_path()
    downloads.startup()
    atexit.register(downloads.shutdown)
    # uvicorn handles SIGINT/SIGTERM, and on Windows CTRL_C/CTRL_BREAK (SIGBREAK): the app's
    # lifespan shutdown then kills running ffmpeg jobs. timeout_graceful_shutdown bounds it.
    cfg = uvicorn.Config(app, host=config.HOST, port=config.PORT, log_level="info",
                         access_log=False, timeout_graceful_shutdown=5)
    _server = uvicorn.Server(cfg)
    _server.run(sockets=[sock])
    downloads.shutdown()


if __name__ == "__main__":
    main()
