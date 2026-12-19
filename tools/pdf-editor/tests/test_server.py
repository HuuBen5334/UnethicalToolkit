"""`python -m app.server` as Workbench runs it: starts, answers health, stops cleanly."""
import os
import signal
import subprocess
import sys
import time

import httpx
import pytest

from conftest import ROOT, numbered_pdf


def _start(tmp_path, port):
    env = dict(os.environ, PORT=str(port), WORKBENCH="1",
               WORKBENCH_DATA_DIR=str(tmp_path / "data"), PDF_EDITOR_WORKERS="2", PYTHONUNBUFFERED="1")
    kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32" else {}
    proc = subprocess.Popen([sys.executable, "-m", "app.server"], cwd=ROOT, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kw)
    url = f"http://127.0.0.1:{port}/api/health"
    end = time.monotonic() + 60
    while time.monotonic() < end:
        try:
            if httpx.get(url, timeout=1).status_code == 200:
                return proc
        except httpx.HTTPError:
            pass
        if proc.poll() is not None:
            break
        time.sleep(0.1)
    proc.kill()
    raise AssertionError(proc.stdout.read().decode(errors="replace"))


def _stopped(proc, timeout=10):
    try:
        proc.wait(timeout)
        return True
    except subprocess.TimeoutExpired:
        proc.kill()
        return False


def test_stop_with_signal(tmp_path):
    proc = _start(tmp_path, 47670)
    pdf = numbered_pdf(tmp_path / "a.pdf", 3)
    r = httpx.post("http://127.0.0.1:47670/api/docs/open", json={"path": str(pdf)}, timeout=60)
    assert r.status_code == 200, r.text                          # worker processes are up now
    if sys.platform == "win32":
        os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
    else:
        proc.send_signal(signal.SIGTERM)
    assert _stopped(proc)
    assert b"Application shutdown complete" in proc.stdout.read()


def test_stop_with_shutdown_request(tmp_path):
    proc = _start(tmp_path, 47671)
    r = httpx.post("http://127.0.0.1:47671/api/shutdown", json={}, timeout=5)
    assert r.status_code == 200
    assert _stopped(proc)
    assert proc.returncode == 0


def test_host_check_uses_port(tmp_path):
    proc = _start(tmp_path, 47672)
    try:
        r = httpx.get("http://127.0.0.1:47672/api/health", headers={"host": "127.0.0.1:47653"}, timeout=5)
        assert r.status_code == 403
    finally:
        proc.terminate()
        _stopped(proc)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signal")
def test_ctrl_c(tmp_path):
    proc = _start(tmp_path, 47673)
    proc.send_signal(signal.SIGINT)
    assert _stopped(proc)
