"""Presets and ffmpeg argument building. Pure functions: no processes are started here."""
from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import config
from .media import ApiError, Media, aac_encoder, encoders, has_encoder, hw_family, hw_prores

# ---------------------------------------------------------------- presets

PRESETS: list[dict] = [
    {"id": "mp4-h264", "group": "Video", "label": "MP4 · H.264", "ext": "mp4",
     "description": "H.264 + AAC. Plays everywhere.", "hardware": True},
    {"id": "mp4-hevc", "group": "Video", "label": "MP4 · HEVC", "ext": "mp4",
     "description": "HEVC + AAC. About half the size of H.264; plays on Apple devices and most modern players.", "hardware": True},
    {"id": "webm-vp9", "group": "Video", "label": "WebM · VP9", "ext": "webm",
     "description": "VP9 + Opus. For the web.", "hardware": False},
    {"id": "mp4-av1", "group": "Video", "label": "MP4 · AV1", "ext": "mp4",
     "description": "AV1 (SVT-AV1) + AAC. Smallest files, slow to encode.", "hardware": False},
    {"id": "mov-prores", "group": "Video", "label": "MOV · ProRes 422", "ext": "mov",
     "description": "ProRes 422 + PCM. Large; for editing.", "hardware": True},
    {"id": "remux-mp4", "group": "Remux", "label": "Remux to MP4", "ext": "mp4",
     "description": "Change the container only. Instant and lossless.", "hardware": False},
    {"id": "remux-mkv", "group": "Remux", "label": "Remux to MKV", "ext": "mkv",
     "description": "Change the container only. Instant and lossless; keeps all tracks.", "hardware": False},
    {"id": "mp3", "group": "Audio", "label": "MP3", "ext": "mp3",
     "description": "MP3, VBR V0 (~245 kbps). Plays everywhere.", "hardware": False},
    {"id": "m4a-aac", "group": "Audio", "label": "M4A · AAC", "ext": "m4a",
     "description": "AAC 256 kbps.", "hardware": False},
    {"id": "opus", "group": "Audio", "label": "Opus", "ext": "opus",
     "description": "Opus 128 kbps. Best quality per byte.", "hardware": False},
    {"id": "flac", "group": "Audio", "label": "FLAC", "ext": "flac",
     "description": "Lossless, compressed.", "hardware": False},
    {"id": "wav", "group": "Audio", "label": "WAV", "ext": "wav",
     "description": "Uncompressed PCM.", "hardware": False},
    {"id": "alac", "group": "Audio", "label": "ALAC (M4A)", "ext": "m4a",
     "description": "Apple Lossless.", "hardware": False},
]
PRESET_BY_ID = {p["id"]: p for p in PRESETS}
VIDEO_PRESETS = {p["id"] for p in PRESETS if p["group"] == "Video"}
AUDIO_PRESETS = {p["id"] for p in PRESETS if p["group"] == "Audio"}
REMUX_PRESETS = {p["id"] for p in PRESETS if p["group"] == "Remux"}


def _preset_hw(pid: str) -> bool:
    if not PRESET_BY_ID[pid]["hardware"]:
        return False
    if pid == "mov-prores":
        return hw_prores()        # only VideoToolbox has a ProRes encoder
    return hw_family() is not None


def presets() -> list[dict]:
    return [dict(p, hardware=_preset_hw(p["id"])) for p in PRESETS]


def _require(*names: str) -> None:
    """422 when this ffmpeg lacks an encoder (e.g. a minimal system build)."""
    have = encoders()
    if not have:
        return  # unknown: let ffmpeg say what's wrong
    missing = [n for n in names if n not in have]
    if missing:
        raise ApiError(422, "no_encoder", f"This ffmpeg build has no {missing[0]} encoder.")


# ---------------------------------------------------------------- request models

class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class JobSpec(_Strict):
    input: str
    op: Literal["convert", "compress", "trim", "audio", "gif"]
    output_dir: str | None = None
    start: float | None = Field(None, ge=0)
    end: float | None = Field(None, gt=0)
    options: dict = Field(default_factory=dict)


class ConvertOpts(_Strict):
    preset: str = "mp4-h264"
    encoder: Literal["hardware", "software"] | None = None
    quality: int = Field(70, ge=0, le=100)
    height: Literal[2160, 1440, 1080, 720, 480, 360] | None = None
    fps: Literal[60, 30, 24] | None = None
    audio_bitrate: int | None = Field(None, ge=16, le=1536)
    audio: bool = True
    bitrate: int | None = Field(None, ge=16, le=1536)       # audio presets
    sample_rate: int | None = Field(None, ge=8000, le=192000)


