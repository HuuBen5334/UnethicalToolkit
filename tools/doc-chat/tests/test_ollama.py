"""Finding, starting, stopping Ollama and pulling models, against a fake Ollama server."""
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

from app import ollama, sysutil



def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


FAKE_PORT = _free_port()       # a fake Ollama; never the real one on 11434
FAKE = r'''
import json, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

models = set(sys.argv[2].split(",")) - {""}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, body, ctype="application/json"):
        self.send_response(200); self.send_header("Content-Type", ctype); self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        if self.path == "/api/version": self._send(b'{"version":"0.0.0-test"}')
        elif self.path == "/api/tags": self._send(json.dumps({"models": [{"name": m} for m in sorted(models)]}).encode())
        else: self.send_error(404)
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path == "/api/pull":
            lines = [{"status": "pulling manifest"},
                     {"status": "pulling abc", "digest": "abc", "total": 1000, "completed": 500},
                     {"status": "pulling abc", "digest": "abc", "total": 1000, "completed": 1000},
                     {"status": "success"}]
            self._send(b"".join(json.dumps(l).encode() + b"\n" for l in lines), "application/x-ndjson")
            models.add(body["model"] + ("" if ":" in body["model"] else ":latest"))
        else: self.send_error(404)

ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
'''


@pytest.fixture
def fake_client(monkeypatch):
    c = httpx.Client(base_url=f"http://127.0.0.1:{FAKE_PORT}", timeout=httpx.Timeout(30, connect=2))
    monkeypatch.setattr(ollama, "_client", c)
    yield c
    c.close()


def _manager(tmp_path, monkeypatch, models: str):
    script = tmp_path / "fake_ollama.py"
    script.write_text(FAKE, encoding="utf-8")
    monkeypatch.setattr(ollama, "find_binary", lambda: "fake-ollama")
    monkeypatch.setattr(ollama, "serve_argv", lambda exe: [sys.executable, str(script), str(FAKE_PORT), models])
    return ollama.Manager(log_dir=tmp_path / "logs")


def test_starts_pulls_and_stops_what_it_started(tmp_path, monkeypatch, fake_client):
    m = _manager(tmp_path, monkeypatch, f"{ollama.CHAT_MODEL}")
    ready = []
    m.on_models_ready = lambda: ready.append(True)
    assert not ollama.api_up(0.5)
    assert m.ensure()
    m._thread.join(60)
    assert m.state == "running", m.error
    assert m.proc is not None and m.proc.poll() is None
    st = m.status()
    assert st["running"] and st["started_here"] and st["embed_ready"] and st["chat_ready"]
    assert st["pull"] is None and st["pull_error"] is None
    assert ready == [True]
    assert (tmp_path / "logs" / "ollama.log").exists()
    proc = m.proc
    m.stop()
    assert proc.poll() is not None
    time.sleep(0.2)
    assert not ollama.api_up(0.5)


def test_uses_running_ollama_and_never_stops_it(tmp_path, monkeypatch, fake_client):
    m1 = _manager(tmp_path, monkeypatch, f"{ollama.CHAT_MODEL},{ollama.EMBED_MODEL}:latest")
    m1.ensure()
    m1._thread.join(60)
    try:
        m2 = ollama.Manager()
        monkeypatch.setattr(ollama, "find_binary", lambda: None)   # wouldn't be able to start one
        m2.ensure()
        m2._thread.join(30)
        assert m2.state == "running" and m2.proc is None
        m2.stop()                                                   # not ours: keeps running
        assert ollama.api_up(1)
    finally:
        m1.stop()


def test_pull_progress(tmp_path, monkeypatch, fake_client):
    m = _manager(tmp_path, monkeypatch, "")
    seen = []
    m.ensure()
    while m._thread.is_alive():
        if m.pull:
            seen.append(dict(m.pull))
        time.sleep(0.005)
    try:
        assert m.state == "running" and m.pull_error is None
        st = m.status()
        assert st["chat_ready"] and st["embed_ready"]
    finally:
        m.stop()


