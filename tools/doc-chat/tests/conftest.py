"""Shared fixtures. Tests never talk to a real Ollama (except test_live_ollama, which only
reads its version/model list when it's already running): embeddings and chat are faked.
Data goes to a throwaway folder; the test server port is 47660."""
from __future__ import annotations

import hashlib
import math
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SESSION_TMP = Path(tempfile.mkdtemp(prefix="docchat-tests-"))
os.environ["WORKBENCH_DATA_DIR"] = str(SESSION_TMP / "data")
os.environ["PORT"] = "47660"
os.environ["DOC_CHAT_NO_OLLAMA"] = "1"
os.environ["OLLAMA_URL"] = "http://127.0.0.1:47679"     # nothing listens there

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

BASE = "http://127.0.0.1:47660"
SAMPLES = ROOT / "sample-docs"
DIM = 64


def fake_embed(texts: list[str], kind: str) -> list[list[float]]:
    """Bag of hashed words: similar texts get similar vectors."""
    out = []
    for t in texts:
        v = [0.0] * DIM
        for w in re.findall(r"\w+", t.lower()):
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % DIM] += 1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([x / n for x in v])
    return out


@pytest.fixture(scope="session", autouse=True)
def _fake_models():
    from app import ollama
    mp = pytest.MonkeyPatch()
    mp.setattr(ollama, "embed", fake_embed)
    yield
    mp.undo()


@pytest.fixture(scope="session")
def client():
    from app.main import app
    with TestClient(app, base_url=BASE) as c:
        yield c


def wait_synced(client, since: float, timeout: float = 30) -> dict:
    """Wait for a sync that finished after `since` (a time.time() value)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        s = client.get("/api/status").json()
        p = s["progress"]
        if p.get("state") == "error":
            raise AssertionError(p)
        if p.get("state") == "idle" and p.get("finished_at", 0) >= since:
            return s
        time.sleep(0.05)
    raise AssertionError("indexing didn't finish")


def post(client, path, body=None, expect=200):
    r = client.post(path, json=body if body is not None else {})
    assert r.status_code == expect, r.text
    return r.json()
