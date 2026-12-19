"""Where ffmpeg/ffprobe (and deno) come from.

Order: MEDIA_EXTRACTOR_FFMPEG + MEDIA_EXTRACTOR_FFPROBE → a system ffmpeg (on a Mac the
Homebrew one first: it has VideoToolbox) → PATH → a pinned static build that this module
downloads into WORKBENCH_BIN_DIR (in the background, with progress for the page).

The pinned builds (sha256 checked before anything is extracted):
- macOS arm64 / x86_64: Martin Riedl's static release builds (ffmpeg.martin-riedl.de),
  ffmpeg.zip + ffprobe.zip, sha256 from the site's .sha256 files.
- Windows x64 / arm64: FFmpeg-Builds (formerly BtbN/FFmpeg-Builds) win64-gpl / winarm64-gpl
  zips of the 9.1 release branch, from a month-end autobuild (those are kept),
  sha256 from the GitHub release asset digest. Windows x64 falls back to gyan.dev's
  9.1 full build (GitHub mirror GyanD/codexffmpeg).
Linux has no download: install ffmpeg with the package manager.
"""
from __future__ import annotations

import hashlib
import logging
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from . import osutil

log = logging.getLogger("ffbin")

FFMPEG_VERSION = "9.1"


@dataclass(frozen=True)
class Archive:
    url: str
    sha256: str
    size: int                      # bytes, for progress when there's no Content-Length
    members: tuple[str, ...]       # basenames to extract (found anywhere in the zip)


@dataclass(frozen=True)
class Build:
    id: str                        # folder name under WORKBENCH_BIN_DIR
    source: str                    # shown in the page / log
    archives: tuple[Archive, ...] = field(default_factory=tuple)


_MR = "https://ffmpeg.martin-riedl.de/download/macos"
_FB = "https://github.com/FFmpeg-Builds/FFmpeg-Builds/releases/download/autobuild-2026-11-30-12-45"

BUILDS: dict[tuple[str, str], list[Build]] = {
    ("darwin", "arm64"): [Build(
        "ffmpeg-9.1-mr-1795207104", "ffmpeg.martin-riedl.de (9.1, arm64)", (
            Archive(f"{_MR}/arm64/1795207104_9.1/ffmpeg.zip",
                    "1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1", 28623086, ("ffmpeg",)),
            Archive(f"{_MR}/arm64/1795207104_9.1/ffprobe.zip",
                    "6ef2df5f575042923a28537ab37adf936f28bf3e7b85de23a1447ed447ec1dbd", 28541295, ("ffprobe",)),
        ))],
    ("darwin", "x86_64"): [Build(
        "ffmpeg-9.1-mr-1795212433", "ffmpeg.martin-riedl.de (9.1, x86_64)", (
            Archive(f"{_MR}/amd64/1795212433_9.1/ffmpeg.zip",
                    "35b3d82cccc2c1d644d49d15f5e57eb913a08ef68f798042c90eecec62c51f1e", 34064287, ("ffmpeg",)),
            Archive(f"{_MR}/amd64/1795212433_9.1/ffprobe.zip",
                    "41ca7b7cba7992e33f1da3f1bf54db8ec103a4d387b1bfac3162062e8b1074ad", 33959464, ("ffprobe",)),
        ))],
    ("win32", "x86_64"): [
        Build("ffmpeg-9.1-7-win64-gpl", "FFmpeg-Builds (9.1, win64 gpl)", (
            Archive(f"{_FB}/ffmpeg-n9.1-7-gb19b76de55-win64-gpl-9.1.zip",
                    "9eed0a1d7afe36f2ecb44c03104a545c62ef87cc017f7d862ea18bffe0204a14", 204967991,
                    ("ffmpeg.exe", "ffprobe.exe")),
        )),
        Build("ffmpeg-9.1-gyan-full", "gyan.dev (9.1 full)", (
            Archive("https://github.com/GyanD/codexffmpeg/releases/download/9.1/ffmpeg-9.1-full_build.zip",
                    "f9a83be8f97b8989a223a15e4af234accd0842bacf7c126af5a3aae759785e48", 264268459,
                    ("ffmpeg.exe", "ffprobe.exe")),
        )),
    ],
    ("win32", "arm64"): [Build("ffmpeg-9.1-7-winarm64-gpl", "FFmpeg-Builds (9.1, winarm64 gpl)", (
        Archive(f"{_FB}/ffmpeg-n9.1-7-gb19b76de55-winarm64-gpl-9.1.zip",
                "aacf1a4bb73a3da118361d0a7e02dc9a3ebbd805b9218994b1a1cfad2579b73f", 145251611,
                ("ffmpeg.exe", "ffprobe.exe")),
    ))],
}


def machine(raw: str | None = None) -> str:
    m = (raw if raw is not None else platform.machine()).lower()
    if m in ("amd64", "x86_64", "x64", "i686-64"):
        return "x86_64"
    if m in ("arm64", "aarch64", "armv8", "arm64e"):
        return "arm64"
    return m


