"""Stripped metadata is really gone; parallel jobs never share or overwrite a file."""
from __future__ import annotations

import errno
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image, ImageCms, PngImagePlugin, TiffImagePlugin

from app import imaging
from app.imaging import Options
from conftest import photo

EXIF, GPS, XMP, IPTC, COMMENT = "ExifMark71", "GpsMark72", "XmpMark73", "IptcMark74", "CommentMark75"
MARKS = (EXIF, GPS, XMP, IPTC, COMMENT)
XMP_DOC = f'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF>{XMP}</rdf:RDF></x:xmpmeta>'.encode()
IIM = b"\x1c\x02\x78" + len(IPTC).to_bytes(2, "big") + IPTC.encode()          # IPTC caption
IRB = b"8BIM\x04\x04\0\0" + len(IIM).to_bytes(4, "big") + IIM + b"\0" * (len(IIM) % 2)
ICC = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()

INPUTS = {"jpg": (EXIF, GPS, XMP, IPTC, COMMENT), "png": MARKS, "webp": (EXIF, GPS, XMP), "tiff": MARKS,
          "gif": (COMMENT,)}
if imaging.HEIC:
    INPUTS["heic"] = (EXIF, GPS, XMP)
if imaging.AVIF:
    INPUTS["avif"] = (EXIF, GPS, XMP)
ANIMATED = ("png", "webp", "gif")


def tagged(path, fmt, orientation=1, frames=1):
    """A 60×40 image carrying a marker in every metadata block its format has."""
    ims = [photo((60, 40), (80 * i, 200, 40)) for i in range(frames)]
    exif = Image.Exif()
    exif[0x0112] = orientation
    exif[0x010F] = EXIF
    exif.get_ifd(0x8825)[29] = GPS                    # GPSDateStamp
    kw = {"exif": exif, "icc_profile": ICC}
    if fmt == "gif":
        kw = {"comment": COMMENT.encode()}
    elif fmt == "jpg":
        kw.update(xmp=XMP_DOC, comment=COMMENT.encode())
    elif fmt == "png":
        info = PngImagePlugin.PngInfo()
        info.add_itxt("XML:com.adobe.xmp", XMP_DOC.decode())
        info.add_text("Comment", COMMENT)
        info.add_text("Raw profile type iptc", IPTC)
        kw["pnginfo"] = info
    elif fmt == "tiff":
        tags = TiffImagePlugin.ImageFileDirectory_v2()
        tags[0x0112], tags[0x010F], tags[0x010E] = orientation, EXIF, COMMENT
        tags[0x8825] = {29: GPS}
        for tag, data in ((700, XMP_DOC), (33723, IIM), (34377, IRB)):
            tags[tag] = data
            tags.tagtype[tag] = 1
        kw = {"tiffinfo": tags, "icc_profile": ICC}
    else:
        kw["xmp"] = XMP_DOC
    if frames > 1:
        kw.update(save_all=True, append_images=ims[1:], duration=120, loop=0)
    ims[0].save(path, imaging.FORMATS[fmt][0], **kw)
    if fmt == "jpg":
        raw, seg = path.read_bytes(), b"Photoshop 3.0\0" + IRB
        path.write_bytes(raw[:2] + b"\xff\xed" + (len(seg) + 2).to_bytes(2, "big") + seg + raw[2:])
    raw = path.read_bytes()
    assert all(m.encode() in raw for m in INPUTS[fmt])
    return path


def leaks(path) -> list[str]:
    raw = path.read_bytes()
    found = [m for m in MARKS if m.encode() in raw or m.encode("utf-16-le") in raw]
    with Image.open(path) as im:
        for i in range(getattr(im, "n_frames", 1)):
            im.seek(i)
            exif = im.getexif()
            found += [f"exif {t}" for t in (0x010E, 0x010F) if t in exif]
            found += ["gps"] if exif.get_ifd(0x8825) else []
            found += [k for k in ("xmp", "XML:com.adobe.xmp", "comment", "photoshop") if im.info.get(k)]
            found += [m for m in MARKS if m in repr(im.info) + repr(getattr(im, "text", ""))]
    return found


@pytest.mark.parametrize("orientation", (1, 6))
@pytest.mark.parametrize("out", imaging.FORMATS)
@pytest.mark.parametrize("src", INPUTS)
def test_strip_removes_all_metadata(folder, src, out, orientation):
    path = tagged(folder / f"in.{src}", src, orientation)
    r = imaging.process(path, Options.from_dict({"format": out, "strip_metadata": True, "suffix": "-out"}))
    dest = folder / f"in-out.{imaging.FORMATS[out][1]}"
    assert r.path == str(dest) and leaks(dest) == []
    turned = orientation == 6 and src not in ("gif", "heic")      # HEIC readers ignore the EXIF orientation
    with Image.open(dest) as im:
        assert im.size == ((40, 60) if turned else (60, 40))
        if src != "gif" and out not in ("gif", "bmp"):
            assert im.info.get("icc_profile") == ICC


