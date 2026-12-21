"""Shared fixtures. Test images are generated here with Pillow; no binary fixtures."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pytest  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

PORT = 47669
BASE = f"http://127.0.0.1:{PORT}"


def photo(size=(400, 300), color=(200, 60, 40)) -> Image.Image:
    """A noisy-ish picture (so JPEG quality makes a size difference) with a subject."""
    im = Image.linear_gradient("L").resize(size).convert("RGB")
    d = ImageDraw.Draw(im)
    for i in range(0, size[0], 7):
        d.line([(i, 0), (size[0] - i, size[1])], fill=(i % 255, (i * 3) % 255, (i * 7) % 255))
    d.ellipse([size[0] // 4, size[1] // 4, size[0] * 3 // 4, size[1] * 3 // 4], fill=color)
    return im


@pytest.fixture
def folder(tmp_path) -> Path:
    return tmp_path


@pytest.fixture(scope="session")
def client(tmp_path_factory):
    from fastapi.testclient import TestClient

    from app.main import create_app

    app = create_app(PORT, tmp_path_factory.mktemp("data"))
    with TestClient(app, base_url=BASE) as c:
        yield c