class CompressOpts(_Strict):
    target_mb: float = Field(gt=0, le=1_000_000)
    preset: Literal["mp4-h264", "mp4-hevc"] = "mp4-h264"
    audio_kbps: int | None = Field(None, ge=0, le=512)
    two_pass: bool = True


class TrimOpts(_Strict):
    mode: Literal["fast", "precise"] = "fast"


class AudioOpts(_Strict):
    format: str = "copy"
    bitrate: int | None = Field(None, ge=16, le=1536)
    sample_rate: int | None = Field(None, ge=8000, le=192000)


class GifOpts(_Strict):
    format: Literal["gif", "webp", "mp4"] = "gif"
    fps: int = Field(15, ge=1, le=60)
    width: int = Field(480, ge=16, le=3840)
    loop: bool = True
    quality: Literal["high", "small"] = "high"


OPTION_MODELS = {"convert": ConvertOpts, "compress": CompressOpts, "trim": TrimOpts,
                 "audio": AudioOpts, "gif": GifOpts}


def validation_message(e: ValidationError, prefix: str = "") -> str:
    parts = []
    for err in e.errors()[:3]:
        loc = ".".join(str(x) for x in err.get("loc", ()) if x != "body")
        msg = err.get("msg", "invalid")
        if err.get("type") == "extra_forbidden":
            msg = "unknown option"
        parts.append(f"{prefix}{loc}: {msg}" if loc else msg)
    return "; ".join(parts) or "Invalid request."


# ---------------------------------------------------------------- plan

@dataclass
class Plan:
    op: str
    label: str
    queue: str                      # hw | sw | light
    out_dir: str
    stem: str
    ext: str
    start: float = 0.0
    clip: float | None = None       # duration of the output (seconds)
    trimmed: bool = False           # an end was given → pass -t
    args: list[str] = field(default_factory=list)   # output options (between input and output path)
    stage: str = "Encoding"
    kind: str = "simple"            # simple | compress | webp
    notes: list[str] = field(default_factory=list)
    compress: dict | None = None
    webp: dict | None = None
    fast_seek_copy: bool = False


def _q_x264(q: int) -> int:
    return round(34 - 0.2 * q)          # 70 → 20, 100 → 14, 0 → 34


def _q_vt(q: int) -> int:
    return max(1, min(100, round(30 + 0.55 * q)))   # 70 → 68


def _even(x: float) -> int:
    return max(2, int(round(x / 2.0)) * 2)


def _scaled(m: Media, short: int | None) -> tuple[int, int] | None:
    """Downscale so the short side is ≤ short; also force even dimensions. None = untouched."""
    w, h = m.width, m.height
    if not w or not h:
        return None
    if short and min(w, h) > short:
        if w >= h:
            nh, nw = short, _even(w * short / h)
        else:
            nw, nh = short, _even(h * short / w)
        return nw, nh
    if w % 2 or h % 2:
        return w - w % 2, h - h % 2
    return None


def _vf(scale: tuple[int, int] | None, fps: float | None, pix: str | None) -> list[str]:
    f = []
    if fps:
        f.append(f"fps={fps:g}")
    if scale:
        f.append(f"scale={scale[0]}:{scale[1]}:flags=lanczos")
    if pix:
        f.append(f"format={pix}")
    return ["-vf", ",".join(f)] if f else []


def _container_flags(ext: str) -> list[str]:
    if ext in ("mp4", "m4v", "mov", "m4a", "3gp"):
        return ["-movflags", "+faststart"]
    return []


def _meta(trimmed: bool) -> list[str]:
    a = ["-map_metadata", "0"]
    if trimmed:
        a += ["-map_chapters", "-1"]
    return a


def _aac_args(kbps: int | None, m: Media) -> list[str]:
    if not kbps:
        kbps = 96 if m.channels == 1 else 160 if m.channels <= 2 else 384
    a = ["-c:a", aac_encoder(), "-b:a", f"{kbps}k"]
    if m.channels > 8:
        a += ["-ac", "8"]
    return a


def _hdr_note(m: Media, keeps_10bit: bool) -> str | None:
    if not m.hdr:
        return None
    if keeps_10bit:
        return "HDR source: kept 10-bit HDR."
    return "HDR source: written as 8-bit without tone mapping (colours may look flat on SDR screens). HEVC keeps HDR."


# ---- convert

