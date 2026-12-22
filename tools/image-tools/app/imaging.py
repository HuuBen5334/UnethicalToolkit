"""The image pipeline: open (HEIC too) → remove background → trim → resize → encode
(format, quality or a target size, PNG colours, metadata) → a file that never
overwrites an existing one. Pure functions over Pillow; no web code here."""
from __future__ import annotations

import io
import itertools
import os
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

from PIL import Image, ImageOps, ImageSequence, features

try:
    import pillow_heif

    pillow_heif.register_heif_opener()
    HEIC = True
except Exception:  # pragma: no cover - wheel missing on an odd platform
    HEIC = False

Image.MAX_IMAGE_PIXELS = 250_000_000      # big panoramas yes, decompression bombs no

AVIF = bool(features.check("avif")) if hasattr(features, "check") else False

# Extensions we read. Pillow sniffs the real format from the bytes.
READ_EXT = {"jpg", "jpeg", "jpe", "jfif", "png", "webp", "gif", "bmp", "tif", "tiff", "ico"}
if HEIC:
    READ_EXT |= {"heic", "heif", "hif"}
if AVIF:
    READ_EXT |= {"avif"}

# Output formats: id → (Pillow format, extension, lossy, alpha, animation)
FORMATS: dict[str, tuple[str, str, bool, bool, bool]] = {
    "jpg": ("JPEG", "jpg", True, False, False),
    "png": ("PNG", "png", False, True, True),
    "webp": ("WEBP", "webp", True, True, True),
    "gif": ("GIF", "gif", False, True, True),
    "tiff": ("TIFF", "tiff", False, True, False),
    "bmp": ("BMP", "bmp", False, False, False),
}
if HEIC:
    FORMATS["heic"] = ("HEIF", "heic", True, True, False)
if AVIF:
    FORMATS["avif"] = ("AVIF", "avif", True, True, False)

# Pillow's name for what it opened → our format id ("same as original").
SAME = {"JPEG": "jpg", "MPO": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif", "TIFF": "tiff",
        "BMP": "bmp", "HEIF": "heic", "AVIF": "avif", "ICO": "png"}

MAX_SIDE = 20000

# Description, maker, model, software, date, artist, copyright.
TIFF_EXIF = {0x010E, 0x010F, 0x0110, 0x0131, 0x0132, 0x013B, 0x8298}
# What survives strip_metadata: only what the pixels, colours and animation need.
KEEP_INFO = {"transparency", "background", "icc_profile", "nclx_profile", "content_light_level",
             "mastering_display_colour_volume", "ambient_viewing_environment", "nominal_diffuse_white_luminance",
             "pixel_aspect_ratio", "bit_depth", "duration", "loop", "disposal", "blend", "default_image"}


class ImageError(Exception):
    """A problem with one file, shown next to it."""


@dataclass
class Options:
    remove_bg: bool = False
    background: str = "transparent"       # "transparent" or "#rrggbb"
    trim: bool = False                     # crop to the subject after removing the background
    resize: str = "none"                   # none | fit | fill | percent | width | height
    width: int = 0
    height: int = 0
    percent: float = 100
    enlarge: bool = False                  # let fit/width/height make small images bigger
    format: str = "same"
    quality: int = 82
    target_kb: int = 0                     # lossy formats: largest quality that fits
    png_colors: int = 0                    # 0 = all; 256/128/64 = palette (much smaller)
    strip_metadata: bool = False
    out_dir: str = ""                      # "" = next to the original
    suffix: str = ""

    @classmethod
    def from_dict(cls, d: dict) -> "Options":
        o = cls()
        for k in o.__dataclass_fields__:
            if k in d and d[k] is not None:
                setattr(o, k, d[k])
        o.remove_bg, o.trim, o.enlarge, o.strip_metadata = map(bool, (o.remove_bg, o.trim, o.enlarge, o.strip_metadata))
        o.width, o.height, o.target_kb, o.png_colors = (int(o.width or 0), int(o.height or 0),
                                                        int(o.target_kb or 0), int(o.png_colors or 0))
        o.quality = max(1, min(100, int(o.quality or 82)))
        o.percent = float(o.percent)
        o.format = str(o.format or "same").lower()
        o.background = str(o.background or "transparent")
        o.suffix = str(o.suffix or "")
        o.out_dir = str(o.out_dir or "")
        o.validate()
        return o

    def validate(self) -> None:
        if self.format != "same" and self.format not in FORMATS:
            raise ValueError(f"Unknown format: {self.format}")
        if self.resize not in ("none", "fit", "fill", "percent", "width", "height"):
            raise ValueError(f"Unknown resize mode: {self.resize}")
        if self.resize in ("fit", "fill") and (self.width < 1 or self.height < 1):
            raise ValueError("Enter a width and a height.")
        if self.resize == "width" and self.width < 1:
            raise ValueError("Enter a width.")
        if self.resize == "height" and self.height < 1:
            raise ValueError("Enter a height.")
        if max(self.width, self.height) > MAX_SIDE:
            raise ValueError(f"Sizes are limited to {MAX_SIDE} pixels.")
        if self.resize == "percent" and not (1 <= self.percent <= 1000):
            raise ValueError("Percent must be between 1 and 1000.")
        if self.background != "transparent" and not re.fullmatch(r"#[0-9a-fA-F]{6}", self.background):
            raise ValueError("Background must be transparent or a #rrggbb colour.")
        if self.png_colors not in (0, 256, 128, 64, 32, 16):
            raise ValueError("PNG colours must be 0, 256, 128, 64, 32 or 16.")
        if self.target_kb < 0 or self.target_kb > 1_000_000:
            raise ValueError("Target size is out of range.")
        if re.search(r'[\\/:*?"<>|\x00-\x1f]', self.suffix) or len(self.suffix) > 60:
            raise ValueError("The name suffix can't contain \\ / : * ? \" < > |")


