"""OS helpers (folders, names, paths, processes) and the ffmpeg locator/downloader."""
import hashlib
import http.server
import io
import os
import subprocess
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest

from server import ffbin, osutil

WIN = sys.platform == "win32"


# ---------------------------------------------------------------- folders

def test_data_and_bin_dirs_from_env(tmp_path):
    env = {"WORKBENCH_DATA_DIR": str(tmp_path / "d"), "WORKBENCH_BIN_DIR": str(tmp_path / "b")}
    assert osutil.data_dir(env=env) == tmp_path / "d"
    assert osutil.bin_dir(env=env) == tmp_path / "b"


def test_standalone_fallbacks():
    home = os.path.join(os.sep, "home", "u") if not WIN else "C:\\Users\\u"
    win = {"LOCALAPPDATA": "C:\\Users\\u\\AppData\\Local", "USERPROFILE": "C:\\Users\\u"}
    assert osutil.data_dir("win32", win) == Path("C:\\Users\\u\\AppData\\Local", "Workbench", "data", "media-extractor")
    assert osutil.bin_dir("win32", win) == Path("C:\\Users\\u\\AppData\\Local", "Workbench", "bin")
    mac = {"HOME": home}
    assert osutil.data_dir("darwin", mac) == Path(home, "Library", "Application Support", "Workbench", "data",
                                                  "media-extractor")
    linux = {"HOME": home}
    assert osutil.data_dir("linux", linux) == Path(home, ".local", "share", "workbench", "data", "media-extractor")


def test_downloads_dir(tmp_path):
    assert osutil.downloads_dir(env={"MEDIA_EXTRACTOR_DOWNLOADS_DIR": str(tmp_path)}) == tmp_path
    if not WIN:  # off Windows the known-folder API isn't called: %USERPROFILE%\Downloads
        assert osutil.downloads_dir("win32", {"USERPROFILE": str(tmp_path)}) == tmp_path / "Downloads"
    assert osutil.downloads_dir("darwin", {"HOME": str(tmp_path)}) == tmp_path / "Downloads"


@pytest.mark.skipif(not WIN, reason="Windows known folder")
def test_windows_known_downloads_folder():
    p = osutil._windows_downloads()
    assert p and os.path.isabs(p)
    assert osutil.downloads_dir(env={"USERPROFILE": os.environ.get("USERPROFILE", "")}) == Path(p)


# ---------------------------------------------------------------- names and paths

@pytest.mark.parametrize("name,want", [
    ("clip.mp4", "clip.mp4"),
    ("../../etc/passwd", "passwd"),
    ("..\\..\\Windows\\win.ini", "win.ini"),
    ("CON.mp4", "_CON.mp4"),
    ("nul", "_nul"),
    ("com1.tar.gz", "_com1.tar.gz"),
    ("COM10.mp4", "COM10.mp4"),
    ('what?*.mp3', "what__.mp3"),
    ("trailing. .mp4", "trailing.mp4"),
    (".hidden.mp4", "hidden.mp4"),
    ("", "fallback"),
    ("....", "fallback"),
    ("tab\there.mp4", "tab_here.mp4"),
    ("Mr. Smith goes to Washington", "Mr. Smith goes to Washington"),
])
def test_safe_name(name, want):
    assert osutil.safe_name(name, "fallback") == want


def test_safe_name_length_keeps_extension():
    n = osutil.safe_name("é" * 300 + ".mp4", "x")
    assert n.endswith(".mp4") and len(n.encode()) <= 200


def test_is_abs():
    if WIN:
        assert osutil.is_abs("C:\\x\\y.mp4") and osutil.is_abs("\\\\server\\share\\y.mp4")
        assert not osutil.is_abs("\\x\\y.mp4") and not osutil.is_abs("/x/y.mp4") and not osutil.is_abs("C:x.mp4")
    else:
        assert osutil.is_abs("/x/y.mp4")
    assert not osutil.is_abs("x/y.mp4")