def _hw_args(fam: str, codec: str, quality: int, ten: bool) -> tuple[list[str], str]:
    """(codec args, pixel format) for a hardware H.264/HEVC encoder family."""
    enc = f"{codec}_{fam}"
    q = _q_x264(quality)
    if fam == "videotoolbox":
        a = ["-c:v", enc, "-q:v", str(_q_vt(quality))]
        pix8, pix10 = "yuv420p", "p010le"
    elif fam == "nvenc":
        a = ["-c:v", enc, "-preset", "p5", "-rc", "vbr", "-cq", str(q + (3 if codec == "h264" else 5)), "-b:v", "0"]
        pix8, pix10 = "yuv420p", "p010le"
    elif fam == "qsv":
        a = ["-c:v", enc, "-preset", "medium", "-global_quality", str(q + (2 if codec == "h264" else 4))]
        pix8, pix10 = "nv12", "p010le"
    else:  # amf
        qp = str(q + (2 if codec == "h264" else 4))
        a = ["-c:v", enc, "-quality", "balanced", "-rc", "cqp", "-qp_i", qp, "-qp_p", qp]
        if codec == "h264":
            a += ["-qp_b", qp]
        pix8, pix10 = "nv12", "p010le"
    if codec == "h264":
        return a + ["-profile:v", "high"], pix8
    a += ["-tag:v", "hvc1"]
    if ten:
        return a + ["-profile:v", "main10"], pix10
    return a + ["-profile:v", "main"], pix8


def _video_codec(preset: str, fam: str | None, quality: int, m: Media) -> tuple[list[str], str | None, list[str]]:
    """Return (codec args, pixel format for -vf, notes). fam = hardware family or None."""
    ten = m.bit_depth > 8
    notes: list[str] = []
    if preset == "mp4-h264":
        n = _hdr_note(m, False)
        notes += [n] if n else []
        if fam:
            a, pix = _hw_args(fam, "h264", quality, False)
            return a, pix, notes
        _require("libx264")
        return ["-c:v", "libx264", "-crf", str(_q_x264(quality)),
                "-preset", "slow" if quality >= 85 else "medium", "-profile:v", "high"], "yuv420p", notes
    if preset == "mp4-hevc":
        n = _hdr_note(m, ten)
        notes += [n] if n else []
        if fam:
            a, pix = _hw_args(fam, "hevc", quality, ten)
            return a, pix, notes
        _require("libx265")
        a = ["-c:v", "libx265", "-crf", str(_q_x264(quality) + 4), "-preset", "medium",
             "-tag:v", "hvc1", "-x265-params", "log-level=error"]
        return (a + ["-profile:v", "main10"], "yuv420p10le", notes) if ten else (a, "yuv420p", notes)
    if preset == "webm-vp9":
        n = _hdr_note(m, False)
        notes += [n] if n else []
        _require("libvpx-vp9")
        return ["-c:v", "libvpx-vp9", "-crf", str(round(48 - 0.25 * quality)), "-b:v", "0",
                "-row-mt", "1", "-deadline", "good", "-cpu-used", "2" if quality >= 85 else "4"], "yuv420p", notes
    if preset == "mp4-av1":
        n = _hdr_note(m, ten)
        notes += [n] if n else []
        _require("libsvtav1")
        return ["-c:v", "libsvtav1", "-crf", str(round(50 - 0.3 * quality)),
                "-preset", "5" if quality >= 85 else "7"], ("yuv420p10le" if ten else "yuv420p"), notes
    if preset == "mov-prores":
        if fam == "videotoolbox":
            return ["-c:v", "prores_videotoolbox", "-profile:v", "standard"], "p210le", notes
        return ["-c:v", "prores_ks", "-profile:v", "2", "-vendor", "apl0"], "yuv422p10le", notes
    raise ApiError(400, "bad_preset", f"Unknown video preset: {preset}")


def _audio_for_video(preset: str, m: Media, kbps: int | None, keep: bool, trimmed: bool) -> list[str]:
    if not keep or m.a_index is None:
        return ["-an"]
    a = ["-map", f"0:{m.a_index}"]
    if preset == "webm-vp9":
        if m.acodec == "opus" and not kbps and not trimmed:
            return a + ["-c:a", "copy"]
        a += ["-c:a", "libopus", "-b:a", f"{kbps or 128}k"]
        return a + (["-ac", "2"] if m.channels > 2 else [])
    if preset == "mov-prores":
        return a + ["-c:a", "pcm_s24le" if m.abits > 16 else "pcm_s16le"]
    if m.acodec == "aac" and not kbps and not trimmed:
        return a + ["-c:a", "copy"]
    return a + _aac_args(kbps, m)


