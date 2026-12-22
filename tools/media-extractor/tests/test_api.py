import os
import shutil
import sys
from pathlib import Path

import pytest
from conftest import _TMP, BASE_URL, HDR, PORT, hw_family, hw_prores, run, submit


# ---------------------------------------------------------------- health / presets

def test_health(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    j = r.json()
    assert j["ok"] is True and j["ffmpeg"] and j["ffmpeg_state"] == "ready"
    assert j["ffmpeg_source"]
    assert j["hardware"] is (hw_family() is not None) and j["encoder"] == hw_family()
    if sys.platform == "darwin" and j["encoder"] is None:
        print("note: this ffmpeg has no VideoToolbox; hardware tests are skipped")
    assert j["downloads_dir"] == os.path.realpath(os.environ["MEDIA_EXTRACTOR_DOWNLOADS_DIR"])


def test_presets(client):
    ps = client.get("/api/presets").json()["presets"]
    ids = [p["id"] for p in ps]
    assert ids == ["mp4-h264", "mp4-hevc", "webm-vp9", "mp4-av1", "mov-prores", "remux-mp4", "remux-mkv",
                   "mp3", "m4a-aac", "opus", "flac", "wav", "alac"]
    for p in ps:
        assert set(p) == {"id", "group", "label", "ext", "description", "hardware"}
        assert p["group"] in ("Video", "Audio", "Remux")
    hw = {p["id"] for p in ps if p["hardware"]}
    fam = hw_family()
    want = set() if fam is None else {"mp4-h264", "mp4-hevc"}
    if hw_prores():
        want.add("mov-prores")
    assert hw == want


# ---------------------------------------------------------------- security

def test_bad_host(client):
    r = client.get("/api/health", headers={"Host": f"evil.example:{PORT}"})
    assert r.status_code == 403 and r.json()["error"] == "forbidden_host"
    r = client.get("/api/health", headers={"Host": f"127.0.0.1:{PORT + 1}"})  # wrong port
    assert r.status_code == 403
    r = client.get("/api/health", headers={"Host": f"localhost:{PORT}"})
    assert r.status_code == 200
    assert client.get("/", headers={"Host": "evil.example"}).status_code == 403  # the page too


def test_bad_origin(client):
    r = client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403 and r.json()["error"] == "forbidden_origin"
    r = client.post("/api/probe", json={"paths": []}, headers={"Origin": "http://localhost:9999"})
    assert r.status_code == 403
    r = client.get("/api/health", headers={"Origin": "http://localhost:8080"})  # the old port
    assert r.status_code == 403
    for origin in (f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}"):
        r = client.get("/api/health", headers={"Origin": origin})
        assert r.status_code == 200
        assert r.headers["access-control-allow-origin"] == origin


def test_preflight(client):
    r = client.options("/api/jobs", headers={
        "Origin": f"http://127.0.0.1:{PORT}", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,x-media-converter"})
    assert r.status_code == 204
    assert r.headers["access-control-allow-origin"] == f"http://127.0.0.1:{PORT}"
    assert "X-Media-Converter" in r.headers["access-control-allow-headers"]
    assert "DELETE" in r.headers["access-control-allow-methods"]
    r = client.options("/api/jobs", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


def test_missing_header(client, media):
    from fastapi.testclient import TestClient
    from server.main import app
    bare = TestClient(app, base_url=BASE_URL)  # no X-Media-Converter header
    r = bare.post("/api/probe", json={"paths": [media["basic"]]})
    assert r.status_code == 403 and r.json()["error"] == "missing_header"
    r = bare.post("/api/probe", json={"paths": [media["basic"]]}, headers={"X-Media-Converter": "0"})
    assert r.status_code == 403
    r = bare.delete("/api/jobs/x")
    assert r.status_code == 403
    assert bare.get("/api/presets").status_code == 200  # GET needs no header


def test_json_only(client, media):
    r = client.post("/api/probe", content=b'{"paths": []}', headers={"Content-Type": "text/plain"})
    assert r.status_code == 415
    r = client.post("/api/probe", content=b"paths=x", headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 415


def test_errors_shape(client):
    r = client.get("/api/nope")
    assert r.status_code == 404 and set(r.json()) == {"error", "message"}
    r = client.get("/api/jobs/doesnotexist")
    assert r.status_code == 404 and r.json()["error"] == "not_found"


# ---------------------------------------------------------------- preview

def test_preview_tokens(client, media):
    assert client.get("/api/preview").status_code == 403
    assert client.get("/api/preview", params={"token": "nope"}).status_code == 403
    assert client.get("/api/preview", params={"path": media["basic"]}).status_code == 403
    f = client.post("/api/probe", json={"paths": [media["basic"]]}).json()["files"][0]
    r = client.get("/api/preview", params={"token": f["token"]})
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
    assert len(r.content) == f["size"]
    r = client.get("/api/preview", params={"token": f["token"]}, headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.content) == 100
    assert r.headers["content-range"].startswith("bytes 0-99/")


# ---------------------------------------------------------------- probe

def test_probe_file(client, media):
    files = client.post("/api/probe", json={"paths": [media["basic"], media["noaudio"], media["wav"],
                                                      media["rotated"], media["hdr"]]}).json()["files"]
    b, na, wav, rot, hdr = files
    assert b["kind"] == "video" and b["error"] is None and b["source"] == "local"
    assert abs(b["duration"] - 3) < 0.1
    assert b["video"]["codec"] == "h264" and b["video"]["width"] == 320 and b["video"]["height"] == 240
    assert abs(b["video"]["fps"] - 30) < 0.01 and b["video"]["hdr"] is False
    assert b["audio"]["codec"] == "aac" and b["audio"]["channels"] == 2 and b["audio"]["sample_rate"] == 48000
    assert "mp4" in b["format"] and b["size"] == os.path.getsize(media["basic"]) and b["token"]
    assert na["audio"] is None and na["kind"] == "video"
    assert wav["kind"] == "audio" and wav["video"] is None
    assert (rot["video"]["width"], rot["video"]["height"]) == (240, 320)  # display size
    assert hdr["video"]["hdr"] is True


def test_probe_errors_dont_fail_request(client, media):
    missing = str(_TMP / "nonexistent" / "file.mp4")
    r = client.post("/api/probe", json={"paths": [media["notmedia"], "relative/x.mp4",
                                                  missing, media["basic"]]})
    assert r.status_code == 200
    f = r.json()["files"]
    assert f[0]["error"] and f[0]["kind"] is None
    assert "absolute" in f[1]["error"]
    assert "not found" in f[2]["error"].lower()
    assert f[3]["error"] is None


def test_probe_folder(client, media):
    flat = client.post("/api/probe", json={"paths": [media["folder"]]}).json()["files"]
    assert [f["name"] for f in flat] == ["a.mp4", "B.wav"]
    deep = client.post("/api/probe", json={"paths": [media["folder"]], "recursive": True}).json()["files"]
    assert [f["name"] for f in deep] == ["a.mp4", "B.wav", "c.mov"]  # hidden files and dirs skipped
    assert all(f["error"] is None for f in deep)


def test_probe_bad_body(client):
    assert client.post("/api/probe", json={"paths": "x"}).status_code == 400
    assert client.post("/api/probe", json={"paths": [], "nope": 1}).status_code == 400


# ---------------------------------------------------------------- path validation (jobs)

def test_job_path_validation(client, media, outdir):
    def bad(spec, frag):
        r = client.post("/api/jobs", json={"jobs": [spec]})
        assert r.status_code == 400, r.text
        assert frag.lower() in r.json()["message"].lower(), r.json()
        return r.json()

    bad({"input": "basic.mp4", "op": "convert"}, "absolute")
    bad({"input": str(_TMP / "no" / "such" / "file.mp4"), "op": "convert"}, "not found")
    bad({"input": media["folder"], "op": "convert"}, "not found")  # a folder isn't a file
    bad({"input": media["basic"], "op": "convert", "output_dir": media["basic"]}, "folder not found")
    bad({"input": media["basic"], "op": "convert", "output_dir": "rel/dir"}, "absolute")
    bad({"input": media["basic"], "op": "convert", "options": {"bogus": 1}}, "unknown option")
    bad({"input": media["basic"], "op": "explode"}, "op")
    bad({"input": media["basic"], "op": "convert", "options": {"quality": 101}}, "quality")
    bad({"input": media["basic"], "op": "trim"}, "start or end")
    bad({"input": media["basic"], "op": "convert", "start": 2, "end": 1}, "after the start")
    bad({"input": media["basic"], "op": "convert", "start": 99}, "past the end")


def test_batch_is_atomic_and_names_file(client, media, outdir):
    before = len(client.get("/api/jobs").json()["jobs"])
    r = client.post("/api/jobs", json={"jobs": [
        {"input": media["basic"], "op": "convert", "output_dir": outdir},
        {"input": media["weird"], "op": "convert", "output_dir": outdir, "options": {"height": 123}},
    ]})
    assert r.status_code == 400
    assert os.path.basename(media["weird"]) in r.json()["message"]
    assert len(client.get("/api/jobs").json()["jobs"]) == before
    assert os.listdir(outdir) == []


def test_non_media_input_is_job_error(client, media, outdir):
    j = run(client, {"input": media["notmedia"], "op": "convert", "output_dir": outdir}, ok=False)
    assert j["status"] == "error" and "media" in j["error"].lower()


# ---------------------------------------------------------------- upload / import

def test_upload(client, media):
    with open(media["basic"], "rb") as fh:
        r = client.post("/api/upload", files=[("files", ("../../evil name.mp4", fh, "video/mp4"))])
    assert r.status_code == 200, r.text
    f = r.json()["files"][0]
    assert f["source"] == "upload" and f["name"] == "evil name.mp4" and f["kind"] == "video"
    assert f["path"].startswith(os.path.realpath(os.environ["WORKBENCH_DATA_DIR"]))
    j = run(client, {"input": f["path"], "op": "audio", "options": {"format": "copy"}})
    assert os.path.dirname(j["output"]) == os.path.realpath(os.environ["MEDIA_EXTRACTOR_DOWNLOADS_DIR"])
    assert os.path.basename(j["output"]) == "evil name.m4a"


def test_upload_needs_header(media):
    from fastapi.testclient import TestClient
    from server.main import app
    bare = TestClient(app, base_url=BASE_URL)
    with open(media["basic"], "rb") as fh:
        r = bare.post("/api/upload", files=[("files", ("x.mp4", fh, "video/mp4"))])
    assert r.status_code == 403


def test_import(client, media, import_server):
    payload, handler = import_server
    shutil.copy(media["basic"], payload)
    r = client.post("/api/import", json={"url": "/api/files/ok123?expires=1&sig=abc"})
    assert r.status_code == 200, r.text
    f = r.json()["files"][0]
    assert f["name"] == "Clíp one.mp4" and f["source"] == "import" and f["kind"] == "video"
    assert os.path.dirname(f["path"]) == os.path.realpath(os.environ["MEDIA_EXTRACTOR_DOWNLOADS_DIR"])
    r2 = client.post("/api/import", json={"url": "/api/files/ok123?expires=1&sig=abc"})
    assert r2.json()["files"][0]["name"] == "Clíp one 2.mp4"  # never overwrite


def test_import_rejects_other_urls(client, import_server):
    _, handler = import_server
    n = len(handler.seen)
    for url in ["/etc/passwd", "http://evil.example/api/files/x", "//evil.example/api/files/x",
                "/api/me", "/api/files/../me", "/api/files/%2e%2e/me", "file:///etc/passwd",
                "/api/filesX/1", "/api/files/a\r\nHost: x"]:
        r = client.post("/api/import", json={"url": url})
        assert r.status_code == 400, (url, r.text)
    assert len(handler.seen) == n  # nothing fetched
    r = client.post("/api/import", json={"url": "/api/files/expired"})
    assert r.status_code == 400 and "expired" in r.json()["message"]
    r = client.post("/api/import", json={"url": "/api/files/redirect"})
    assert r.status_code in (400, 502)
    assert client.post("/api/import", json={"url": "/api/files/ok", "x": 1}).status_code == 400


def test_import_needs_header(import_server):
    from fastapi.testclient import TestClient
    from server.main import app
    bare = TestClient(app, base_url=BASE_URL)
    assert bare.post("/api/import", json={"url": "/api/files/ok"}).status_code == 403
    assert HDR  # keeps the import used


def test_upload_reserved_and_bad_names(client, media):
    with open(media["basic"], "rb") as fh:
        data = fh.read()
    r = client.post("/api/upload", files=[("files", ("CON.mp4", data, "video/mp4")),
                                          ("files", ('a<b>:c?.mp4', data, "video/mp4"))])
    assert r.status_code == 200, r.text
    names = [f["name"] for f in r.json()["files"]]
    assert names == ["_CON.mp4", "a_b__c_.mp4"]


def test_page(client):
    r = client.get("/convert")
    assert r.status_code == 503 and "npm run build" in r.text   # web/dist missing
    dist = _TMP / "dist"
    dist.mkdir(exist_ok=True)
    (dist / "index.html").write_text("<!doctype html><title>ME</title>", encoding="utf-8")
    (dist / "logo.svg").write_text("<svg/>", encoding="utf-8")
    for path in ("/", "/convert"):
        r = client.get(path)
        assert r.status_code == 200 and "<title>ME</title>" in r.text
    assert client.get("/logo.svg").text == "<svg/>"
    assert client.get("/api/nope").status_code == 404


@pytest.mark.parametrize("path", [
    r"\\host\share\x.js", "//host/share/x.js", r"\Windows\win.ini", "/etc/passwd",
    "C:/Windows/win.ini", r"C:\Windows\win.ini", "C:win.ini", "../secret.txt", r"..\secret.txt", "a/../../secret.txt",
])
def test_page_never_looks_outside_dist(client, monkeypatch, path):
    # On Windows, just looking at \\host\share connects to that host and signs in to it.
    from server import main
    dist = _TMP / "dist"
    dist.mkdir(exist_ok=True)
    (dist / "index.html").write_text("<!doctype html><title>ME</title>", encoding="utf-8")
    (_TMP / "secret.txt").write_text("secret", encoding="utf-8")
    looked = []

    def spy(name):
        real = getattr(Path, name)

        def f(self, *a, **k):
            p = os.path.normpath(self)
            if p != str(dist) and not p.startswith(str(dist) + os.sep):
                looked.append(p)
                raise OSError("outside dist")
            return real(self, *a, **k)
        monkeypatch.setattr(Path, name, f)

    for name in ("resolve", "stat", "is_file"):
        spy(name)
    try:
        served = main.page(path).path
    except OSError:
        served = None
    assert looked == [] and served == dist / "index.html"


def test_ffmpeg_retry_when_ready(client):
    r = client.post("/api/ffmpeg/retry")
    assert r.status_code == 200 and r.json()["ffmpeg_state"] == "ready"