def test_path_key():
    if WIN or sys.platform == "darwin":
        assert osutil.path_key(os.path.join("A", "Clip.MP4")) == osutil.path_key(os.path.join("a", "clip.mp4"))
    else:
        assert osutil.path_key("/A/b") != osutil.path_key("/a/b")


def test_ff_path_for_drive_and_dash_names(tmp_path):
    # ffmpeg reads 'file:<path>' literally: drive letters, '-x' and 'a:b' names are safe.
    from conftest import FFPROBE
    f = tmp_path / "-odd name: x.wav" if not WIN else tmp_path / "-odd name x.wav"
    from conftest import ff
    ff("-f", "lavfi", "-i", "sine=duration=0.2", osutil.ff_path(str(f)))
    r = subprocess.run([FFPROBE, "-v", "error", "-show_format", osutil.ff_path(str(f))],
                       capture_output=True, text=True, **osutil.run_kwargs())
    assert r.returncode == 0, r.stderr
    if WIN:
        assert str(f)[1] == ":"  # really a drive path


def test_kill_tree():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], **osutil.popen_kwargs())
    try:
        time.sleep(0.2)
        assert proc.poll() is None
        osutil.kill_tree(proc)
        proc.wait(10)
        assert proc.returncode is not None
    finally:
        if proc.poll() is None:
            proc.kill()


def test_popen_kwargs():
    kw = osutil.popen_kwargs()
    if WIN:
        assert kw["creationflags"] & subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
        assert kw["creationflags"] & subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    else:
        assert kw == {"start_new_session": True}


# ---------------------------------------------------------------- ffmpeg locator

def test_machine_names():
    assert ffbin.machine("AMD64") == ffbin.machine("x86_64") == "x86_64"
    assert ffbin.machine("ARM64") == ffbin.machine("aarch64") == ffbin.machine("arm64") == "arm64"


def test_pinned_builds_are_complete():
    for (plat, arch), builds in ffbin.BUILDS.items():
        assert plat in ("darwin", "win32") and arch in ("x86_64", "arm64")
        for b in builds:
            assert b.archives and b.id and b.source
            members = set()
            for a in b.archives:
                assert a.url.startswith("https://") and len(a.sha256) == 64 and int(a.sha256, 16) >= 0
                assert a.size > 1_000_000
                members.update(a.members)
            want = {"ffmpeg.exe", "ffprobe.exe"} if plat == "win32" else {"ffmpeg", "ffprobe"}
            assert members == want
    assert ffbin.builds_for("linux", "x86_64") == []
    assert ffbin.builds_for("win32", "AMD64")[0].id.startswith("ffmpeg-9.1")


def test_env_override_first(monkeypatch):
    from conftest import FFMPEG, FFPROBE
    monkeypatch.setenv("MEDIA_EXTRACTOR_FFMPEG", FFMPEG)
    monkeypatch.setenv("MEDIA_EXTRACTOR_FFPROBE", FFPROBE)
    assert ffbin.system_candidates()[0] == (FFMPEG, FFPROBE, "MEDIA_EXTRACTOR_FFMPEG")


@pytest.mark.skipif(sys.platform != "darwin", reason="Homebrew lookup is Mac-only")
def test_mac_prefers_homebrew(monkeypatch):
    monkeypatch.delenv("MEDIA_EXTRACTOR_FFMPEG", raising=False)
    c = ffbin.system_candidates()
    if any(os.path.isfile(os.path.join(d, "ffmpeg")) for d in ("/opt/homebrew/bin", "/usr/local/bin")):
        assert c[0][2].startswith("Homebrew")


# ---------------------------------------------------------------- downloader (local HTTP, fake zips)

def _zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


@pytest.fixture()
def served():
    """A local HTTP server for {path: bytes}."""
    blobs: dict[str, bytes] = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            data = blobs.get(self.path)
            if data is None:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield base, blobs
    srv.shutdown()
    srv.server_close()


