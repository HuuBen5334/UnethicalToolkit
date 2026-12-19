"""ffprobe wrapper, capability detection, path and naming helpers."""
from __future__ import annotations

import functools
import hashlib
import hmac
import json
import os
import re
import secrets
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from fractions import Fraction

from .. import ffbin, osutil
from . import config


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


# ---------------------------------------------------------------- capabilities
# All keyed by the ffmpeg path: ffmpeg may appear (download) or change while we run.

def _ffmpeg_or_none() -> str | None:
    try:
        return ffbin.ffmpeg()
    except ffbin.NotReady:
        return None


@functools.cache
def _encoders(ffmpeg: str) -> frozenset[str]:
    try:
        out = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True, text=True, timeout=15, **osutil.run_kwargs(),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return frozenset()
    names = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 6 and parts[0][0] in "VAS":
            names.add(parts[1])
    return frozenset(names)


def encoders() -> frozenset[str]:
    f = _ffmpeg_or_none()
    return _encoders(f) if f else frozenset()


@functools.cache
def _version(ffmpeg: str) -> str | None:
    try:
        out = subprocess.run(
            [ffmpeg, "-hide_banner", "-version"],
            capture_output=True, text=True, timeout=15, **osutil.run_kwargs(),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"ffmpeg version (\S+)", out)
    return m.group(1) if m else None


def ffmpeg_version() -> str | None:
    f = _ffmpeg_or_none()
    return _version(f) if f else None


# Hardware H.264/HEVC encoder families, in order of preference per platform.
HW_FAMILIES = {"darwin": ("videotoolbox",), "win32": ("nvenc", "qsv", "amf")}


@functools.cache
def _test_encode(ffmpeg: str, encoder: str, pix_fmt: str = "nv12") -> bool:
    """A tiny encode: listed encoders can still fail (no GPU, old driver)."""
    try:
        r = subprocess.run(
            [ffmpeg, "-hide_banner", "-nostdin", "-loglevel", "error",
             "-f", "lavfi", "-i", "color=c=black:s=320x240:r=30:d=0.2",
             "-frames:v", "5", "-pix_fmt", pix_fmt, "-c:v", encoder, "-f", "null", "-"],
            capture_output=True, timeout=30, **osutil.run_kwargs(),
        )
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


@functools.cache
def _hw_family(ffmpeg: str, plat: str) -> str | None:
    enc = _encoders(ffmpeg)
    for fam in HW_FAMILIES.get(plat, ()):
        if f"h264_{fam}" not in enc or f"hevc_{fam}" not in enc:
            continue
        if fam == "videotoolbox":   # always there on a Mac whose ffmpeg lists it
            return fam
        if _test_encode(ffmpeg, f"h264_{fam}") and _test_encode(ffmpeg, f"hevc_{fam}"):
            return fam
    return None


def hw_family() -> str | None:
    """'videotoolbox' | 'nvenc' | 'qsv' | 'amf' | None (software only). Cached per ffmpeg."""
    if os.environ.get("MEDIA_EXTRACTOR_HW", "").lower() in ("0", "off", "no", "false"):
        return None
    f = _ffmpeg_or_none()
    return _hw_family(f, sys.platform) if f else None


def hardware() -> bool:
    return hw_family() is not None


@functools.cache
def _prores_works(ffmpeg: str) -> bool:
    # Listed is not enough: VMs without a media engine (CI) list it but cannot encode.
    return _test_encode(ffmpeg, "prores_videotoolbox", "p210le")


def hw_prores() -> bool:
    if hw_family() != "videotoolbox" or "prores_videotoolbox" not in encoders():
        return False
    f = _ffmpeg_or_none()
    return bool(f) and _prores_works(f)


def aac_encoder() -> str:
    return "aac_at" if "aac_at" in encoders() else "aac"


def has_encoder(name: str) -> bool:
    return name in encoders()


# ---------------------------------------------------------------- probe

