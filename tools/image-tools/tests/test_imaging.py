"""The pipeline: formats, HEIC, resizing, compression, metadata, transparency, names."""
from __future__ import annotations

from PIL import Image

from app import imaging
from app.imaging import Options
from conftest import photo


def opts(**kw) -> Options:
    return Options.from_dict(kw)


def test_heic_to_jpg_and_back(folder):
    src = folder / "IMG_0001.HEIC"
    photo().save(src, "HEIF", quality=80)
    r = imaging.process(src, opts(format="jpg"))
    assert r.path.endswith("IMG_0001.jpg") and r.format == "jpg"
    with Image.open(r.path) as im:
        assert im.format == "JPEG" and im.size == (400, 300)
    r2 = imaging.process(folder / "IMG_0001.jpg", opts(format="heic"))
    with Image.open(r2.path) as im:
        assert im.format == "HEIF"


def test_never_overwrites(folder):
    src = folder / "a.jpg"
    photo().save(src, quality=95)
    before = src.read_bytes()
    r1 = imaging.process(src, opts(quality=50))
    r2 = imaging.process(src, opts(quality=50))
    assert src.read_bytes() == before
    assert r1.path.endswith("a (2).jpg") and r2.path.endswith("a (3).jpg")


def test_suffix_and_out_dir(folder):
    src = folder / "b.png"
    photo().save(src)
    out = folder / "out"
    out.mkdir()
    r = imaging.process(src, opts(format="webp", suffix="-small", out_dir=str(out)))
    assert r.path == str(out / "b-small.webp")


def test_resize_modes():
    o = lambda **k: opts(**k)  # noqa: E731
    assert imaging.resize_target(4000, 3000, o(resize="fit", width=1000, height=1000)) == (1000, 750)
    assert imaging.resize_target(400, 300, o(resize="fit", width=1000, height=1000)) is None     # no enlarging
    assert imaging.resize_target(400, 300, o(resize="fit", width=800, height=800, enlarge=True)) == (800, 600)
    assert imaging.resize_target(400, 300, o(resize="percent", percent=50)) == (200, 150)
    assert imaging.resize_target(400, 300, o(resize="width", width=200)) == (200, 150)
    assert imaging.resize_target(400, 300, o(resize="height", height=150)) == (200, 150)
    assert imaging.resize_target(400, 300, o(resize="fill", width=100, height=100)) == (100, 100)


def test_fill_crops_to_exact_size(folder):
    src = folder / "c.jpg"
    photo().save(src)
    r = imaging.process(src, opts(resize="fill", width=120, height=120))
    assert (r.width, r.height) == (120, 120)


def test_quality_and_target_size(folder):
    src = folder / "d.png"
    photo((1200, 900)).save(src)
    hi = imaging.process(src, opts(format="jpg", quality=95))
    lo = imaging.process(src, opts(format="jpg", quality=30))
    assert lo.size < hi.size
    t = imaging.process(src, opts(format="jpg", quality=95, target_kb=60))
    assert t.size <= 60 * 1024 and not t.notes
    impossible = imaging.process(src, opts(format="webp", target_kb=1))
    assert impossible.notes and "Couldn't get under" in impossible.notes[0]


def test_png_colours_make_it_smaller(folder):
    src = folder / "e.png"
    photo((800, 600)).save(src)
    full = imaging.process(src, opts(format="png"))
    small = imaging.process(src, opts(format="png", png_colors=64))
    assert small.size < full.size
    with Image.open(small.path) as im:
        assert im.mode == "P"


def test_orientation_applied_and_metadata(folder):
    src = folder / "f.jpg"
    exif = Image.Exif()
    exif[0x0112] = 6                       # rotate 90° on display
    exif[0x010F] = "TestCam"               # Make
    photo((400, 300)).save(src, exif=exif)
    assert imaging.probe(src)["width"] == 300
    kept = imaging.process(src, opts())
    assert (kept.width, kept.height) == (300, 400)
    with Image.open(kept.path) as im:
        ex = im.getexif()
        assert ex.get(0x010F) == "TestCam" and ex.get(0x0112) in (None, 1)
    stripped = imaging.process(src, opts(strip_metadata=True))
    with Image.open(stripped.path) as im:
        assert not im.getexif().get(0x010F)


def test_transparency_to_jpg_flattens(folder):
    src = folder / "g.png"
    im = Image.new("RGBA", (50, 50), (0, 0, 0, 0))
    im.paste((255, 0, 0, 255), (10, 10, 40, 40))
    im.save(src)
    r = imaging.process(src, opts(format="jpg", background="#00ff00"))
    with Image.open(r.path) as out:
        assert out.mode == "RGB" and out.getpixel((0, 0))[1] > 200
    r2 = imaging.process(src, opts(format="jpg"))          # no colour chosen: white
    with Image.open(r2.path) as out:
        assert min(out.getpixel((0, 0))) > 220


def fake_remover(im: Image.Image) -> Image.Image:
    """Stands in for the model: everything outside the middle half is background."""
    out = im.convert("RGBA")
    mask = Image.new("L", im.size, 0)
    w, h = im.size
    mask.paste(255, (w // 4, h // 4, w * 3 // 4, h * 3 // 4))
    out.putalpha(mask)
    return out


def test_remove_background_keeps_alpha(folder):
    src = folder / "h.jpg"
    photo().save(src)
    r = imaging.process(src, opts(remove_bg=True), fake_remover)
    assert r.format == "png" and r.notes                       # JPG can't hold transparency
    with Image.open(r.path) as im:
        assert im.mode == "RGBA" and im.getpixel((0, 0))[3] == 0 and im.getpixel((200, 150))[3] == 255
    w = imaging.process(src, opts(remove_bg=True, format="webp", trim=True), fake_remover)
    assert w.format == "webp" and w.width < 220 and w.height < 170
    c = imaging.process(src, opts(remove_bg=True, background="#ffffff", format="jpg"), fake_remover)
    assert c.format == "jpg"


def test_animated_gif_resized_keeps_frames(folder):
    src = folder / "anim.gif"
    frames = [Image.new("RGB", (100, 80), c) for c in ((255, 0, 0), (0, 255, 0), (0, 0, 255))]
    frames[0].save(src, save_all=True, append_images=frames[1:], duration=120, loop=0)
    r = imaging.process(src, opts(resize="percent", percent=50))
    with Image.open(r.path) as im:
        assert im.size == (50, 40) and im.n_frames == 3
    first = imaging.process(src, opts(format="jpg"))
    assert "first frame" in first.notes[0]


def test_odd_modes(folder):
    cmyk = folder / "cmyk.jpg"
    Image.new("CMYK", (40, 30), (0, 100, 100, 0)).save(cmyk)
    assert imaging.process(cmyk, opts(format="png")).format == "png"
    deep = folder / "deep.png"
    Image.new("I;16", (40, 30), 40000).save(deep)
    for fmt in ("jpg", "webp", "png"):
        assert imaging.process(deep, opts(format=fmt)).width == 40


def test_bad_input(folder):
    bad = folder / "not.jpg"
    bad.write_text("hello")
    try:
        imaging.process(bad, opts())
        raise AssertionError("should fail")
    except imaging.ImageError as e:
        assert "Couldn't process" in str(e)


def test_validation():
    import pytest
    for bad in ({"format": "exe"}, {"resize": "fit"}, {"suffix": "a/b"}, {"background": "red"},
                {"resize": "percent", "percent": 0}, {"png_colors": 7}):
        with pytest.raises(ValueError):
            Options.from_dict(bad)