def builds_for(plat: str = sys.platform, arch: str | None = None) -> list[Build]:
    return BUILDS.get((plat, machine(arch)), [])


class NotReady(Exception):
    """ffmpeg isn't available (yet). The message is shown to the user."""


# ---------------------------------------------------------------- locating

def _works(ffmpeg: str) -> bool:
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", "-version"], capture_output=True,
                           timeout=20, **osutil.run_kwargs())
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _pair_in(d: str | Path) -> tuple[str, str] | None:
    f = os.path.join(d, osutil.exe("ffmpeg"))
    p = os.path.join(d, osutil.exe("ffprobe"))
    if os.path.isfile(f) and os.path.isfile(p) and os.access(f, os.X_OK) and os.access(p, os.X_OK):
        return f, p
    return None


def system_candidates() -> list[tuple[str, str, str]]:
    """(ffmpeg, ffprobe, source) in order of preference, without checking they run."""
    out: list[tuple[str, str, str]] = []
    env_f, env_p = os.environ.get("MEDIA_EXTRACTOR_FFMPEG"), os.environ.get("MEDIA_EXTRACTOR_FFPROBE")
    if env_f and env_p:
        out.append((env_f, env_p, "MEDIA_EXTRACTOR_FFMPEG"))
    if osutil.MAC:
        for d in ("/opt/homebrew/bin", "/usr/local/bin"):  # Homebrew: VideoToolbox, all codecs
            pair = _pair_in(d)
            if pair:
                out.append((*pair, f"Homebrew ({d})"))
    which_f = shutil.which("ffmpeg")
    if which_f:
        pair = _pair_in(os.path.dirname(which_f))
        which_p = shutil.which("ffprobe")
        if pair:
            out.append((*pair, "PATH"))
        elif which_p:
            out.append((which_f, which_p, "PATH"))
    return out


def downloaded_pair(bin_dir: Path | None = None) -> tuple[str, str, str] | None:
    bd = bin_dir or osutil.bin_dir()
    for b in builds_for():
        pair = _pair_in(bd / b.id)
        if pair:
            return (*pair, b.source)
    return None


def locate() -> tuple[str, str, str] | None:
    seen = set()
    cands = system_candidates()
    dl = downloaded_pair()
    if dl:
        cands.append(dl)
    for f, p, src in cands:
        if f in seen:
            continue
        seen.add(f)
        if _works(f):
            return f, p, src
    return None


# ---------------------------------------------------------------- download

def _fetch(url: str, dest: Path, sha256: str, expect_size: int, on_bytes) -> None:
    """Download url → dest, checking sha256. on_bytes(n) is called with each chunk's size."""
    req = urllib.request.Request(url, headers={"User-Agent": "Workbench-MediaExtractor"})
    h = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=60) as resp, open(dest, "wb") as fh:
        while True:
            chunk = resp.read(1 << 20)
            if not chunk:
                break
            fh.write(chunk)
            h.update(chunk)
            on_bytes(len(chunk))
    if h.hexdigest().lower() != sha256.lower():
        raise RuntimeError(f"Checksum mismatch for {url.rsplit('/', 1)[-1]}; the download was discarded.")


def _extract(zip_path: Path, members: tuple[str, ...], dest: Path) -> None:
    with zipfile.ZipFile(zip_path) as z:
        found: dict[str, zipfile.ZipInfo] = {}
        for info in z.infolist():
            base = info.filename.replace("\\", "/").rsplit("/", 1)[-1]
            if base in members and not info.is_dir() and base not in found:
                found[base] = info
        missing = [m for m in members if m not in found]
        if missing:
            raise RuntimeError(f"{', '.join(missing)} not found in {zip_path.name}.")
        for base, info in found.items():
            target = dest / base  # basename only: never a path from the archive
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
            if not osutil.WINDOWS:
                os.chmod(target, 0o755)


def install_build(build: Build, bin_dir: Path, on_progress=lambda done, total: None) -> Path:
    """Download, verify and unpack a build into bin_dir/<build.id>. Returns that folder."""
    final = bin_dir / build.id
    if _pair_in(final):
        return final
    bin_dir.mkdir(parents=True, exist_ok=True)
    total = sum(a.size for a in build.archives)
    done = 0

    def bump(n: int) -> None:
        nonlocal done
        done += n
        on_progress(done, max(total, done))

    staging = Path(tempfile.mkdtemp(prefix=f".{build.id}-", dir=bin_dir))
    try:
        for a in build.archives:
            zpath = staging / "download.zip"
            _fetch(a.url, zpath, a.sha256, a.size, bump)
            _extract(zpath, a.members, staging)
            zpath.unlink()
        if not _pair_in(staging):
            raise RuntimeError("The download didn't contain ffmpeg and ffprobe.")
        if not _works(str(staging / osutil.exe("ffmpeg"))):
            raise RuntimeError("The downloaded ffmpeg doesn't run on this computer.")
        try:
            os.replace(staging, final)
        except OSError:
            if not _pair_in(final):  # someone else finished first → keep theirs
                raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return final