@dataclass
class Result:
    path: str
    width: int
    height: int
    size: int
    format: str
    notes: list[str] = field(default_factory=list)


# ---- reading --------------------------------------------------------------------------------

def is_image_path(p: Path) -> bool:
    return p.suffix.lower().lstrip(".") in READ_EXT


def probe(path: Path) -> dict:
    """Size, format and frame count without decoding the pixels."""
    try:
        with Image.open(path) as im:
            w, h = im.size
            if _rotated(im):
                w, h = h, w
            return {"width": w, "height": h, "format": SAME.get(im.format or "", (im.format or "").lower()),
                    "frames": getattr(im, "n_frames", 1), "mode": im.mode}
    except Image.DecompressionBombError:
        raise ImageError("This image is too large (over 250 megapixels).")
    except (OSError, ValueError, SyntaxError) as e:
        raise ImageError("Not an image, or a format this tool can't read.")


def _rotated(im: Image.Image) -> bool:
    try:
        return im.getexif().get(0x0112) in (5, 6, 7, 8)
    except Exception:
        return False


def thumbnail(path: Path, size: int) -> bytes:
    """A small preview: PNG when it has transparency, else JPEG."""
    with Image.open(path) as im:
        im.draft("RGB", (size * 2, size * 2))          # fast JPEG decode at reduced size
        im = ImageOps.exif_transpose(im)
        im.thumbnail((size, size), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        if _has_alpha(im):
            im.convert("RGBA").save(buf, "PNG", optimize=False)
        else:
            im.convert("RGB").save(buf, "JPEG", quality=82)
        return buf.getvalue()


def _has_alpha(im: Image.Image) -> bool:
    return im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info)


# ---- processing -----------------------------------------------------------------------------

def resize_target(w: int, h: int, o: Options) -> tuple[int, int] | None:
    """The new size for a w×h image, or None to leave it."""
    if o.resize == "none":
        return None
    if o.resize == "percent":
        s = o.percent / 100
    elif o.resize == "fill":
        return (o.width, o.height)
    elif o.resize == "fit":
        s = min(o.width / w, o.height / h)
    elif o.resize == "width":
        s = o.width / w
    else:
        s = o.height / h
    if o.resize != "percent" and s > 1 and not o.enlarge:
        return None
    nw, nh = max(1, round(w * s)), max(1, round(h * s))
    if max(nw, nh) > MAX_SIDE:
        raise ImageError(f"The result would be over {MAX_SIDE} pixels wide or tall.")
    return None if (nw, nh) == (w, h) else (nw, nh)


def _resize(im: Image.Image, o: Options) -> Image.Image:
    t = resize_target(im.width, im.height, o)
    if t is None:
        return im
    if im.mode in ("P", "1"):
        im = im.convert("RGBA" if _has_alpha(im) else "RGB")
    if o.resize == "fill":
        return ImageOps.fit(im, t, Image.Resampling.LANCZOS)
    return im.resize(t, Image.Resampling.LANCZOS, reducing_gap=3.0)


def _hex(c: str) -> tuple[int, int, int]:
    return int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)