def _build(base, blobs, files, sha=None, name="b.zip"):
    data = _zip(files)
    blobs["/" + name] = data
    exe = (osutil.exe("ffmpeg"), osutil.exe("ffprobe"))
    a = ffbin.Archive(f"{base}/{name}", sha or hashlib.sha256(data).hexdigest(), len(data), exe)
    return ffbin.Build("ffmpeg-test", "test build", (a,))


def test_install_build(served, tmp_path, monkeypatch):
    base, blobs = served
    monkeypatch.setattr(ffbin, "_works", lambda f: True)
    f, p = osutil.exe("ffmpeg"), osutil.exe("ffprobe")
    b = _build(base, blobs, {f"ffmpeg-9.1/bin/{f}": b"F", f"ffmpeg-9.1/bin/{p}": b"P",
                             "ffmpeg-9.1/bin/ffplay": b"x", f"../../{f}": b"evil"})
    seen = []
    folder = ffbin.install_build(b, tmp_path, lambda d, t: seen.append((d, t)))
    assert folder == tmp_path / "ffmpeg-test"
    assert sorted(os.listdir(folder)) == sorted([f, p])          # only what was asked for
    assert (folder / f).read_bytes() == b"F"                       # first match, not the ../ one
    assert not (tmp_path.parent / f).exists()
    if not WIN:
        assert os.access(folder / f, os.X_OK)
    assert seen and seen[-1][0] == seen[-1][1]                     # progress reached 100 %
    assert [n for n in os.listdir(tmp_path) if n.startswith(".")] == []   # staging removed
    assert ffbin.install_build(b, tmp_path) == folder              # already installed: no fetch


def test_install_build_rejects_bad_checksum(served, tmp_path, monkeypatch):
    base, blobs = served
    monkeypatch.setattr(ffbin, "_works", lambda f: True)
    b = _build(base, blobs, {osutil.exe("ffmpeg"): b"F", osutil.exe("ffprobe"): b"P"}, sha="0" * 64)
    with pytest.raises(RuntimeError, match="Checksum mismatch"):
        ffbin.install_build(b, tmp_path)
    assert os.listdir(tmp_path) == []


def test_install_build_missing_member(served, tmp_path, monkeypatch):
    base, blobs = served
    monkeypatch.setattr(ffbin, "_works", lambda f: True)
    b = _build(base, blobs, {osutil.exe("ffmpeg"): b"F"})
    with pytest.raises(RuntimeError, match="not found"):
        ffbin.install_build(b, tmp_path)
    assert os.listdir(tmp_path) == []


@pytest.fixture()
def fresh_state():
    saved = ffbin._s
    ffbin._reset_for_tests()
    yield
    ffbin._s = saved


def test_background_download_state(served, tmp_path, monkeypatch, fresh_state):
    base, blobs = served
    monkeypatch.setattr(ffbin, "_works", lambda f: True)
    monkeypatch.setenv("WORKBENCH_BIN_DIR", str(tmp_path))
    broken = _build(base, blobs, {osutil.exe("ffmpeg"): b"F"}, sha="1" * 64, name="broken.zip")
    good = _build(base, blobs, {osutil.exe("ffmpeg"): b"F", osutil.exe("ffprobe"): b"P"}, name="good.zip")
    monkeypatch.setattr(ffbin, "locate", lambda: None)
    monkeypatch.setattr(ffbin, "builds_for", lambda *a: [broken, good])   # first fails, fallback works
    st = ffbin.ensure_started()
    assert st["state"] in ("downloading", "ready")
    assert ffbin.wait_ready(timeout=20).endswith(osutil.exe("ffmpeg"))
    assert ffbin.status()["state"] == "ready" and ffbin.status()["source"] == "test build"