def audio_preset_args(pid: str, m: Media, bitrate: int | None, sample_rate: int | None) -> list[str]:
    a = ["-map", f"0:{m.a_index}", "-vn", "-sn", "-dn"]
    stereo = ["-ac", "2"] if m.channels > 2 else []
    if pid == "mp3":
        _require("libmp3lame")
        a += ["-c:a", "libmp3lame"] + (["-b:a", f"{bitrate}k"] if bitrate else ["-q:a", "0"]) + stereo
        if not sample_rate and m.sample_rate > 48000:
            sample_rate = 48000
    elif pid == "m4a-aac":
        a += ["-c:a", aac_encoder(), "-b:a", f"{bitrate or 256}k"]
    elif pid == "opus":
        _require("libopus")
        a += ["-c:a", "libopus", "-b:a", f"{bitrate or 128}k"] + stereo
    elif pid == "flac":
        a += ["-c:a", "flac", "-compression_level", "8"]
    elif pid == "wav":
        a += ["-c:a", "pcm_s24le" if m.abits > 16 else "pcm_s16le"]
    elif pid == "alac":
        a += ["-c:a", "alac"]
    else:
        raise ApiError(400, "bad_preset", f"Unknown audio preset: {pid}")
    if sample_rate:
        a += ["-ar", str(sample_rate)]
    return a


MP4_VIDEO = {"h264", "hevc", "av1", "mpeg4", "mpeg2video", "mpeg1video", "vp9", "mjpeg"}
MP4_AUDIO = {"aac", "mp3", "ac3", "eac3", "opus", "flac", "alac", "mp2", "dts"}
_TEXT_SUBS = {"subrip", "ass", "ssa", "webvtt", "mov_text", "text"}


def _remux_args(pid: str, m: Media) -> list[str]:
    a: list[str] = []
    if pid == "remux-mp4":
        if m.v_index is not None and m.vcodec not in MP4_VIDEO:
            raise ApiError(422, "remux_incompatible",
                           f"Can't remux to MP4: the video is {(m.vcodec or '?').upper()}. "
                           "Use Convert → MP4 · H.264, or Remux to MKV.")
        auds = [i for i, c in m.audios if c in MP4_AUDIO]
        if m.audios and not auds:
            raise ApiError(422, "remux_incompatible",
                           f"Can't remux to MP4: the audio is {(m.acodec or '?').upper()}. "
                           "Use Convert → MP4 · H.264, or Remux to MKV.")
        if m.v_index is not None:
            a += ["-map", f"0:{m.v_index}"]
        for i in auds:
            a += ["-map", f"0:{i}"]
        subs = [i for i, c in m.subtitles if c in _TEXT_SUBS]
        for i in subs:
            a += ["-map", f"0:{i}"]
        a += ["-c", "copy"]
        if subs:
            a += ["-c:s", "mov_text"]
        if m.vcodec == "hevc":
            a += ["-tag:v", "hvc1"]
        return a
    # mkv: keeps everything playable
    if m.v_index is not None:
        a += ["-map", f"0:{m.v_index}"]
    for i, _ in m.audios:
        a += ["-map", f"0:{i}"]
    for i, _ in m.subtitles:
        a += ["-map", f"0:{i}"]
    a += ["-c", "copy"]
    for n, (_, c) in enumerate(m.subtitles):
        if c == "mov_text":
            a += [f"-c:s:{n}", "srt"]
    return a


def _label_convert(pid: str, hw: bool) -> str:
    p = PRESET_BY_ID[pid]
    if pid in VIDEO_PRESETS:
        return f"{p['label']} ({'hardware' if hw else 'software'})"
    return p["label"]


def _in_ext(m: Media) -> str:
    return os.path.splitext(m.path)[1].lstrip(".").lower()


def _stem(m: Media) -> str:
    return os.path.splitext(os.path.basename(m.path))[0]


def _suffix_same_ext(m: Media, ext: str, suffix: str) -> str:
    return _stem(m) + (suffix if _in_ext(m) == ext else "")


