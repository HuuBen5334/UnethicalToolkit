"""yt-dlp / ffmpeg logic of Media Extractor's Download tab.

Framework-free: used by the API (URL validation, quality lookup) and by the download
workers. yt-dlp runs in-process; ffmpeg comes from server.ffbin and deno (yt-dlp's
JavaScript runtime) from the `deno` PyPI package. No shell is ever invoked.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from yt_dlp import YoutubeDL

from . import ffbin, osutil


class _Settings:
    allowed_source_domains: list[str] = []
    socket_timeout_seconds = 30
    max_filesize_mb = 102400


def get_settings() -> _Settings:
    return _Settings()

log = logging.getLogger(__name__)

MAX_URL_LENGTH = 2048
MIN_HEIGHT, MAX_HEIGHT = 144, 4320
H264_CODECS = frozenset({"avc1", "avc3", "h264"})
CODEC_NAMES = {
    "avc1": "H.264", "avc3": "H.264", "h264": "H.264",
    "vp9": "VP9", "vp09": "VP9", "av01": "AV1",
    "hev1": "HEVC", "hvc1": "HEVC", "h265": "HEVC",
}

ProgressFn = Callable[[float, str], None]


class UserFacingError(Exception):
    """An error whose message is safe and useful to show to the user."""


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
def validate_url(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise UserFacingError("Please provide a URL.")
    url = raw.strip()
    if len(url) > MAX_URL_LENGTH:
        raise UserFacingError("That URL is too long.")
    if any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in url):
        raise UserFacingError("The URL contains invalid characters.")
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise UserFacingError("Only http:// and https:// links are supported.")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or "." not in host:
        raise UserFacingError("That doesn't look like a valid web address.")
    allowed = [d.lower().lstrip(".") for d in get_settings().allowed_source_domains]
    if allowed and not any(host == d or host.endswith("." + d) for d in allowed):
        raise UserFacingError("Links from this site aren't supported.")
    return url


def _base_opts() -> dict[str, Any]:
    s = get_settings()
    opts: dict[str, Any] = {
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "socket_timeout": s.socket_timeout_seconds,
        "retries": 3,
        "fragment_retries": 3,
        # The generic extractor (direct media links, embedded players) is on: this
        # runs only for the computer's own user, on 127.0.0.1.
    }
    deno = ffbin.deno_path()
    if deno:
        opts["js_runtimes"] = {"deno": {"path": deno}}
    return opts


# ---------------------------------------------------------------------------
# Quality lookup
# ---------------------------------------------------------------------------
def _size(fmt: dict[str, Any]) -> int:
    return int(fmt.get("filesize") or fmt.get("filesize_approx") or 0)


def summarize_formats(info: dict[str, Any]) -> list[dict[str, Any]]:
    formats: list[dict[str, Any]] = info.get("formats") or []
    audio_size = max(
        (_size(f) for f in formats
         if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none")),
        default=0,
    )
    groups: dict[int, dict[str, Any]] = {}
    for fmt in formats:
        height = fmt.get("height")
        if not isinstance(height, int) or fmt.get("vcodec") == "none":
            continue
        if not MIN_HEIGHT <= height <= MAX_HEIGHT:
            continue
        family = (fmt.get("vcodec") or "").split(".")[0].lower()
        size = _size(fmt)
        if size and fmt.get("acodec") == "none":
            size += audio_size
        g = groups.setdefault(height, {"fps": 0, "h264": 0, "other": 0, "codecs": set()})
        g["fps"] = max(g["fps"], int(fmt.get("fps") or 0))
        if family:
            g["codecs"].add(family)
        key = "h264" if family in H264_CODECS else "other"
        g[key] = max(g[key], size or 1)  # 1 = "exists, size unknown"

    result = []
    for height in sorted(groups, reverse=True):
        g = groups[height]
        if g["h264"]:
            codec, size = "H.264", g["h264"]
        else:
            others = [c for c in ("av01", "vp09", "vp9", "hev1", "hvc1") if c in g["codecs"]]
            codec = CODEC_NAMES.get(others[0], others[0].upper()) if others else ""
            size = g["other"]
        result.append({
            "height": height,
            "fps": g["fps"],
            "codec": codec,
            "h264": bool(g["h264"]),
            "size": size if size > 1 else None,
        })
    return result


# ---------------------------------------------------------------------------
# Info cache: the quality lookup (/api/formats) and the download job both
# need the same yt-dlp info (~2 s per lookup). The API stores it in Redis and
# the worker reuses it, so an MP4 job skips a second lookup. Best-effort: any
# cache problem just means a fresh lookup.
# ---------------------------------------------------------------------------
INFO_CACHE_TTL = 15 * 60  # well inside the lifetime of the media URLs in it
_info_cache: dict[str, tuple[float, bytes]] = {}
_cache_lock = threading.Lock()


def cache_info(url: str, info: dict[str, Any]) -> None:
    try:
        blob = zlib.compress(json.dumps(YoutubeDL.sanitize_info(info)).encode(), 3)
    except Exception as exc:  # cache is an optimization only
        log.warning("info cache write failed: %s", exc)
        return
    now = time.monotonic()
    with _cache_lock:
        for k in [k for k, (t, _) in _info_cache.items() if now - t > INFO_CACHE_TTL]:
            del _info_cache[k]
        _info_cache[url] = (now, blob)


def cached_info(url: str) -> dict[str, Any] | None:
    with _cache_lock:
        hit = _info_cache.get(url)
    if not hit or time.monotonic() - hit[0] > INFO_CACHE_TTL:
        return None
    try:
        return json.loads(zlib.decompress(hit[1]))
    except Exception:
        return None


def fetch_info(url: str) -> dict[str, Any]:
    with YoutubeDL({**_base_opts(), "skip_download": True}) as ydl:
        info = ydl.extract_info(url, download=False)
    if info is not None and info.get("_type") != "playlist":
        cache_info(url, info)
    if info is None:
        raise UserFacingError("No media could be found at this link.")
    if info.get("_type") == "playlist":
        raise UserFacingError("Playlists aren't supported; use a single video link.")
    return {
        "title": str(info.get("title") or ""),
        "duration": info.get("duration"),
        "thumbnail": info.get("thumbnail"),
        "qualities": summarize_formats(info),
    }


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------
def video_format_selector(height: int | None, cap: int) -> str:
    """yt-dlp format string. Both arguments are validated ints.

    `height<=?N` also accepts formats whose height is unknown, so sites that
    don't report it still work; nothing above the plan cap is ever chosen.
    """
    cap = int(cap)
    if height is None:
        return (
            f"bv*[height<=?{cap}][vcodec^=avc1]+ba[acodec^=mp4a]/"
            f"bv*[height<=?{cap}]+ba/"
            f"b[height<=?{cap}]"
        )
    h = min(int(height), cap)
    return (
        f"bv*[height={h}][vcodec^=avc1]+ba[acodec^=mp4a]/"
        f"bv*[height={h}]+ba/"
        f"b[height={h}]/"
        f"bv*[height<=?{h}]+ba/"
        f"b[height<=?{h}]"
    )


def safe_filename(title: str, ext: str) -> str:
    """A download's file name, valid on every OS (no reserved names or characters)."""
    stem = osutil.safe_stem((title or "")[:120], "download")
    return f"{stem}.{ext}"


