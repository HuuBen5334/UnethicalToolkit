"""Settings, read from the environment once at import time.

ffmpeg/ffprobe paths are not settings: they come from server.ffbin at run time
(system ffmpeg, or a build downloaded on first launch).
"""
from __future__ import annotations

import os

from .. import osutil

PORT = int(os.environ.get("PORT", "47652"))
HOST = "127.0.0.1"

DATA_DIR = osutil.data_dir() / "converter"
UPLOADS_DIR = DATA_DIR / "uploads"
TEMP_DIR = DATA_DIR / "tmp"
PARTIALS_FILE = DATA_DIR / "active-partials.json"
DOWNLOADS_DIR = osutil.downloads_dir()

# /api/import fetches only from here (+ a path that starts with /api/files/):
# the download API of this same server.
IMPORT_BASE = os.environ.get("MEDIA_EXTRACTOR_IMPORT_BASE", f"http://127.0.0.1:{PORT}").rstrip("/")

# The page is served by this server, so only its own origins. Extra origins (e.g. the
# Vite dev server, http://localhost:5173) can be added, comma-separated.
ALLOWED_ORIGINS = frozenset(
    {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}
    | {o.strip().rstrip("/") for o in os.environ.get("MEDIA_EXTRACTOR_EXTRA_ORIGINS", "").split(",") if o.strip()}
)


def allowed_hosts() -> frozenset[str]:
    return frozenset({f"127.0.0.1:{PORT}", f"localhost:{PORT}"})


# Concurrency per queue class.
QUEUE_LIMITS = {"hw": 2, "sw": 1, "light": 4}

MEDIA_EXTS = frozenset(
    "mp4 m4v mov mkv webm avi wmv flv mpg mpeg ts m2ts mts 3gp ogv gif "
    "mp3 m4a aac wav flac aif aiff ogg oga opus wma alac caf".split()
)
MAX_FOLDER_FILES = 5000
