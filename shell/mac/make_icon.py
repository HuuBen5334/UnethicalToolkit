"""Draw the Workbench icon (1024x1024 PNG): a graphite tile holding a grid of
tool slots: documents (blue), media (purple), more (amber) and an open slot.
Usage: python make_icon.py OUT.png   (needs Pillow)"""
import sys

from PIL import Image, ImageDraw, ImageFilter

SS = 2
N = 1024 * SS
s = lambda v: int(v * SS)  # noqa: E731


def gradient(top, bottom):
    g = Image.new("RGBA", (1, 256))
    for y in range(256):
        t = y / 255
        g.putpixel((0, y), tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)) + (255,))
    return g.resize((N, N))


def mask(fn):
    m = Image.new("L", (N, N), 0)
    fn(ImageDraw.Draw(m))
    return m


def shadow(m, dy, blur, alpha):
    sh = Image.new("RGBA", (N, N), (0, 0, 0, 0))
    sh.putalpha(m.point(lambda v: v * alpha // 255))
    sh = sh.transform((N, N), Image.AFFINE, (1, 0, 0, 0, 1, -s(dy)))
    return sh.filter(ImageFilter.GaussianBlur(s(blur)))


img = Image.new("RGBA", (N, N), (0, 0, 0, 0))
tile = mask(lambda d: d.rounded_rectangle((s(100), s(100), s(924), s(924)), s(185), fill=255))
img.alpha_composite(shadow(tile, 12, 18, 90))
img.paste(gradient((72, 78, 92), (34, 37, 46)), (0, 0), tile)
hl = Image.new("RGBA", (N, N), (0, 0, 0, 0))
ImageDraw.Draw(hl).ellipse((s(40), s(-280), s(984), s(500)), fill=(255, 255, 255, 30))
hl.putalpha(Image.composite(hl.getchannel("A"), Image.new("L", (N, N), 0), tile))
img.alpha_composite(hl.filter(ImageFilter.GaussianBlur(s(30))))

# 2x2 grid of slots.
size, gap, x0, y0 = 300, 44, 190, 190
cells = [(x0, y0), (x0 + size + gap, y0), (x0, y0 + size + gap), (x0 + size + gap, y0 + size + gap)]
colors = [((96, 150, 255), (52, 96, 230)), ((178, 110, 255), (130, 64, 220)), ((255, 196, 72), (245, 150, 40))]
W = (255, 255, 255, 255)

for i, (cx, cy) in enumerate(cells[:3]):
    box = (s(cx), s(cy), s(cx + size), s(cy + size))
    m = mask(lambda d, b=box: d.rounded_rectangle(b, s(64), fill=255))
    img.alpha_composite(shadow(m, 8, 12, 110))
    img.paste(gradient(*colors[i]), (0, 0), m)

d = ImageDraw.Draw(img)
# Documents: text lines.
cx, cy = cells[0]
for j, w in enumerate([170, 200, 140]):
    y = cy + 92 + j * 50
    d.rounded_rectangle((s(cx + 50), s(y), s(cx + 50 + w), s(y + 26)), s(13), fill=W)
# Media: play triangle.
cx, cy = cells[1]
mx, my = cx + size / 2 + 12, cy + size / 2
d.polygon([(s(mx - 55), s(my - 80)), (s(mx - 55), s(my + 80)), (s(mx + 85), s(my))], fill=W)
# More tools: three dots.
cx, cy = cells[2]
for j in range(3):
    px, py, r = cx + 80 + j * 70, cy + size / 2, 24
    d.ellipse((s(px - r), s(py - r), s(px + r), s(py + r)), fill=W)
# Open slot: dashed outline with a plus.
cx, cy = cells[3]
slot = (255, 255, 255, 120)
inset, dash = 8, 34
x1, y1, x2, y2 = cx + inset, cy + inset, cx + size - inset, cy + size - inset
for x in range(int(x1 + 60), int(x2 - 60), dash * 2):
    for yy in (y1, y2):
        d.line((s(x), s(yy), s(min(x + dash, x2 - 60)), s(yy)), fill=slot, width=s(10))
for y in range(int(y1 + 60), int(y2 - 60), dash * 2):
    for xx in (x1, x2):
        d.line((s(xx), s(y), s(xx), s(min(y + dash, y2 - 60))), fill=slot, width=s(10))
for (ax, ay, a0) in [(x1, y1, 180), (x2 - 120, y1, 270), (x1, y2 - 120, 90), (x2 - 120, y2 - 120, 0)]:
    d.arc((s(ax), s(ay), s(ax + 120), s(ay + 120)), a0, a0 + 90, fill=slot, width=s(10))
px, py = cx + size / 2, cy + size / 2
d.rounded_rectangle((s(px - 60), s(py - 11), s(px + 60), s(py + 11)), s(11), fill=slot)
d.rounded_rectangle((s(px - 11), s(py - 60), s(px + 11), s(py + 60)), s(11), fill=slot)

img.resize((1024, 1024), Image.LANCZOS).save(sys.argv[1] if len(sys.argv) > 1 else "workbench.png")