def test_background_download_error(served, tmp_path, monkeypatch, fresh_state):
    base, blobs = served
    monkeypatch.setenv("WORKBENCH_BIN_DIR", str(tmp_path))
    gone = ffbin.Build("x", "gone", (ffbin.Archive(f"{base}/missing.zip", "0" * 64, 10, ("ffmpeg",)),))
    monkeypatch.setattr(ffbin, "locate", lambda: None)
    monkeypatch.setattr(ffbin, "builds_for", lambda *a: [gone])
    ffbin.ensure_started()
    with pytest.raises(ffbin.NotReady, match="Couldn't download ffmpeg"):
        ffbin.wait_ready(timeout=20)
    with pytest.raises(ffbin.NotReady):
        ffbin.ffmpeg()
    assert ffbin.status()["state"] == "error"


def test_no_download_when_disabled(monkeypatch, fresh_state):
    monkeypatch.setattr(ffbin, "locate", lambda: None)
    monkeypatch.setenv("MEDIA_EXTRACTOR_NO_FFMPEG_DOWNLOAD", "1")
    assert ffbin.ensure_started()["state"] == "missing"
    with pytest.raises(ffbin.NotReady, match="ffmpeg isn't installed"):
        ffbin.ffprobe()


def test_probe_while_ffmpeg_downloads(client, media, monkeypatch, fresh_state):
    ffbin._s.state, ffbin._s.progress = "downloading", 42.0
    r = client.post("/api/probe", json={"paths": [media["basic"]]})
    assert r.status_code == 200
    f = r.json()["files"][0]
    assert "still downloading (42%)" in f["error"] and f["error_code"] == "ffmpeg_not_ready"
    h = client.get("/api/health").json()
    assert h["ffmpeg_state"] == "downloading" and h["ffmpeg_progress"] == 42.0 and h["ffmpeg"] is None


# ---------------------------------------------------------------- hardware encoders

def test_hw_family_windows_needs_working_test_encode(monkeypatch):
    from server.mediaconv import media
    fake = frozenset({"h264_nvenc", "hevc_nvenc", "h264_qsv", "hevc_qsv", "libx264"})
    monkeypatch.setattr(media, "_encoders", lambda f: fake)
    calls = []

    def test_encode(f, enc):
        calls.append(enc)
        return enc.endswith("_qsv")   # NVENC listed but no NVIDIA GPU

    monkeypatch.setattr(media, "_test_encode", test_encode)
    assert media._hw_family.__wrapped__("ffmpeg", "win32") == "qsv"
    assert calls[0] == "h264_nvenc" and "h264_qsv" in calls
    assert media._hw_family.__wrapped__("ffmpeg", "linux") is None
    monkeypatch.setattr(media, "_encoders", lambda f: frozenset({"h264_videotoolbox", "hevc_videotoolbox"}))
    assert media._hw_family.__wrapped__("ffmpeg", "darwin") == "videotoolbox"
    assert media._hw_family.__wrapped__("ffmpeg", "win32") is None


def test_hw_off_switch(monkeypatch):
    from server.mediaconv import media
    monkeypatch.setenv("MEDIA_EXTRACTOR_HW", "off")
    assert media.hw_family() is None


@pytest.mark.parametrize("fam", ["nvenc", "qsv", "amf", "videotoolbox"])
def test_hw_args(fam):
    from server.mediaconv.plans import _hw_args
    a, pix = _hw_args(fam, "h264", 70, False)
    assert a[:2] == ["-c:v", f"h264_{fam}"] and a[-2:] == ["-profile:v", "high"]
    a, pix = _hw_args(fam, "hevc", 70, True)
    assert a[:2] == ["-c:v", f"hevc_{fam}"] and "hvc1" in a and pix == "p010le" and "main10" in a


def test_shutdown_endpoint(client):
    from server import main
    called = []

    class S:
        @property
        def should_exit(self):
            return False

        @should_exit.setter
        def should_exit(self, v):
            called.append(v)

    old, main._server = main._server, S()
    try:
        r = client.post("/api/shutdown")
        assert r.status_code == 200 and called == [True]
    finally:
        main._server = old
