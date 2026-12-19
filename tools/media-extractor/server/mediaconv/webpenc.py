"""Animated WebP from PNG frames with Pillow (used when ffmpeg has no libwebp).

Runs as a child process so a cancel can kill it:

    python -m server.mediaconv.webpenc <frames dir> <output> <delay ms> <quality> <loop>

Frames are the folder's f_*.png files in name order. loop: 0 = forever, 1 = play once.
"""
from __future__ import annotations

import glob
import os
import sys


def encode(frames_dir: str, out: str, delay_ms: int, quality: int, loop: int) -> int:
    from PIL import Image

    paths = sorted(glob.glob(os.path.join(glob.escape(frames_dir), "f_*.png")))
    if not paths:
        print("No frames.", file=sys.stderr)
        return 1
    frames = [Image.open(p) for p in paths]
    try:
        with open(out, "xb") as fh:   # never replace a file
            frames[0].save(fh, format="WEBP", save_all=True, append_images=frames[1:],
                           duration=delay_ms, loop=loop, quality=quality, method=4,
                           lossless=False)
    finally:
        for f in frames:
            f.close()
    return 0


def main(argv: list[str]) -> int:
    if len(argv) != 5:
        print(__doc__, file=sys.stderr)
        return 2
    frames_dir, out, delay, quality, loop = argv
    return encode(frames_dir, out, int(delay), int(quality), int(loop))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
