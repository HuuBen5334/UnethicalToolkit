import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent   # tools/media-extractor
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

_TMP = Path(os.path.realpath(tempfile.mkdtemp(prefix="mconv-test-")))


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


IMPORT_PORT = _free_port()
PORT = 47661  # tests use 47660-47679; TestClient doesn't bind it

# Must be set before the app is imported.
os.environ["PORT"] = str(PORT)
os.environ["WORKBENCH_DATA_DIR"] = str(_TMP / "data")
os.environ["WORKBENCH_BIN_DIR"] = str(_TMP / "bin")
os.environ["MEDIA_EXTRACTOR_DOWNLOADS_DIR"] = str(_TMP / "Downloads")
os.environ["MEDIA_EXTRACTOR_IMPORT_BASE"] = f"http://127.0.0.1:{IMPORT_PORT}"
os.environ["MEDIA_EXTRACTOR_DIST"] = str(_TMP / "dist")  # not built; test_page creates it
(_TMP / "Downloads").mkdir(parents=True, exist_ok=True)

BASE_URL = f"http://127.0.0.1:{PORT}"
HDR = {"X-Media-Converter": "1"}

# The synthetic media is made with the same ffmpeg the tool resolves (system ffmpeg, or
# the pinned build downloaded into WORKBENCH_BIN_DIR when there is none, e.g. on CI).
# MEDIA_EXTRACTOR_TEST_BIN_DIR keeps a downloaded build between runs (CI cache).
if os.environ.get("MEDIA_EXTRACTOR_TEST_BIN_DIR"):
    os.environ["WORKBENCH_BIN_DIR"] = os.environ["MEDIA_EXTRACTOR_TEST_BIN_DIR"]

from server import ffbin  # noqa: E402

ffbin.ensure_started()
if ffbin.status()["state"] == "downloading":
    print("\nDownloading ffmpeg for the tests…", file=sys.stderr)
    ffbin.wait_ready(timeout=1800)
if not ffbin.is_ready():
    raise RuntimeError(f"No ffmpeg for the tests: {ffbin.status()['message']}")
FFMPEG = ffbin.ffmpeg()
FFPROBE = ffbin.ffprobe()


def hw_prores():
    from server.mediaconv.media import hw_prores as f
    return f()


def hw_family():
    from server.mediaconv.media import hw_family as f
    return f()


def run_kwargs() -> dict:
    from server import osutil
    return osutil.run_kwargs()


def ff(*args: str) -> None:
    r = subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", **run_kwargs())
    assert r.returncode == 0, r.stderr


def ffprobe(path: str) -> dict:
    r = subprocess.run([FFPROBE, "-v", "error", "-print_format", "json", "-show_format", "-show_streams",
                        "file:" + path], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       **run_kwargs())
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def streams(path: str, kind: str) -> list[dict]:
    return [s for s in ffprobe(path)["streams"] if s["codec_type"] == kind
            and not (s.get("disposition") or {}).get("attached_pic")]


def duration(path: str) -> float:
    return float(ffprobe(path)["format"]["duration"])


SRC = lambda w, h, d, r=30: ["-f", "lavfi", "-i", f"testsrc2=size={w}x{h}:rate={r}:duration={d}"]  # noqa: E731
SINE = lambda d: ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={d}"]  # noqa: E731


