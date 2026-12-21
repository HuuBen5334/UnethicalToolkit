"""The HTTP API: guards, adding files and folders, jobs, previews, the model download."""
from __future__ import annotations

import hashlib
import http.server
import threading
import time
from pathlib import Path

from PIL import Image

from app import bgremove
from conftest import BASE, photo

J = {"Content-Type": "application/json"}


def wait(client, jid: str) -> dict:
    for _ in range(200):
        v = client.get(f"/api/jobs/{jid}").json()
        if v["state"] == "finished":
            return v
        time.sleep(0.05)
    raise AssertionError("job didn't finish")


def test_guards(client):
    assert client.get("/api/health", headers={"Host": "evil.example:47669"}).status_code == 403
    r = client.post("/api/files", content='{"paths": []}', headers={"Content-Type": "text/plain"})
    assert r.status_code == 415
    assert client.post("/api/upload", files={"files": ("a.png", b"x")}).status_code == 403
    assert client.get("/").status_code == 200 and "Image Tools" in client.get("/").text


def test_info(client):
    i = client.get("/api/info").json()
    ids = {f["id"] for f in i["formats"]}
    assert {"jpg", "png", "webp", "heic"} <= ids and i["heic"] is True
    assert i["model"]["installed"] is False and i["model"]["size"] == bgremove.MODEL_SIZE


def test_files_folders_and_job(client, folder: Path):
    sub = folder / "sub"
    sub.mkdir()
    photo().save(folder / "one.HEIC", "HEIF")
    photo().save(sub / "two.png")
    (folder / "notes.txt").write_text("x")
    (folder / ".hidden").mkdir()
    photo().save(folder / ".hidden" / "skip.png")
    r = client.post("/api/files", json={"paths": [str(folder), str(folder / "notes.txt"), "/nope/x.jpg"]}).json()
    names = sorted(f["name"] for f in r["files"])
    assert names == ["one.HEIC", "two.png"]
    assert set(r["skipped"]) == {"notes.txt", "x.jpg"}
    heic = next(f for f in r["files"] if f["name"] == "one.HEIC")
    assert heic["format"] == "heic" and heic["width"] == 400

    t = client.get(f"/api/thumb/{heic['id']}?size=64")
    assert t.status_code == 200 and t.headers["content-type"] == "image/jpeg"

    out = folder / "out"
    out.mkdir()
    jid = client.post("/api/jobs", json={"ids": [f["id"] for f in r["files"]],
                                         "options": {"format": "jpg", "resize": "fit", "width": 200,
                                                     "height": 200, "out_dir": str(out)}}).json()["id"]
    v = wait(client, jid)
    assert v["done"] == 2 and all(it["status"] == "done" for it in v["items"])
    assert sorted(p.name for p in out.iterdir()) == ["one.jpg", "two.jpg"]
    res = v["items"][0]["out"]
    assert res["width"] == 200
    assert client.get(f"/api/thumb/{res['id']}").status_code == 200       # results can be previewed


def test_job_errors(client, folder: Path):
    bad = folder / "bad.jpg"
    bad.write_text("nope")
    fid = client.post("/api/files", json={"paths": [str(bad)]}).json()["files"][0]
    assert "error" in fid
    jid = client.post("/api/jobs", json={"ids": [fid["id"]], "options": {}}).json()["id"]
    assert wait(client, jid)["items"][0]["status"] == "error"
    r = client.post("/api/jobs", json={"ids": [fid["id"]], "options": {"format": "exe"}})
    assert r.status_code == 400 and r.json()["code"] == "bad_options"
    r = client.post("/api/jobs", json={"ids": [fid["id"]], "options": {"remove_bg": True}})
    assert r.status_code == 409 and r.json()["code"] == "model_missing"
    r = client.post("/api/jobs", json={"ids": [fid["id"]], "options": {"out_dir": str(folder / "missing")}})
    assert r.status_code == 400
    assert client.post("/api/jobs", json={"ids": ["unknown"], "options": {}}).status_code == 404


def test_only_known_files_are_served(client, folder: Path):
    assert client.get("/api/thumb/deadbeef").status_code == 404
    assert client.get("/api/file/deadbeef").status_code == 404
    assert client.post("/api/reveal", json={"id": "deadbeef"}).status_code == 404


def test_upload_fallback(client):
    import io
    buf = io.BytesIO()
    photo((50, 40)).save(buf, "PNG")
    r = client.post("/api/upload", files=[("files", ("up.png", buf.getvalue(), "image/png")),
                                          ("files", ("x.exe", b"MZ", "application/octet-stream"))],
                    headers={"X-Image-Tools": "1"}).json()
    assert [f["name"] for f in r["files"]] == ["up.png"] and r["skipped"] == ["x.exe"]
    assert r["files"][0]["uploaded"] is True


class _Server(http.server.ThreadingHTTPServer):
    pass


def test_model_download_checks_the_checksum(tmp_path):
    """A download that isn't the published model is rejected and nothing is installed."""
    body = b"not a model" * 1000

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = _Server(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        r = bgremove.Remover(tmp_path / "models", url=f"http://127.0.0.1:{srv.server_port}/m.onnx")
        r.start_download()
        for _ in range(100):
            if not r.downloading:
                break
            time.sleep(0.05)
        assert not r.installed and "checksum" in r.error
        assert not list((tmp_path / "models").glob("*.part"))
        assert hashlib.md5(body).hexdigest() != bgremove.MODEL_MD5
    finally:
        srv.shutdown()