@dataclass
class Media:
    path: str
    size: int
    kind: str | None
    duration: float | None
    format: str
    v_index: int | None = None          # absolute stream index of the main video
    a_index: int | None = None          # first audio stream
    audio_count: int = 0
    vcodec: str | None = None
    width: int = 0                      # display size (rotation applied)
    height: int = 0
    fps: float = 0.0
    pix_fmt: str | None = None
    bit_depth: int = 8
    hdr: bool = False
    vprofile: str | None = None
    vbitrate: int | None = None
    acodec: str | None = None
    channels: int = 0
    sample_rate: int = 0
    abitrate: int | None = None
    abits: int = 16
    total_bitrate: int | None = None
    subtitles: list = field(default_factory=list)   # [(index, codec)]
    audios: list = field(default_factory=list)      # [(index, codec)]

    def info(self) -> dict:
        video = audio = None
        if self.v_index is not None:
            video = {"codec": self.vcodec, "width": self.width, "height": self.height,
                     "fps": round(self.fps, 3), "bitrate": self.vbitrate, "hdr": self.hdr}
        if self.a_index is not None:
            audio = {"codec": self.acodec, "channels": self.channels,
                     "sample_rate": self.sample_rate, "bitrate": self.abitrate}
        return {"kind": self.kind, "duration": self.duration, "format": self.format,
                "video": video, "audio": audio}


def _rate(s: str | None) -> float:
    try:
        f = Fraction(s or "0")
        return float(f) if f > 0 else 0.0
    except (ValueError, ZeroDivisionError):
        return 0.0


def _int(v) -> int | None:
    try:
        i = int(v)
        return i if i > 0 else None
    except (TypeError, ValueError):
        return None


def _float(v) -> float | None:
    try:
        f = float(v)
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


IMAGE_FORMATS = {"image2", "png_pipe", "jpeg_pipe", "webp_pipe", "bmp_pipe", "tiff_pipe"}