def plan_convert(o: ConvertOpts, m: Media, out_dir: str, start: float, clip: float | None, trimmed: bool) -> Plan:
    pid = o.preset
    if pid not in PRESET_BY_ID:
        raise ApiError(400, "bad_preset", f"Unknown preset: {pid}")
    p = PRESET_BY_ID[pid]
    ext = p["ext"]
    stem = _suffix_same_ext(m, ext, " (converted)")
    plan = Plan(op="convert", label="", queue="light", out_dir=out_dir, stem=stem, ext=ext,
                start=start, clip=clip, trimmed=trimmed)
    if pid in AUDIO_PRESETS:
        if m.a_index is None:
            raise ApiError(422, "no_audio", "This file has no audio track.")
        plan.label = p["label"]
        plan.args = audio_preset_args(pid, m, o.bitrate or o.audio_bitrate, o.sample_rate) + _meta(trimmed) + _container_flags(ext)
        return plan
    if pid in REMUX_PRESETS:
        plan.label = p["label"]
        plan.args = _remux_args(pid, m) + _meta(trimmed) + _container_flags(ext)
        plan.stage = "Copying"
        if start > 0 or trimmed:
            plan.args += ["-avoid_negative_ts", "make_zero"]
        return plan
    if m.v_index is None:
        raise ApiError(422, "no_video", "This file has no video; pick an audio preset.")
    hw = _preset_hw(pid) and o.encoder != "software"
    fam = hw_family() if hw else None
    codec, pix, notes = _video_codec(pid, fam, o.quality, m)
    fps = o.fps if (o.fps and m.fps and m.fps > o.fps + 0.01) else None
    scale = _scaled(m, o.height)
    plan.label = _label_convert(pid, hw)
    plan.queue = "hw" if hw else "sw"
    plan.notes += notes
    if scale and o.height and min(m.width, m.height) > o.height:
        plan.notes.append(f"Downscaled to {o.height}p.")
    plan.args = (["-map", f"0:{m.v_index}"] + _vf(scale, fps, pix) + codec
                 + _audio_for_video(pid, m, o.audio_bitrate, o.audio, trimmed)
                 + _meta(trimmed) + _container_flags(ext))
    return plan


# ---- compress

BPP_DOWNSCALE = {"mp4-h264": 0.07, "mp4-hevc": 0.05}
BPP_FLOOR = {"mp4-h264": 0.035, "mp4-hevc": 0.025}   # below this at 360p → infeasible
MB = 1024 * 1024


def _fmt_mb(x: float) -> str:
    return f"{x:g}" if x == int(x) else f"{x:.1f}".rstrip("0").rstrip(".")


