"""The Install Ollama button's installer, against a local HTTP server (never ollama.com)."""
from __future__ import annotations

import hashlib
import http.client
import http.server
import sys
import threading
import time
from pathlib import Path

import pytest

from app import ollama, ollama_install

ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = b"fake installer " * 50_000
NAME = "OllamaSetup.exe"


def test_same_file_in_pdf_editor():
    """The PDF Editor's assistant uses the same installer: the two copies must match."""
    other = ROOT.parent / "pdf-editor" / "app" / "ollama_install.py"
    assert (ROOT / "app" / "ollama_install.py").read_bytes() == other.read_bytes()


@pytest.fixture
def release(tmp_path):
    """A fake GitHub release: serves NAME and sha256sum.txt (editable per test)."""
    files = {NAME: PAYLOAD,
             "sha256sum.txt": f"{hashlib.sha256(PAYLOAD).hexdigest()}  ./{NAME}\nabc  ./Other.zip\n".encode()}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            body = files.get(self.path.lstrip("/"))
            if body is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/", files
    srv.shutdown()


def make(tmp_path, base, calls, install=None):
    def fake_install(path: Path, work: Path):
        calls.append(path.read_bytes())
    return ollama_install.Installer(tmp_path / "work", on_done=lambda: calls.append("done"),
                                    base_url=base, name=NAME, install=install or fake_install)


def wait(inst, timeout=20):
    end = time.time() + timeout
    while inst.busy() and time.time() < end:
        time.sleep(0.02)
    return inst.status()


def test_downloads_checks_and_installs(tmp_path, release):
    base, _ = release
    calls = []
    inst = make(tmp_path, base, calls)
    assert inst.start()
    st = wait(inst)
    assert st == {"state": "done", "done": len(PAYLOAD), "total": len(PAYLOAD), "error": ""}
    assert calls == [PAYLOAD, "done"]                      # installed the exact bytes, then started
    assert list((tmp_path / "work").iterdir()) == []       # download and lock removed


def test_done_only_after_cleanup_and_start(tmp_path, release):
    base, _ = release
    seen = []
    inst = make(tmp_path, base, [])
    inst.on_done = lambda: seen.append((inst.busy(), list((tmp_path / "work").iterdir())))
    inst.start()
    inst._thread.join(20)
    assert seen == [(True, [])] and inst.status()["state"] == "done"


def test_damaged_download_is_never_run(tmp_path, release):
    base, files = release
    files[NAME] = PAYLOAD[:-1] + b"X"
    calls = []
    inst = make(tmp_path, base, calls)
    inst.start()
    st = wait(inst)
    assert st["state"] == "error" and "checksum" in st["error"]
    assert calls == []
    assert list((tmp_path / "work").iterdir()) == []


def test_no_checksum_listed(tmp_path, release):
    base, files = release
    files["sha256sum.txt"] = b"abc  ./Other.zip\n"
    calls = []
    inst = make(tmp_path, base, calls)
    inst.start()
    assert "no checksum" in wait(inst)["error"] and calls == []


def test_one_install_at_a_time_across_tools(tmp_path, release):
    base, _ = release
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "installing.lock").touch()         # another tool is installing
    (tmp_path / "work" / NAME).write_bytes(b"its download")
    calls = []
    inst = make(tmp_path, base, calls)
    inst.start()
    st = wait(inst)
    assert st["state"] == "error" and "already being installed" in st["error"] and calls == []
    inst._thread.join(20)
    assert (tmp_path / "work" / "installing.lock").exists()  # not ours: left alone
    assert (tmp_path / "work" / NAME).read_bytes() == b"its download"


@pytest.mark.parametrize("cut", ("sha256sum.txt", NAME))
def test_broken_connection_reports_and_unlocks(tmp_path, release, monkeypatch, cut):
    """http.client's errors aren't OSErrors."""
    base, _ = release
    real = ollama_install.urllib.request.urlopen

    def urlopen(url, **kw):
        if url.endswith(cut):
            raise http.client.IncompleteRead(b"")
        return real(url, **kw)
    monkeypatch.setattr(ollama_install.urllib.request, "urlopen", urlopen)
    calls = []
    inst = make(tmp_path, base, calls)
    inst.start()
    inst._thread.join(20)
    assert inst.status()["state"] == "error" and inst.status()["error"] and calls == []
    assert list((tmp_path / "work").iterdir()) == []


def test_not_enough_disk_space(tmp_path, release, monkeypatch):
    base, _ = release
    monkeypatch.setattr(ollama_install.shutil, "disk_usage",
                        lambda p: type("U", (), {"free": len(PAYLOAD)})())
    calls = []
    inst = make(tmp_path, base, calls)
    inst.start()
    st = wait(inst)
    assert st["state"] == "error" and "disk space" in st["error"] and calls == []


def test_failed_install_reports_and_does_not_start(tmp_path, release):
    base, _ = release
    calls = []

    def bad(path, work):
        raise ollama_install.InstallError("The download isn't signed by Ollama (test).")
    inst = make(tmp_path, base, calls, install=bad)
    inst.start()
    st = wait(inst)
    assert st == {"state": "error", "done": len(PAYLOAD), "total": len(PAYLOAD),
                  "error": "The download isn't signed by Ollama (test)."}
    assert calls == []


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS code signing")
def test_mac_check_rejects_an_app_not_signed_by_ollama():
    """Apple's own Calculator is validly signed, but not by Ollama's team: refused."""
    with pytest.raises(ollama_install.InstallError, match="isn't signed by Ollama"):
        ollama_install.verify_mac(Path("/System/Applications/Calculator.app"))


def test_status_offers_the_button():
    st = ollama.status()
    assert st["can_install"] == (sys.platform in ("darwin", "win32"))
    assert "install" in st


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Authenticode")
def test_windows_check_rejects_a_program_not_signed_by_ollama():
    """Windows' own Notepad is validly signed, but by Microsoft: refused."""
    with pytest.raises(ollama_install.InstallError, match="isn't signed by Ollama"):
        ollama_install.verify_windows(Path(r"C:\Windows\System32\notepad.exe"))