# ---------------------------------------------------------------- state

class _State:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.ready = threading.Event()
        self.state = "unknown"      # unknown | ready | downloading | error | missing
        self.progress: float | None = None
        self.message = ""
        self.source = ""
        self.ffmpeg: str | None = None
        self.ffprobe: str | None = None
        self.thread: threading.Thread | None = None

    def set_ready(self, f: str, p: str, src: str) -> None:
        with self.lock:
            self.ffmpeg, self.ffprobe, self.source = f, p, src
            self.state, self.progress, self.message = "ready", None, ""
        self.ready.set()


_s = _State()


def _download_allowed() -> bool:
    return os.environ.get("MEDIA_EXTRACTOR_NO_FFMPEG_DOWNLOAD", "") not in ("1", "true", "yes")


def _download_thread(builds: list[Build]) -> None:
    errors = []
    for b in builds:
        with _s.lock:
            _s.message = f"Downloading ffmpeg from {b.source}…"
            _s.progress = 0.0

        def prog(done: int, total: int) -> None:
            _s.progress = round(100.0 * done / total, 1) if total else None

        try:
            log.info("downloading ffmpeg: %s", b.source)
            folder = install_build(b, osutil.bin_dir(), prog)
            f, p = _pair_in(folder)  # type: ignore[misc]
            _s.set_ready(f, p, b.source)
            log.info("ffmpeg ready: %s", f)
            return
        except Exception as e:  # network, checksum, disk
            log.warning("ffmpeg download from %s failed: %s", b.source, e)
            errors.append(str(e))
    with _s.lock:
        _s.state, _s.progress = "error", None
        last = errors[-1] if errors else "unknown error"
        _s.message = f"Couldn't download ffmpeg ({last}). Check the internet connection and retry."


def ensure_started() -> dict:
    """Find ffmpeg, or start downloading it in the background. Safe to call repeatedly."""
    with _s.lock:
        if _s.state in ("ready", "downloading"):
            return status()
    found = locate()
    if found:
        _s.set_ready(*found)
        return status()
    builds = builds_for()
    with _s.lock:
        if _s.state == "downloading":
            return status()
        if not builds or not _download_allowed():
            _s.state = "missing"
            if osutil.MAC:
                _s.message = "ffmpeg isn't installed. Install it with Homebrew: brew install ffmpeg"
            elif osutil.WINDOWS:
                _s.message = "ffmpeg isn't installed. Put ffmpeg.exe and ffprobe.exe on PATH."
            else:
                _s.message = "ffmpeg isn't installed. Install it with your package manager (e.g. apt install ffmpeg)."
            return status()
        _s.state, _s.progress, _s.message = "downloading", 0.0, "Downloading ffmpeg…"
        _s.thread = threading.Thread(target=_download_thread, args=(builds,), daemon=True, name="ffmpeg-download")
        _s.thread.start()
    return status()


def status() -> dict:
    return {"state": _s.state, "progress": _s.progress, "message": _s.message,
            "source": _s.source or None}


def is_ready() -> bool:
    return _s.state == "ready"


def not_ready_message() -> str:
    if _s.state == "downloading":
        pct = f" {_s.progress:.0f}%" if _s.progress is not None else ""
        return f"ffmpeg is still downloading ({pct.strip() or 'starting'}). Try again in a moment."
    return _s.message or "ffmpeg isn't available."


def ffmpeg() -> str:
    if _s.state == "unknown":
        ensure_started()
    if _s.state != "ready" or not _s.ffmpeg:
        raise NotReady(not_ready_message())
    return _s.ffmpeg


def ffprobe() -> str:
    ffmpeg()
    assert _s.ffprobe
    return _s.ffprobe


def wait_ready(timeout: float, on_wait=None) -> str:
    """Block (in a worker thread) until ffmpeg is ready; on_wait(progress|None) while waiting."""
    if _s.state == "unknown":
        ensure_started()
    deadline = time.monotonic() + timeout
    while not _s.ready.is_set():
        if _s.state in ("error", "missing"):
            raise NotReady(_s.message)
        if on_wait:
            on_wait(_s.progress)
        if time.monotonic() > deadline:
            raise NotReady(not_ready_message())
        _s.ready.wait(0.5)
    return ffmpeg()


def _reset_for_tests() -> None:
    global _s
    _s = _State()


# ---------------------------------------------------------------- deno (yt-dlp's JS runtime)

def deno_path() -> str | None:
    """deno from the official `deno` PyPI package (installed in the tool's env)."""
    try:
        import deno  # type: ignore[import-untyped]
        return deno.find_deno_bin()
    except Exception:
        return shutil.which("deno")


def put_deno_on_path() -> str | None:
    d = deno_path()
    if d:
        folder = os.path.dirname(d)
        parts = os.environ.get("PATH", "").split(os.pathsep)
        if folder not in parts:
            os.environ["PATH"] = os.pathsep.join([folder] + [p for p in parts if p])
    return d