def probe(path: str) -> Media:
    """Raise ApiError(422) when ffprobe can't read the file."""
    try:
        ffprobe = ffbin.ffprobe()
    except ffbin.NotReady as e:
        raise ApiError(503, "ffmpeg_not_ready", str(e))
    try:
        r = subprocess.run(
            [ffprobe, "-v", "error", "-print_format", "json",
             "-show_format", "-show_streams", osutil.ff_path(path)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
            **osutil.run_kwargs(),
        )
    except subprocess.TimeoutExpired:
        raise ApiError(422, "probe_failed", "Timed out reading the file.")
    except OSError:
        raise ApiError(500, "no_ffprobe", "ffprobe couldn't be started.")
    if r.returncode != 0:
        raise ApiError(422, "not_media", "Not a media file ffmpeg can read.")
    try:
        data = json.loads(r.stdout or "{}")
    except json.JSONDecodeError:
        raise ApiError(422, "not_media", "Not a media file ffmpeg can read.")
    fmt = data.get("format") or {}
    streams = data.get("streams") or []
    m = Media(path=path, size=os.path.getsize(path), kind=None,
              duration=_float(fmt.get("duration")), format=fmt.get("format_name", ""),
              total_bitrate=_int(fmt.get("bit_rate")))
    for s in streams:
        t = s.get("codec_type")
        disp = s.get("disposition") or {}
        if t == "video" and not disp.get("attached_pic") and m.v_index is None:
            m.v_index = s["index"]
            m.vcodec = s.get("codec_name")
            w, h = int(s.get("width") or 0), int(s.get("height") or 0)
            rot = 0
            for sd in s.get("side_data_list") or []:
                if "rotation" in sd:
                    try:
                        rot = int(float(sd["rotation"]))
                    except (TypeError, ValueError):
                        pass
            if abs(rot) % 180 == 90:
                w, h = h, w
            m.width, m.height = w, h
            m.fps = _rate(s.get("avg_frame_rate")) or _rate(s.get("r_frame_rate"))
            if m.fps > 240:  # bogus timebase-derived rates
                m.fps = _rate(s.get("r_frame_rate")) if _rate(s.get("r_frame_rate")) <= 240 else 30.0
            m.pix_fmt = s.get("pix_fmt")
            bits = re.search(r"p(\d+)(le|be)$", m.pix_fmt or "")
            m.bit_depth = int(bits.group(1)) if bits else (_int(s.get("bits_per_raw_sample")) or 8)
            m.hdr = s.get("color_transfer") in ("smpte2084", "arib-std-b67")
            m.vprofile = s.get("profile")
            m.vbitrate = _int(s.get("bit_rate"))
            if m.duration is None:
                m.duration = _float(s.get("duration"))
        elif t == "audio":
            m.audio_count += 1
            m.audios.append((s["index"], s.get("codec_name")))
            if m.a_index is None:
                m.a_index = s["index"]
                m.acodec = s.get("codec_name")
                m.channels = int(s.get("channels") or 0)
                m.sample_rate = int(s.get("sample_rate") or 0)
                m.abitrate = _int(s.get("bit_rate"))
                m.abits = (_int(s.get("bits_per_raw_sample")) or _int(s.get("bits_per_sample")) or 16)
                if m.duration is None:
                    m.duration = _float(s.get("duration"))
        elif t == "subtitle":
            m.subtitles.append((s["index"], s.get("codec_name")))
    base = m.format.split(",")[0]
    if m.v_index is not None:
        single = base in IMAGE_FORMATS or (m.duration is None and m.vcodec in ("png", "mjpeg", "webp", "bmp", "tiff"))
        m.kind = "image" if single else "video"
    elif m.a_index is not None:
        m.kind = "audio"
    else:
        raise ApiError(422, "not_media", "No audio or video in this file.")
    return m


# ---------------------------------------------------------------- tokens

_SECRET = secrets.token_bytes(32)
_tokens: dict[str, str] = {}
_tokens_lock = threading.Lock()


def token_for(path: str) -> str:
    tok = hmac.new(_SECRET, path.encode("utf-8", "surrogateescape"), hashlib.sha256).hexdigest()[:40]
    with _tokens_lock:
        _tokens[tok] = path
    return tok


def path_for_token(tok: str) -> str | None:
    with _tokens_lock:
        return _tokens.get(tok)


# ---------------------------------------------------------------- paths

def _check_str(p) -> str:
    if not isinstance(p, str) or not p or "\x00" in p:
        raise ApiError(400, "bad_path", "Invalid path.")
    if not osutil.is_abs(p):
        raise ApiError(400, "bad_path", f"Path must be absolute: {p}")
    return os.path.realpath(p)


def resolve_input(p) -> str:
    rp = _check_str(p)
    if not os.path.isfile(rp):
        raise ApiError(400, "not_found", f"File not found: {os.path.basename(p) or p}")
    if not os.access(rp, os.R_OK):
        raise ApiError(400, "unreadable", f"Can't read {os.path.basename(rp)}.")
    return rp


def resolve_dir(p) -> str:
    rp = _check_str(p)
    if not os.path.isdir(rp):
        raise ApiError(400, "not_found", f"Folder not found: {p}")
    if not os.access(rp, os.W_OK | os.X_OK):
        raise ApiError(400, "not_writable", f"Can't write to {p}")
    return rp


def expand_folder(folder: str, recursive: bool, limit: int) -> list[str]:
    out: list[str] = []

    def media(name: str) -> bool:
        return not name.startswith(".") and "." in name and name.rsplit(".", 1)[-1].lower() in config.MEDIA_EXTS

    if recursive:
        for root, dirs, files in os.walk(folder):
            dirs[:] = sorted((d for d in dirs if not osutil.is_hidden(os.path.join(root, d), d)), key=str.casefold)
            for f in sorted(files, key=str.casefold):
                if media(f) and not osutil.is_hidden(os.path.join(root, f), f):
                    out.append(os.path.join(root, f))
                    if len(out) >= limit:
                        return out
    else:
        try:
            names = sorted(os.listdir(folder), key=str.casefold)
        except OSError:
            return out
        for f in names:
            p = os.path.join(folder, f)
            if media(f) and os.path.isfile(p) and not osutil.is_hidden(p, f):
                out.append(p)
                if len(out) >= limit:
                    break
    return out


# ---------------------------------------------------------------- output naming

_reserved: set[str] = set()
_reserved_lock = threading.Lock()


def part_path(final: str) -> str:
    d, base = os.path.split(final)
    stem, dot, ext = base.rpartition(".")
    return os.path.join(d, f".{stem}.part.{ext}")


def reserve_output(folder: str, stem: str, ext: str) -> str:
    """Pick '<stem>.<ext>', '<stem> 2.<ext>', … that doesn't exist (nor its temp)."""
    stem = stem.strip().rstrip(".") or "output"
    if len(stem.encode()) > 200:
        stem = stem.encode()[:200].decode("utf-8", "ignore").rstrip(". ")
    stem = osutil.fix_reserved(stem)
    with _reserved_lock:
        n = 1
        while True:
            name = f"{stem}.{ext}" if n == 1 else f"{stem} {n}.{ext}"
            p = os.path.join(folder, name)
            key = osutil.path_key(p)
            if key not in _reserved and not os.path.lexists(p) and not os.path.lexists(part_path(p)):
                _reserved.add(key)
                return p
            n += 1


def release_output(p: str | None) -> None:
    if p:
        with _reserved_lock:
            _reserved.discard(osutil.path_key(p))


def commit_output(temp: str, final: str) -> str:
    """Move temp → final without ever replacing an existing file. Returns the final path."""
    folder, base = os.path.split(final)
    stem, _, ext = base.rpartition(".")
    for _ in range(100):
        try:
            os.link(temp, final)
            os.unlink(temp)
            return final
        except FileExistsError:
            pass
        except OSError:
            # Filesystems without hard links (exFAT, some network shares).
            if not os.path.lexists(final):
                os.rename(temp, final)
                return final
        new = reserve_output(folder, re.sub(r" \d+$", "", stem), ext)
        release_output(final)
        final = new
    raise ApiError(500, "rename_failed", "Couldn't pick an output name.")


# ---------------------------------------------------------------- ffmpeg errors

_GENERIC = re.compile(
    r"^(Conversion failed!?|Error while (?:processing|filtering|decoding).*|"
    r"Error opening output files?:.*|Nothing was written into output file.*|"
    r"Terminating thread.*|Exiting normally.*|Error closing .*|"
    r"Error (?:submitting|sending) .*|Task finished with error code.*|"
    r".*received signal.*)$",
    re.I,
)
_PREFIX = re.compile(r"^\[[^\]]*@ ?0x[0-9a-f]+\]\s*|^\[[a-z]+#\d+:\d+(?:/[\w-]+)? @ 0x[0-9a-f]+\]\s*|^\[[\w#:/ -]+\]\s*", re.I)

_FRIENDLY = [
    (re.compile(r"Invalid data found when processing input", re.I), "ffmpeg can't read this file (invalid or unsupported data)."),
    (re.compile(r"Permission denied", re.I), "Permission denied writing the output."),
    (re.compile(r"No space left on device", re.I), "The disk is full."),
    (re.compile(r"codec not currently supported in container|Could not find tag for codec", re.I),
     "This codec can't be stored in that container."),
]


def summarize_stderr(lines: list[str]) -> str:
    clean = []
    for raw in lines:
        s = raw.strip()
        if not s:
            continue
        s = _PREFIX.sub("", s).strip()
        clean.append(s)
    useful = [s for s in clean if not _GENERIC.match(s)]
    pick = useful[-1] if useful else (clean[-1] if clean else "ffmpeg failed.")
    for rx, msg in _FRIENDLY:
        if any(rx.search(s) for s in clean):
            return msg
    pick = pick.replace("file:", "")
    return pick[:300]