def download(
    url: str,
    mode: str,
    height: int | None,
    cap: int,
    out_dir: Path,
    on_progress: ProgressFn,
) -> tuple[Path, str]:
    """Download and convert one URL. Returns (file path, user-facing filename)."""
    try:
        ffmpeg = ffbin.ffmpeg()
    except ffbin.NotReady as e:
        raise UserFacingError(str(e))

    def progress_hook(d: dict[str, Any]) -> None:
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                on_progress(min((d.get("downloaded_bytes") or 0) / total * 90.0, 90.0),
                            "Downloading")
        elif d.get("status") == "finished":
            on_progress(90.0, "Converting")

    opts: dict[str, Any] = {
        **_base_opts(),
        "outtmpl": str(out_dir / "%(id)s.%(ext)s"),
        "restrictfilenames": True,
        "windowsfilenames": True,
        "max_filesize": get_settings().max_filesize_mb * 1024 * 1024,
        "progress_hooks": [progress_hook],
        "ffmpeg_location": os.path.dirname(ffmpeg),
    }
    if mode == "audio":
        ext = "mp3"
        opts.update(
            format="bestaudio/best",
            postprocessors=[{"key": "FFmpegExtractAudio",
                             "preferredcodec": "mp3", "preferredquality": "192"}],
        )
    else:
        ext = "mp4"
        opts.update(
            format=video_format_selector(height, cap),
            merge_output_format="mp4",
            postprocessors=[{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}],
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    info = None
    cached = cached_info(url)
    if cached is not None:
        # Same as yt-dlp's --load-info-json: format selection runs again with
        # this job's settings, so the result is identical to a fresh lookup.
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.process_ie_result(cached, download=True)
        except Exception as exc:  # e.g. expired media URL: look it up again
            log.info("cached info failed (%s); fetching fresh", exc)
            info = None
    if info is None:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=True)
    if info is None or info.get("_type") == "playlist":
        raise UserFacingError("No single video could be extracted from this link.")

    produced = sorted(out_dir.glob(f"*.{ext}"), key=lambda p: p.stat().st_size)
    if not produced:
        raise UserFacingError(
            "No file was produced (no format matched the chosen quality)."
        )
    title = str(info.get("title") or "download")
    if mode == "video" and isinstance(info.get("height"), int):
        title = f"{title} ({info['height']}p)"
    return produced[-1], safe_filename(title, ext)


def friendly_error(exc: Exception) -> str:
    msg = str(exc)
    lower = msg.lower()
    checks = [
        (("unsupported url", "no suitable extractor"), "This site or link isn't supported."),
        (("timed out", "timeout"), "The network request timed out. Please try again."),
        (("private video", "sign in", "login"), "This video is private or requires signing in."),
        (("unavailable", "removed", "404"), "The video is unavailable (removed, region-locked or not found)."),
        (("is live", "live event"), "Live streams can't be downloaded while they're live."),
        (("requested format is not available",), "No format is available at the chosen quality."),
        (("ffmpeg", "ffprobe"), "Converting the file failed."),
    ]
    for needles, message in checks:
        if any(n in lower for n in needles):
            return message
    return "Processing failed. Please try again or try another link."