def plan_compress(o: CompressOpts, m: Media, out_dir: str, start: float, clip: float, trimmed: bool) -> Plan:
    if m.v_index is None:
        raise ApiError(422, "no_video", "Compress to size needs a video file.")
    if not clip or clip <= 0:
        raise ApiError(422, "no_duration", "Can't tell how long this file is.")
    has_audio = m.a_index is not None
    total_kbps = o.target_mb * 8 * MB / clip / 1000 * 0.97
    if not has_audio:
        a_kbps = 0
    elif o.audio_kbps is not None:
        a_kbps = o.audio_kbps
    else:
        a_kbps = 128 if 128 <= 0.2 * total_kbps else 96
    v_kbps = total_kbps - a_kbps
    notes: list[str] = []

    # Don't spend more than the source has: cap at the source's own video bitrate.
    src_v = m.vbitrate or (m.total_bitrate - (m.abitrate or 0) * (1 if has_audio else 0) if m.total_bitrate else None)
    capped = False
    if src_v and v_kbps * 1000 > src_v * 1.05:
        v_kbps = src_v * 1.05 / 1000
        capped = True
        notes.append("The source is already under the target bitrate; kept its quality.")

    fps_src = m.fps or 30.0
    short_src = min(m.width, m.height) or 360
    ladder = [short_src] + [h for h in (1080, 720, 480, 360) if h < short_src]
    thr = BPP_DOWNSCALE[o.preset]

    def dims(short: int) -> tuple[int, int]:
        if short >= short_src:
            return m.width - m.width % 2, m.height - m.height % 2
        if m.width >= m.height:
            return _even(m.width * short / m.height), short
        return short, _even(m.height * short / m.width)

    choice = None
    if capped:
        w, h = dims(short_src)
        choice = (short_src, w, h, fps_src)
    for fps in ([] if choice else [fps_src] + ([30.0] if fps_src > 30.5 else [])):
        for short in ladder:
            w, h = dims(short)
            if v_kbps * 1000 >= w * h * fps * thr:
                choice = (short, w, h, fps)
                break
        if choice:
            break
    if not choice:
        short = ladder[-1]
        w, h = dims(short)
        fps = min(fps_src, 30.0)
        need = w * h * fps * BPP_FLOOR[o.preset] / 1000
        if v_kbps < max(need, 50):
            min_a = 0 if not has_audio else (o.audio_kbps if o.audio_kbps is not None else 96)
            min_mb = (max(need, 50) + min_a) * 1000 * clip / 8 / 0.97 / MB
            min_mb = math.ceil(min_mb * 10) / 10
            raise ApiError(400, "target_too_small",
                           f"{_fmt_mb(o.target_mb)} MB is too small for {clip:.0f} s of video "
                           f"(smallest feasible: about {_fmt_mb(min_mb)} MB).")
        choice = (short, w, h, fps)
        notes.append("Very low bitrate for this length; quality will be poor.")
    short, w, h, fps = choice
    scale = None
    if short < short_src:
        scale = (w, h)
        notes.append(f"Downscaled to {short}p to fit {_fmt_mb(o.target_mb)} MB.")
    elif m.width % 2 or m.height % 2:
        scale = (w, h)
    out_fps = fps if fps < fps_src - 0.5 else None
    if out_fps:
        notes.append(f"Reduced to {fps:g} fps to fit.")
    hevc = o.preset == "mp4-hevc"
    _require("libx265" if hevc else "libx264")
    ten = hevc and m.bit_depth > 8
    pix = "yuv420p10le" if ten else "yuv420p"
    n = _hdr_note(m, ten)
    if n:
        notes.append(n)
    if a_kbps and m.a_index is not None:
        audio = ["-map", f"0:{m.a_index}", "-c:a", aac_encoder(), "-b:a", f"{a_kbps}k"]
        if aac_encoder() == "aac_at":
            audio += ["-aac_at_mode", "cbr"]
        if m.channels > 2:
            audio += ["-ac", "2"]
    else:
        audio = ["-an"]
    plan = Plan(op="compress", label=f"Compress to {_fmt_mb(o.target_mb)} MB · {'HEVC' if hevc else 'H.264'}",
                queue="sw", out_dir=out_dir, stem=f"{_stem(m)} ({_fmt_mb(o.target_mb)} MB)", ext="mp4",
                start=start, clip=clip, trimmed=trimmed, kind="compress", notes=notes)
    plan.compress = {
        "v_kbps": v_kbps, "a_kbps": a_kbps, "two_pass": o.two_pass, "hevc": hevc,
        "target_bytes": int(o.target_mb * MB),
        "vf": _vf(scale, out_fps, pix), "audio": audio, "ten": ten,
        "vmap": ["-map", f"0:{m.v_index}"],
        "tail": _meta(trimmed) + ["-movflags", "+faststart"],
    }
    return plan


def compress_video_args(c: dict, v_kbps: float, pass_no: int | None, stats: str) -> list[str]:
    br = f"{max(int(v_kbps), 20)}k"
    if c["hevc"]:
        xp = "log-level=error"
        if pass_no:
            xp += f":pass={pass_no}:stats={stats}"
        a = ["-c:v", "libx265", "-preset", "medium", "-b:v", br, "-tag:v", "hvc1", "-x265-params", xp]
        if c["ten"]:
            a += ["-profile:v", "main10"]
        return a
    a = ["-c:v", "libx264", "-preset", "medium", "-b:v", br, "-profile:v", "high"]
    if pass_no:
        a += ["-pass", str(pass_no), "-passlogfile", stats]
    return a


# ---- trim

H264_CONTAINERS = {"mp4", "m4v", "mov", "mkv", "ts", "m2ts", "mts", "3gp", "avi", "flv"}