@pytest.mark.parametrize("out", ANIMATED)
@pytest.mark.parametrize("src", ANIMATED)
def test_strip_animated(folder, src, out):
    path = tagged(folder / f"in.{src}", src, frames=3)
    r = imaging.process(path, Options.from_dict({"format": out, "strip_metadata": True, "suffix": "-out"}))
    dest = folder / f"in-out.{out}"
    assert r.path == str(dest) and leaks(dest) == []
    with Image.open(dest) as im:
        im.load()
        assert im.n_frames == 3 and im.info["duration"] == 120 and im.info.get("loop") == 0


@pytest.mark.parametrize("src", ("jpg", "tiff"))
@pytest.mark.parametrize("out", ("jpg", "png", "webp", "tiff"))
def test_kept_metadata_is_complete(folder, src, out):
    exif = Image.Exif()
    exif[0x010F] = EXIF
    exif.get_ifd(0x8769)[0x9003] = "2026:01:02 03:04:05"            # DateTimeOriginal
    exif.get_ifd(0x8825).update({1: "N", 2: (51.0, 30.0, 1.5), 29: GPS})
    path = folder / f"in.{src}"
    photo((60, 40)).save(path, exif=exif.tobytes())
    r = imaging.process(path, Options.from_dict({"format": out, "strip_metadata": False, "suffix": "-out",
                                                 "resize": "percent", "percent": 50}))
    with Image.open(r.path) as im:
        im.load()
        got = im.getexif()
        assert im.size == (r.width, r.height)
        assert out == "tiff" or not {0x0100, 0x0111, 0x0117} & set(got)      # the source's pixel layout
        assert got[0x010F] == EXIF and got.get_ifd(0x8769)[0x9003] == "2026:01:02 03:04:05"
        assert got.get_ifd(0x8825)[2] == (51.0, 30.0, 1.5) and got.get_ifd(0x8825)[29] == GPS


def test_plain_tiff_stays_compressed(folder):
    path = folder / "in.png"
    photo((60, 40)).save(path)
    r = imaging.process(path, Options.from_dict({"format": "tiff", "strip_metadata": False}))
    with Image.open(r.path) as im:
        assert im.info["compression"] == "tiff_lzw"


def no_links(*_a, **_k):
    raise OSError(errno.ENOTSUP, "no hard links here")


@pytest.mark.parametrize("links", (True, False))
def test_same_names_in_parallel(folder, monkeypatch, links):
    if not links:
        monkeypatch.setattr(os, "link", no_links)
    pairs, out = 80, folder / "out"
    barrier = threading.Barrier(2, timeout=30)
    for side in "ab":
        (folder / side).mkdir()
    jobs = {}
    for i in range(pairs):
        for n, side in enumerate("ab"):
            color = (i, 255 * n, 90)
            path = folder / side / f"{i}.png"
            Image.new("RGB", (32, 32), color).save(path)
            jobs[side, i] = path, color

    def run(side):
        done = []
        for i in range(pairs):
            path, color = jobs[side, i]
            barrier.wait()
            try:
                done.append((imaging.process(path, Options(format="png", out_dir=str(out))).path, color))
            except imaging.ImageError as e:
                done.append((str(e), color))
        return done

    with ThreadPoolExecutor(2) as pool:
        results = [r for side in pool.map(run, "ab") for r in side]
    wrong = []
    for path, color in results:
        try:
            with Image.open(path) as im:
                if im.getpixel((5, 5)) != color:
                    wrong.append(f"{path}: another job's image")
        except OSError as e:
            wrong.append(f"{path}: {e}")
    assert not wrong, f"{len(wrong)} of {len(results)} wrong, e.g. {wrong[:3]}"
    assert {p.name for p in out.iterdir()} == {f"{i}{n}.png" for i in range(pairs) for n in ("", " (2)")}


def test_no_links_keeps_existing_files(folder, monkeypatch):
    monkeypatch.setattr(os, "link", no_links)
    src = folder / "a.png"
    photo().save(src)
    before = src.read_bytes()
    (folder / "a (2).png").write_bytes(b"mine")
    r = imaging.process(src, Options())
    assert r.path == str(folder / "a (3).png")
    assert src.read_bytes() == before and (folder / "a (2).png").read_bytes() == b"mine"
    assert len(list(folder.iterdir())) == 3


@pytest.mark.parametrize("fail_on", (".part", ".png"))
def test_failed_write_leaves_nothing(folder, monkeypatch, fail_on):
    src = folder / "a.png"
    photo().save(src)

    def full_disk(path, mode):
        f = open(path, mode)
        if path.suffix == fail_on:
            real = f.write

            class Full:
                def __enter__(self):
                    return self

                def __exit__(self, *_a):
                    f.close()

                def write(self, data):
                    real(data[:10])
                    raise OSError(errno.ENOSPC, "No space left on device")
            return Full()
        return f

    monkeypatch.setattr(os, "link", no_links)
    monkeypatch.setattr(imaging, "open", full_disk, raising=False)
    with pytest.raises(imaging.ImageError, match="No space left"):
        imaging.process(src, Options(out_dir=str(folder / "out")))
    assert list((folder / "out").iterdir()) == []