def _flatten(im: Image.Image, color: str) -> Image.Image:
    """RGB, with any transparency put on `color` (white when none is given)."""
    if _has_alpha(im):
        rgba = im.convert("RGBA")
        bg = Image.new("RGB", rgba.size, _hex(color) if color.startswith("#") else (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    if im.mode == "CMYK":
        return im.convert("RGB")
    im = _to_8bit(im)
    return im if im.mode in ("RGB", "L") else im.convert("RGB")


def _to_8bit(im: Image.Image) -> Image.Image:
    """16/32-bit greyscale → 8-bit L (Pillow can't convert those straight to RGB)."""
    if im.mode.startswith("I;16") or im.mode in ("I", "F"):
        im = im.convert("I") if im.mode.startswith("I;16") else im
        return im.point(lambda v: v * (1 / 256)).convert("L") if im.mode == "I" else im.convert("L")
    return im


def _out_format(src_format: str, o: Options, has_alpha: bool, notes: list[str]) -> str:
    fmt = o.format if o.format != "same" else (src_format if src_format in FORMATS else "png")
    if has_alpha and not FORMATS[fmt][3]:
        if o.format == "same" or o.remove_bg:
            notes.append(f"Saved as PNG to keep the transparency ({fmt.upper()} has none).")
            return "png"
    return fmt


def _strip(im: Image.Image) -> Image.Image:
    """A copy without EXIF, GPS, XMP, IPTC or comments; encoders read them from the image itself."""
    out = im.copy()                        # a copy also drops the EXIF Pillow caches on the image
    out.info = {k: v for k, v in im.info.items() if k in KEEP_INFO}
    return out


def _exif(src: Image.Image, im: Image.Image) -> Image.Exif:
    """EXIF to keep. A TIFF's is in its own directory, among tags about its pixels, and copies lose it."""
    if src.format != "TIFF":
        return im.getexif()                 # exif_transpose already cleared the orientation
    src.seek(0)
    full, out = src.getexif(), Image.Exif()
    for tag in TIFF_EXIF & set(full):
        out[tag] = full[tag]
    for ifd in (0x8769, 0x8825):
        if values := full.get_ifd(ifd):
            out[ifd] = dict(values)
    return out


def _metadata(src: Image.Image, im: Image.Image, o: Options, fmt: str) -> dict:
    """Keyword arguments for save(): colour profile always; EXIF unless stripped."""
    kw: dict = {}
    icc = src.info.get("icc_profile")
    if icc and fmt not in ("gif", "bmp"):
        kw["icc_profile"] = icc
    if not o.strip_metadata and fmt in ("jpg", "png", "webp", "tiff", "heic", "avif"):
        try:
            exif = _exif(src, im)
            if len(exif):
                kw["exif"] = exif.tobytes()
                if fmt == "tiff" and {0x8769, 0x8825} & set(exif):
                    kw["compression"] = "raw"    # libtiff can't write the camera and GPS blocks
        except Exception:
            pass
    return kw


def _encode(im: Image.Image, fmt: str, o: Options, meta: dict, quality: int, frames=None) -> bytes:
    pil, _, lossy, alpha, _ = FORMATS[fmt]
    if not alpha:
        im = _flatten(im, o.background)
    elif im.mode not in ("RGB", "RGBA", "L", "LA", "P"):
        im = _to_8bit(im)
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGBA" if _has_alpha(im) else "RGB")
    kw = dict(meta)
    if fmt == "jpg":
        kw.update(quality=quality, optimize=True, progressive=True, subsampling="4:2:0" if quality < 90 else "4:4:4")
    elif fmt == "webp":
        kw.update(quality=quality, method=5)
    elif fmt in ("heic", "avif"):
        kw.update(quality=quality)
    elif fmt == "png":
        kw.update(optimize=True)
        if o.png_colors and im.mode != "P":
            im = _quantize(im, o.png_colors)
    elif fmt == "gif":
        if im.mode not in ("P", "L"):
            im = _quantize(im, o.png_colors or 256)
    elif fmt == "tiff":
        kw.setdefault("compression", "tiff_lzw")
    buf = io.BytesIO()
    if frames:
        rest = [_frame_for(f, fmt, o) for f in frames[1:]]
        kw.update(save_all=True, append_images=rest)
    im.save(buf, pil, **kw)
    return buf.getvalue()


def _frame_for(f: Image.Image, fmt: str, o: Options) -> Image.Image:
    if fmt == "gif" and f.mode not in ("P", "L"):
        return _quantize(f, o.png_colors or 256)
    return f


def _quantize(im: Image.Image, colors: int) -> Image.Image:
    if _has_alpha(im):
        return im.convert("RGBA").quantize(colors, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.FLOYDSTEINBERG)
    return im.convert("RGB").quantize(colors, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.FLOYDSTEINBERG)


def _encode_sized(im, fmt, o, meta, notes, frames=None) -> bytes:
    """Encode; with a target size (lossy formats), the highest quality that fits."""
    lossy = FORMATS[fmt][2]
    if not (o.target_kb and lossy):
        if o.target_kb and not lossy:
            notes.append(f"Target size applies to JPG, WebP, HEIC and AVIF, not {fmt.upper()}.")
        return _encode(im, fmt, o, meta, o.quality, frames)
    limit = o.target_kb * 1024
    lo, hi, best = 5, min(o.quality, 95), None
    while lo <= hi:                        # binary search on quality, ~6 encodes
        q = (lo + hi) // 2
        data = _encode(im, fmt, o, meta, q, frames)
        if len(data) <= limit:
            best, lo = data, q + 1
        else:
            hi = q - 1
    if best is None:
        best = _encode(im, fmt, o, meta, 5, frames)
        notes.append(f"Couldn't get under {o.target_kb} KB at this size: smallest is {len(best) // 1024} KB. "
                     "Resize it smaller too.")
    return best


def output_paths(src: Path, fmt: str, o: Options) -> Iterator[Path]:
    """The name for the result, then "name (2)", "name (3)"…"""
    folder = Path(o.out_dir).expanduser() if o.out_dir else src.parent
    stem = src.stem + o.suffix
    ext = FORMATS[fmt][1]
    if src.suffix.lower() in (".jpeg", ".jpe") and fmt == "jpg":
        ext = src.suffix.lstrip(".").lower()
    yield folder / f"{stem}.{ext}"
    for n in itertools.count(2):
        yield folder / f"{stem} ({n}).{ext}"


def _write_new(p: Path, data: bytes) -> None:
    """Create p with data; FileExistsError if it's there, nothing left behind on failure."""
    f = open(p, "xb")
    try:
        with f:
            f.write(data)
    except BaseException:
        p.unlink(missing_ok=True)
        raise


def _save_new(paths: Iterator[Path], data: bytes) -> Path:
    """Write data to the first free name. Never overwrites, the original least of all."""
    dest = next(paths)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{uuid.uuid4().hex}.part")
    _write_new(tmp, data)
    try:
        while True:
            try:
                try:
                    os.link(tmp, dest)         # atomic "create only if missing"
                except FileExistsError:
                    raise
                except (OSError, NotImplementedError):
                    _write_new(dest, data)     # no hard links on this drive
                return dest
            except FileExistsError:
                dest = next(paths)
    finally:
        tmp.unlink(missing_ok=True)


def process(src: Path, o: Options, remove_bg: Callable[[Image.Image], Image.Image] | None = None) -> Result:
    """Run the whole pipeline on one file and write the result. Raises ImageError."""
    notes: list[str] = []
    try:
        with Image.open(src) as opened:
            opened.load()
            src_format = SAME.get(opened.format or "", "png")
            n_frames = getattr(opened, "n_frames", 1)
            frames = None
            if n_frames > 1 and not o.remove_bg and (o.format == "same" and src_format in ("gif", "webp", "png")
                                                     or o.format in ("gif", "webp", "png")):
                frames = [_resize(ImageOps.exif_transpose(f.copy()), o) for f in ImageSequence.Iterator(opened)]
                im = frames[0]
            else:
                if n_frames > 1:
                    notes.append("Animated image: used the first frame.")
                im = ImageOps.exif_transpose(opened.copy())
            src_info = opened
            if o.remove_bg:
                if remove_bg is None:
                    raise ImageError("Background removal isn't ready.")
                im = remove_bg(im)
                if o.trim:
                    box = im.getchannel("A").point(lambda a: 255 if a > 8 else 0).getbbox()
                    if box:
                        pad = max(2, round(max(im.size) * 0.01))
                        box = (max(0, box[0] - pad), max(0, box[1] - pad),
                               min(im.width, box[2] + pad), min(im.height, box[3] + pad))
                        im = im.crop(box)
                    else:
                        notes.append("No subject found: the image is fully transparent.")
                if o.background != "transparent":
                    im = _flatten(im, o.background)
            if frames is None:
                im = _resize(im, o)
            fmt = _out_format(src_format, o, _has_alpha(im), notes)
            meta = _metadata(src_info, im, o, fmt)
            if o.strip_metadata:
                im = _strip(im)
                frames = frames and [im, *map(_strip, frames[1:])]
            if frames and not FORMATS[fmt][4]:
                frames = None
                notes.append("Animated image: used the first frame.")
            if frames:
                meta.update(duration=src_info.info.get("duration", 100), loop=src_info.info.get("loop", 0))
            data = _encode_sized(im, fmt, o, meta, notes, frames)
    except ImageError:
        raise
    except Image.DecompressionBombError:
        raise ImageError("This image is too large (over 250 megapixels).")
    except FileNotFoundError:
        raise ImageError("The file is gone (moved or deleted).")
    except PermissionError:
        raise ImageError("Permission denied reading the file.")
    except (OSError, ValueError, SyntaxError) as e:
        raise ImageError(f"Couldn't process this image: {e}")

    try:
        dest = _save_new(output_paths(src, fmt, o), data)
    except PermissionError:
        raise ImageError(f"Can't write to {o.out_dir or src.parent}: permission denied.")
    except OSError as e:
        raise ImageError(f"Couldn't save the result: {e.strerror or e}")
    return Result(str(dest), im.width, im.height, len(data), fmt, notes)