def _precise_video(m: Media, ext: str) -> tuple[list[str], str | None, str]:
    """(codec args, pix fmt, ext) re-encoding with the source's codec at high quality."""
    ten = m.bit_depth > 8
    c = m.vcodec
    mp4ish = ext in ("mp4", "m4v", "mov", "3gp")
    if ext == "gif" or c == "gif":
        return ["GIF"], None, "gif"
    if c == "hevc" and ext in H264_CONTAINERS:
        a = ["-c:v", "libx265", "-crf", "20", "-preset", "medium", "-x265-params", "log-level=error"]
        if mp4ish:
            a += ["-tag:v", "hvc1"]
        return a, ("yuv420p10le" if ten else "yuv420p"), ext
    if c in ("vp9", "vp8") and ext in ("webm", "mkv"):
        return ["-c:v", "libvpx-vp9", "-crf", "24", "-b:v", "0", "-row-mt", "1",
                "-deadline", "good", "-cpu-used", "3"], "yuv420p", ext
    if c == "av1" and ext in ("webm", "mkv", "mp4", "mov"):
        return ["-c:v", "libsvtav1", "-crf", "24", "-preset", "6"], ("yuv420p10le" if ten else "yuv420p"), ext
    if c == "prores" and ext in ("mov", "mkv"):
        prof = {"proxy": "0", "lt": "1", "standard": "2", "hq": "3", "4444": "4", "4444 xq": "5", "xq": "5"}.get(
            (m.vprofile or "").lower(), "2")
        pix = "yuva444p10le" if prof in ("4", "5") else "yuv422p10le"
        return ["-c:v", "prores_ks", "-profile:v", prof, "-vendor", "apl0"], pix, ext
    if c in ("mpeg2video", "mpeg1video") and ext in ("mpg", "mpeg", "vob", "ts", "m2ts", "mts"):
        return ["-c:v", "mpeg2video", "-q:v", "2"], "yuv420p", ext
    if ext == "webm":
        return ["-c:v", "libvpx-vp9", "-crf", "24", "-b:v", "0", "-row-mt", "1",
                "-deadline", "good", "-cpu-used", "3"], "yuv420p", ext
    out_ext = ext if ext in H264_CONTAINERS else "mkv"
    return ["-c:v", "libx264", "-crf", "18", "-preset", "medium"], ("yuv420p10le" if ten and c == "h264" else "yuv420p"), out_ext


def _precise_audio(m: Media, ext: str) -> list[str]:
    c = m.acodec or ""
    src_k = (m.abitrate or 0) // 1000
    if c == "aac":
        if ext == "webm":
            return ["-c:a", "libopus", "-b:a", "160k"]
        return ["-c:a", aac_encoder(), "-b:a", f"{min(max(src_k, 160), 512)}k"]
    if c == "mp3":
        return ["-c:a", "libmp3lame", "-q:a", "0"]
    if c in ("opus", "vorbis"):
        return ["-c:a", "libopus", "-b:a", f"{min(max(src_k, 128), 510)}k"] + (["-ac", "2"] if m.channels > 2 else [])
    if c in ("flac", "alac") or c.startswith("pcm_"):
        return ["-c:a", c]
    if c in ("ac3", "eac3", "mp2", "wmav2"):
        return ["-c:a", c, "-b:a", f"{max(src_k, 192)}k"]
    if ext == "webm":
        return ["-c:a", "libopus", "-b:a", "160k"]
    return _aac_args(None, m)


AUDIO_COPY_EXT = {"aac": "m4a", "opus": "opus", "mp3": "mp3"}


def plan_trim(o: TrimOpts, m: Media, out_dir: str, start: float, clip: float | None, trimmed: bool) -> Plan:
    ext = _in_ext(m) or "mkv"
    if ext not in config.MEDIA_EXTS:
        ext = "mkv"
    plan = Plan(op="trim", label=f"Trim ({o.mode})", queue="light", out_dir=out_dir,
                stem=f"{_stem(m)} (trim)", ext=ext, start=start, clip=clip, trimmed=trimmed)
    maps: list[str] = []
    if m.v_index is not None:
        maps += ["-map", f"0:{m.v_index}"]
    if o.mode == "fast":
        for i, _ in m.audios:
            maps += ["-map", f"0:{i}"]
        plan.args = maps + ["-c", "copy", "-avoid_negative_ts", "make_zero"] + _meta(True) + _container_flags(ext)
        if ext == "mp4" and m.vcodec == "hevc":
            plan.args += ["-tag:v", "hvc1"]
        plan.stage = "Copying"
        if m.v_index is not None and start > 0:
            plan.notes.append("Fast trim starts at the nearest keyframe before the start time.")
        return plan
    # precise
    audio = (["-map", f"0:{m.a_index}"] + _precise_audio(m, ext)) if m.a_index is not None else ["-an"]
    if m.v_index is None:
        plan.args = audio + _meta(True) + _container_flags(ext)
        return plan
    codec, pix, out_ext = _precise_video(m, ext)
    if out_ext != ext:
        plan.notes.append(f"Saved as .{out_ext}: the .{ext} container can't hold the re-encoded video.")
        plan.ext = out_ext
        audio = (["-map", f"0:{m.a_index}"] + _precise_audio(m, out_ext)) if m.a_index is not None else ["-an"]
    plan.queue = "sw"
    if codec == ["GIF"]:
        plan.args = ["-filter_complex",
                     f"[0:{m.v_index}]split[a][b];[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=sierra2_4a:diff_mode=rectangle",
                     "-an", "-loop", "0"]
        plan.queue = "light"
        return plan
    plan.args = maps + _vf(_scaled(m, None), None, pix) + codec + audio + _meta(True) + _container_flags(plan.ext)
    return plan