@pytest.fixture(scope="session")
def media() -> dict:
    d = _TMP / "media"
    d.mkdir()
    m = {}
    m["basic"] = str(d / "basic.mp4")
    ff(*SRC(320, 240, 3), *SINE(3), "-ac", "2", "-c:v", "libx264", "-g", "30", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "128k", "-shortest", m["basic"])
    m["noaudio"] = str(d / "noaudio.mp4")
    ff(*SRC(320, 240, 3), "-c:v", "libx264", "-pix_fmt", "yuv420p", m["noaudio"])
    m["portrait"] = str(d / "portrait.mov")
    ff(*SRC(720, 1280, 3), *SINE(3), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", m["portrait"])
    m["rotated"] = str(d / "rotated.mp4")
    ff("-display_rotation", "90", "-i", "file:" + m["basic"], "-c", "copy", m["rotated"])
    m["weird"] = str(d / "-dash ünïcode file 'q'.mp4")
    ff(*SRC(320, 240, 2), *SINE(2), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
       "file:" + m["weird"])
    m["wav"] = str(d / "tone.wav")
    ff(*SINE(3), "-ac", "2", "-c:a", "pcm_s16le", m["wav"])
    m["m4a"] = str(d / "tone.m4a")
    ff(*SINE(3), "-c:a", "aac", "-b:a", "128k", m["m4a"])
    m["hdr"] = str(d / "hdr10.mov")
    ff(*SRC(320, 240, 2), "-vf", "setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc",
       "-c:v", "libx265", "-pix_fmt", "yuv420p10le", "-x265-params", "log-level=error", "-tag:v", "hvc1", m["hdr"])
    m["vp8"] = str(d / "old.webm")
    ff(*SRC(160, 120, 1), "-c:v", "libvpx", "-b:v", "300k", m["vp8"])
    m["long"] = str(d / "long.mp4")
    ff(*SRC(64, 48, 61, 10), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-preset", "ultrafast", m["long"])
    m["notmedia"] = str(d / "readme.mp4")
    Path(m["notmedia"]).write_text("not a video")
    # folder for batch probe
    f = d / "folder"
    (f / "sub").mkdir(parents=True)
    (f / ".hidden").mkdir()
    if sys.platform == "win32":  # a Windows-hidden (attribute) file is skipped too
        shutil.copy(m["basic"], f / "hidden-attr.mp4")
        subprocess.run(["attrib", "+h", str(f / "hidden-attr.mp4")], check=True)
    shutil.copy(m["basic"], f / "a.mp4")
    shutil.copy(m["wav"], f / "B.wav")
    shutil.copy(m["basic"], f / ".secret.mp4")
    shutil.copy(m["basic"], f / "sub" / "c.mov")
    shutil.copy(m["basic"], f / ".hidden" / "d.mp4")
    (f / "notes.txt").write_text("x")
    m["folder"] = str(f)
    return m


@pytest.fixture(scope="session")
def big() -> str:
    """1080p 30 s noisy clip, high bitrate (for compress and cancel)."""
    p = _TMP / "media-big" / "big clip.mp4"
    p.parent.mkdir()
    # VideoToolbox on a Mac is fast; elsewhere libx264 ultrafast at the same bitrate.
    enc = (["-c:v", "h264_videotoolbox"] if hw_family() == "videotoolbox"
           else ["-c:v", "libx264", "-preset", "ultrafast"])
    ff("-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=30,noise=alls=12:allf=t",
       *SINE(30), *enc, "-b:v", "20M", "-maxrate", "20M", "-bufsize", "40M", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-b:a", "192k", "-shortest", str(p))
    return str(p)


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient
    from server.main import app  # the whole tool: page, downloads and converter
    with TestClient(app, base_url=BASE_URL, headers=HDR) as c:
        yield c


@pytest.fixture()
def outdir():
    d = Path(tempfile.mkdtemp(prefix="out-", dir=_TMP))
    return str(d)


def submit(client, *specs, status=202):
    r = client.post("/api/jobs", json={"jobs": list(specs)})
    assert r.status_code == status, r.text
    return r.json()


def wait(client, job_id: str, timeout: float = 240) -> dict:
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = client.get(f"/api/jobs/{job_id}").json()
        if j["status"] not in ("queued", "running"):
            return j
        time.sleep(0.1)
    raise AssertionError(f"job {job_id} timed out: {j}")


def run(client, spec: dict, ok: bool = True) -> dict:
    jobs = submit(client, spec)["jobs"]
    j = wait(client, jobs[0]["id"])
    if ok:
        assert j["status"] == "done", j
        assert os.path.isfile(j["output"])
        assert j["output_size"] == os.path.getsize(j["output"])
        no_parts(os.path.dirname(j["output"]))
    return j


def no_parts(folder: str) -> None:
    left = [n for n in os.listdir(folder) if ".part." in n]
    assert not left, left


@pytest.fixture(scope="session")
def import_server():
    """Tiny stand-in for Media Extractor's /api/files endpoint."""
    payload = Path(_TMP / "payload.mp4")

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.startswith("/api/files/ok"):
                data = payload.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Disposition", "attachment; filename*=UTF-8''Cl%C3%ADp%20one.mp4")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            elif self.path.startswith("/api/files/redirect"):
                self.send_response(302)
                self.send_header("Location", "http://example.com/")
                self.end_headers()
            else:
                self.send_response(403)
                self.end_headers()
            H.seen.append(self.path)

        def log_message(self, *a):
            pass

    H.seen = []
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", IMPORT_PORT), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield payload, H
    srv.shutdown()
    srv.server_close()


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TMP, ignore_errors=True)