def test_missing_ollama(monkeypatch):
    monkeypatch.setattr(ollama, "find_binary", lambda: None)
    monkeypatch.setattr(ollama, "api_up", lambda timeout=2.0: False)
    m = ollama.Manager()
    m.ensure()
    m._thread.join(10)
    assert m.state == "missing"
    st = m.status()
    assert st["installed"] is False and st["running"] is False
    assert st["download_url"] == "https://ollama.com/download"


def test_start_failure_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(ollama, "find_binary", lambda: "fake-ollama")
    monkeypatch.setattr(ollama, "api_up", lambda timeout=2.0: False)
    monkeypatch.setattr(ollama, "serve_argv", lambda exe: [sys.executable, "-c", "raise SystemExit(3)"])
    m = ollama.Manager(log_dir=tmp_path)
    m.ensure()
    m._thread.join(30)
    assert m.state == "error" and "code 3" in m.error


def test_candidate_paths_windows(monkeypatch):
    monkeypatch.setattr(sysutil, "IS_MAC", False)
    monkeypatch.setattr(sysutil, "IS_WIN", True)
    monkeypatch.setenv("LOCALAPPDATA", os.path.join("C:", "Users", "u", "AppData", "Local"))
    monkeypatch.setenv("ProgramFiles", os.path.join("C:", "Program Files"))
    c = ollama.candidate_paths()
    assert c[0].endswith(os.path.join("Programs", "Ollama", "ollama.exe"))
    assert c[1].endswith(os.path.join("Ollama", "ollama.exe"))


def test_candidate_paths_mac(monkeypatch):
    monkeypatch.setattr(sysutil, "IS_MAC", True)
    monkeypatch.setattr(sysutil, "IS_WIN", False)
    c = ollama.candidate_paths()
    assert "/Applications/Ollama.app/Contents/Resources/ollama" in c and "/opt/homebrew/bin/ollama" in c


def test_find_binary_prefers_path(monkeypatch, tmp_path):
    exe = tmp_path / ("ollama.exe" if sys.platform == "win32" else "ollama")
    exe.write_text("")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert Path(ollama.find_binary()).resolve() == exe.resolve()


def test_live_ollama_if_running(monkeypatch):
    """Only reads version and model list from a real local Ollama, if one is running."""
    c = httpx.Client(base_url="http://127.0.0.1:11434", timeout=httpx.Timeout(5, connect=1))
    monkeypatch.setattr(ollama, "_client", c)
    if not ollama.api_up(1):
        pytest.skip("Ollama isn't running on this machine")
    st = ollama.Manager().status()
    assert st["running"] and st["installed"]


@pytest.fixture
def version_server():
    """Answers /api/version; as a proxy too, where the path is the whole URL."""
    asked = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a): pass

        def do_GET(self):
            asked.append(self.path)
            self.send_response(200)
            self.end_headers()
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield s.server_port, asked
    s.shutdown()
    s.server_close()


def _api_up_with_proxy(url: str, proxy: str) -> bool:
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    env |= {"OLLAMA_URL": url, "HTTP_PROXY": proxy, "ALL_PROXY": proxy}
    r = subprocess.run([sys.executable, "-c", "from app import ollama; print(ollama.api_up(5))"],
                       env=env, cwd=Path(__file__).parents[1], capture_output=True, text=True, timeout=60)
    return r.stdout.strip() == "True"


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
def test_local_ollama_never_goes_through_a_proxy(version_server, host):
    port, asked = version_server
    assert _api_up_with_proxy(f"http://{host}:{port}", f"http://127.0.0.1:{_free_port()}")
    assert asked == ["/api/version"]


def test_remote_ollama_still_uses_the_proxy(version_server):
    port, asked = version_server
    assert _api_up_with_proxy("http://ollama.example:11434", f"http://127.0.0.1:{port}")
    assert asked == ["http://ollama.example:11434/api/version"]


@pytest.mark.parametrize("url, local", [
    ("http://127.0.0.1:11434", True), ("http://127.0.0.2:1", True), ("http://[::1]:11434", True),
    ("http://LOCALHOST:11434", True), ("http://192.168.1.5:11434", False), ("http://127.example.com", False)])
def test_is_loopback(url, local):
    assert ollama.is_loopback(url) is local