def plan_audio(o: AudioOpts, m: Media, out_dir: str, start: float, clip: float | None, trimmed: bool) -> Plan:
    if m.a_index is None:
        raise ApiError(422, "no_audio", "This file has no audio track.")
    fmt = o.format
    if fmt == "copy":
        ext = AUDIO_COPY_EXT.get(m.acodec or "", "mka")
        args = ["-map", f"0:{m.a_index}", "-vn", "-sn", "-dn", "-c:a", "copy"]
        label = f"Extract audio · original ({(m.acodec or '?').upper()})"
        stage = "Copying"
    elif fmt in AUDIO_PRESETS:
        ext = PRESET_BY_ID[fmt]["ext"]
        args = audio_preset_args(fmt, m, o.bitrate, o.sample_rate)
        label = f"Extract audio · {PRESET_BY_ID[fmt]['label']}"
        stage = "Encoding"
    else:
        raise ApiError(400, "bad_format", f"Unknown audio format: {fmt}")
    plan = Plan(op="audio", label=label, queue="light", out_dir=out_dir,
                stem=_suffix_same_ext(m, ext, " (audio)"), ext=ext, start=start, clip=clip,
                trimmed=trimmed, stage=stage)
    plan.args = args + _meta(trimmed) + _container_flags(ext)
    return plan


def plan_gif(o: GifOpts, m: Media, out_dir: str, start: float, clip: float | None, trimmed: bool) -> Plan:
    if m.v_index is None:
        raise ApiError(422, "no_video", "Making a GIF needs a video file.")
    if clip is None or clip > 60.05:
        raise ApiError(400, "too_long", "GIFs are limited to 60 seconds; set a start and end to trim the clip first.")
    fps = min(o.fps, round(m.fps) if m.fps else o.fps) or o.fps
    w = min(o.width, m.width or o.width)
    plan = Plan(op="gif", label="", queue="light", out_dir=out_dir, stem=_stem(m), ext=o.format,
                start=start, clip=clip, trimmed=trimmed)
    if o.format == "gif":
        w = max(2, w)
        if o.quality == "high":
            pal, use = "palettegen=stats_mode=diff", "paletteuse=dither=sierra2_4a:diff_mode=rectangle"
        else:
            pal, use = "palettegen=max_colors=128:stats_mode=diff", "paletteuse=dither=bayer:bayer_scale=3:diff_mode=rectangle"
        plan.args = ["-filter_complex",
                     f"[0:{m.v_index}]fps={fps},scale={w}:-1:flags=lanczos,split[s0][s1];[s0]{pal}[p];[s1][p]{use}",
                     "-an", "-loop", "0" if o.loop else "-1"]
        plan.label = f"GIF · {w}px {fps} fps"
        plan.stage = "Building palette"
    elif o.format == "webp":
        # ffmpeg's own animated WebP encoder when the build has it, else Pillow.
        engine = "ffmpeg" if has_encoder("libwebp_anim") else "pillow"
        if engine == "pillow" and not _pillow_webp():
            raise ApiError(503, "no_webp", "Animated WebP isn't available (ffmpeg has no libwebp and Pillow has no WebP).")
        plan.kind = "webp"
        plan.args = ["-map", f"0:{m.v_index}", "-vf", f"fps={fps},scale={w}:-1:flags=lanczos", "-an"]
        plan.webp = {"fps": fps, "q": 80 if o.quality == "high" else 60, "loop": 0 if o.loop else 1,
                     "engine": engine}
        plan.label = f"WebP · {w}px {fps} fps"
        plan.stage = "Extracting frames"
    else:
        w = _even(w)
        plan.args = ["-map", f"0:{m.v_index}", "-vf", f"fps={fps},scale={w}:-2:flags=lanczos,format=yuv420p",
                     "-c:v", "libx264", "-crf", "23" if o.quality == "high" else "28", "-preset", "medium",
                     "-an", "-movflags", "+faststart", "-map_metadata", "-1"]
        plan.label = f"Looping MP4 · {w}px {fps} fps"
    return plan


def _pillow_webp() -> bool:
    try:
        from PIL import features
        return bool(features.check("webp"))  # Pillow ≥ 10 always has animation with WebP
    except Exception:
        return False


PLANNERS = {"convert": plan_convert, "compress": plan_compress, "trim": plan_trim,
            "audio": plan_audio, "gif": plan_gif}
