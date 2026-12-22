"""Download tab API with yt-dlp mocked out (no network)."""
import os
import sqlite3
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

import pytest
from yt_dlp.utils import DownloadError

from conftest import ROOT, _free_port
from server import downloads, ffbin, ytmedia

INFO = {
    "id": "abc123",
    "title": 'A/B: "test" <clip>',
    "duration": 12.5,
    "thumbnail": "https://example.com/t.jpg",
    "height": 720,
    "formats": [
        {"format_id": "a", "vcodec": "none", "acodec": "mp4a.40.2", "filesize": 1000},
        {"format_id": "v720", "vcodec": "avc1.64001f", "acodec": "none", "height": 720, "fps": 30, "filesize": 5000},
        {"format_id": "v1080", "vcodec": "vp09.00.40.08", "acodec": "none", "height": 1080, "fps": 60},
        {"format_id": "tiny", "vcodec": "avc1", "acodec": "none", "height": 90},
    ],
}


class FakeYDL:
    """Stands in for yt_dlp.YoutubeDL: writes a small file where outtmpl says."""
    instances: list["FakeYDL"] = []
    fail: Exception | None = None

    def __init__(self, opts):
        self.opts = opts
        FakeYDL.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    @staticmethod
    def sanitize_info(info):
        return info

    def _download(self, info):
        if FakeYDL.fail:
            raise FakeYDL.fail
        ext = "mp3" if any(p.get("key") == "FFmpegExtractAudio" for p in self.opts.get("postprocessors", [])) else "mp4"
        out = Path(self.opts["outtmpl"].replace("%(id)s", info["id"]).replace("%(ext)s", ext))
        for hook in self.opts.get("progress_hooks", []):
            hook({"status": "downloading", "downloaded_bytes": 50, "total_bytes": 100})
        out.write_bytes(b"media bytes " + ext.encode())
        for hook in self.opts.get("progress_hooks", []):
            hook({"status": "finished"})
        return info

    def extract_info(self, url, download=False):
        if FakeYDL.fail and not download:
            raise FakeYDL.fail
        return self._download(dict(INFO)) if download else dict(INFO)

    def process_ie_result(self, info, download=True):
        return self._download(info)


@pytest.fixture()
def fake_ydl(monkeypatch):
    FakeYDL.instances = []
    FakeYDL.fail = None
    monkeypatch.setattr(ytmedia, "YoutubeDL", FakeYDL)
    ytmedia._info_cache.clear()
    yield FakeYDL
    FakeYDL.fail = None


def wait_download(client, did, timeout=20):
    t0 = time.time()
    while time.time() - t0 < timeout:
        j = client.get(f"/api/downloads/{did}").json()
        if j["status"] not in ("queued", "processing"):
            return j
        time.sleep(0.05)
    raise AssertionError(j)


def test_me(client):
    j = client.get("/api/me").json()
    assert j["signed_in"] is False and j["limits"]["daily_limit"] is None


def test_formats(client, fake_ydl):
    r = client.post("/api/formats", json={"url": "https://example.com/watch?v=abc123"})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["title"] == INFO["title"] and j["duration"] == 12.5
    assert [q["height"] for q in j["qualities"]] == [1080, 720]   # 90p is below the minimum
    q1080, q720 = j["qualities"]
    assert q720["h264"] is True and q720["codec"] == "H.264" and q720["size"] == 6000
    assert q1080["h264"] is False and q1080["codec"] == "VP9" and q1080["fps"] == 60
    assert all(q["locked"] is False for q in j["qualities"])


def test_formats_errors(client, fake_ydl):
    for bad in ["ftp://example.com/x", "not a url", "https://localhost/x", "https://exa mple.com/"]:
        r = client.post("/api/formats", json={"url": bad})
        assert r.status_code == 400, bad
    fake_ydl.fail = DownloadError("ERROR: Private video. Sign in if you've been granted access")
    r = client.post("/api/formats", json={"url": "https://example.com/private"})
    assert r.status_code == 422 and "private" in r.json()["message"].lower()


def test_needs_header(client):
    from fastapi.testclient import TestClient

    from conftest import BASE_URL
    from server.main import app
    bare = TestClient(app, base_url=BASE_URL)
    assert bare.post("/api/downloads", json={"urls": ["https://example.com/x"]}).status_code == 403


@pytest.mark.parametrize("mode,ext", [("audio", "mp3"), ("video", "mp4")])
def test_download_flow(client, fake_ydl, mode, ext):
    r = client.post("/api/downloads", json={"urls": ["https://example.com/watch?v=abc123"], "mode": mode,
                                            "quality": 720 if mode == "video" else None})
    assert r.status_code == 202, r.text
    (job,) = r.json()["downloads"]
    j = wait_download(client, job["id"])
    assert j["status"] == "done", j
    want = "A_B_ _test_ _clip_ (720p)" if mode == "video" else "A_B_ _test_ _clip_"
    assert j["filename"] == f"{want}.{ext}"
    assert j["download_url"] == f"/api/files/{job['id']}" and j["expires_at"]

    f = client.get(j["download_url"])
    assert f.status_code == 200 and f.content == f"media bytes {ext}".encode()
    cd = f.headers["content-disposition"]
    assert urllib.parse.quote(want) in cd or want in cd

    opts = fake_ydl.instances[-1].opts
    assert opts["ffmpeg_location"] == os.path.dirname(ffbin.ffmpeg())
    assert opts["restrictfilenames"] and opts["windowsfilenames"]
    if ffbin.deno_path():
        assert os.path.isfile(opts["js_runtimes"]["deno"]["path"])
    if mode == "video":
        assert "height=720" in opts["format"] and opts["merge_output_format"] == "mp4"

    listed = client.get("/api/downloads").json()["downloads"]
    assert listed[0]["id"] == job["id"]


def test_download_failure_is_friendly(client, fake_ydl):
    fake_ydl.fail = DownloadError("ERROR: [generic] Unsupported URL: https://example.com/nothing")
    r = client.post("/api/downloads", json={"urls": ["https://example.com/nothing"], "mode": "audio"})
    j = wait_download(client, r.json()["downloads"][0]["id"])
    assert j["status"] == "error" and j["error"] == "This site or link isn't supported."
    assert not (downloads.MEDIA_DIR / j["id"]).exists()


def test_download_waits_for_ffmpeg(client, fake_ydl, monkeypatch):
    monkeypatch.setattr(ffbin, "is_ready", lambda: False)

    def no_ffmpeg(timeout, on_wait=None):
        on_wait(42.0)
        raise ffbin.NotReady("Couldn't download ffmpeg (offline). Check the internet connection and retry.")

    monkeypatch.setattr(ffbin, "wait_ready", no_ffmpeg)
    r = client.post("/api/downloads", json={"urls": ["https://example.com/x"], "mode": "audio"})
    j = wait_download(client, r.json()["downloads"][0]["id"])
    assert j["status"] == "error" and "Couldn't download ffmpeg" in j["error"]


def add_row(did, status, created_at):
    downloads._exec("insert into downloads (id, url, mode, status, created_at) values (?, 'https://example.com/x', 'audio', ?, ?)",
                    (did, status, created_at))


@pytest.fixture()
def rows(client):
    downloads._exec("delete from downloads")
    yield add_row
    downloads._exec("delete from downloads")


@pytest.mark.parametrize("status", ["queued", "processing"])
def test_active_downloads_survive_the_history_limit(client, rows, status):
    rows("active", status, 1)
    (downloads.MEDIA_DIR / "active").mkdir(parents=True, exist_ok=True)
    for i in range(downloads.HISTORY + 5):
        rows(f"done-{i}", "error", 10 + i)
    listed = [d["id"] for d in client.get("/api/downloads").json()["downloads"]]
    downloads.cleanup()
    left = {r["id"] for r in downloads._exec("select id from downloads")}
    assert ("active" in listed, "active" in left) == (True, True)
    assert (downloads.MEDIA_DIR / "active").is_dir()
    assert left - {"active"} == {f"done-{i}" for i in range(5, downloads.HISTORY + 5)}


def test_cleanup_keeps_the_folder_of_a_download_that_just_started(rows, monkeypatch):
    real = downloads._exec

    def exec_then_start(sql, params=()):
        out = real(sql, params)
        if "status in ('done'" in sql:
            monkeypatch.setattr(downloads, "_exec", real)
            rows("new", "processing", time.time())
            (downloads.MEDIA_DIR / "new").mkdir()
        return out

    downloads.MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(downloads, "_exec", exec_then_start)
    downloads.cleanup()
    assert (downloads.MEDIA_DIR / "new").is_dir()


def test_second_copy_leaves_the_first_ones_data_alone(tmp_path):
    port = _free_port()
    env = {**os.environ, "PORT": str(port), "WORKBENCH_DATA_DIR": str(tmp_path),
           "MEDIA_EXTRACTOR_DOWNLOADS_DIR": str(tmp_path / "Downloads")}
    cmd = [sys.executable, "-m", "server"]
    with open(tmp_path / "first.log", "w") as log:
        first = subprocess.Popen(cmd, cwd=ROOT, env=env, stdout=log, stderr=log)
    try:
        url = f"http://127.0.0.1:{port}/healthz"
        for _ in range(300):
            try:
                urllib.request.urlopen(url, timeout=5).close()
                break
            except OSError:
                time.sleep(0.1)
        db = sqlite3.connect(tmp_path / "downloads.sqlite3", isolation_level=None)
        db.execute("insert into downloads (id, url, mode, status, created_at)"
                   " values ('running', 'https://example.com/x', 'audio', 'processing', ?)", (time.time(),))
        upload = tmp_path / "converter" / "uploads" / "abc" / "clip.mp4"
        upload.parent.mkdir(parents=True)
        upload.write_bytes(b"x")

        second = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        status, = db.execute("select status from downloads where id = 'running'").fetchone()
        db.close()
        assert (status, upload.is_file()) == ("processing", True)
        assert second.returncode != 0 and str(port) in second.stderr
        urllib.request.urlopen(url, timeout=5).close()
    finally:
        first.terminate()
        first.wait(20)


def test_file_ids_are_checked(client):
    assert client.get("/api/files/not-a-uuid").status_code == 400  # validation error (app handler)
    assert client.get("/api/files/00000000-0000-0000-0000-000000000000").status_code == 410
    assert client.get("/api/downloads/00000000-0000-0000-0000-000000000000").status_code == 404


def test_data_lives_in_workbench_data_dir():
    assert Path(os.environ["WORKBENCH_DATA_DIR"]) == downloads.DATA_DIR
    assert downloads.DB_PATH.is_file()


@pytest.mark.parametrize("title,ext,want", [
    ("CON", "mp3", "_CON.mp3"),
    ("lpt1.final", "mp4", "_lpt1.final.mp4"),
    ("  ..hidden. ", "mp3", "hidden.mp3"),
    ('a\\b/c:d*e?f"g<h>i|j', "mp3", "a_b_c_d_e_f_g_h_i_j.mp3"),
    ("", "mp3", "download.mp3"),
    ("x" * 300, "mp4", "x" * 120 + ".mp4"),
    ("Ünïcödé — ok", "mp3", "Ünïcödé — ok.mp3"),
])
def test_safe_filename(title, ext, want):
    assert ytmedia.safe_filename(title, ext) == want


def test_friendly_errors():
    assert ytmedia.friendly_error(Exception("Read timed out")).startswith("The network request timed out")
    assert ytmedia.friendly_error(Exception("weird")) == "Processing failed. Please try again or try another link."
