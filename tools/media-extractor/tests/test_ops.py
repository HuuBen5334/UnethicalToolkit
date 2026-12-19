import os
import time

import pytest

from conftest import duration, ffprobe, run, streams, submit, wait

MB = 1024 * 1024


def read(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


# ---------------------------------------------------------------- trim

def test_trim_fast(client, media, outdir):
    j = run(client, {"input": media["basic"], "op": "trim", "output_dir": outdir,
                     "start": 1.0, "end": 2.5, "options": {"mode": "fast"}})
    assert os.path.basename(j["output"]) == "basic (trim).mp4"
    d = duration(j["output"])
    assert 1.4 <= d <= 2.6  # cuts on keyframes (GOP 1 s)
    assert streams(j["output"], "video")[0]["codec_name"] == "h264"
    assert streams(j["output"], "audio")[0]["codec_name"] == "aac"
    assert j["label"] == "Trim (fast)"


def test_trim_precise(client, media, outdir):
    j = run(client, {"input": media["basic"], "op": "trim", "output_dir": outdir,
                     "start": 0.5, "end": 2.0, "options": {"mode": "precise"}})
    d = duration(j["output"])
    assert abs(d - 1.5) < 0.08, d
    v = streams(j["output"], "video")[0]
    assert v["codec_name"] == "h264" and int(v["nb_frames"]) == 45
    assert streams(j["output"], "audio")[0]["codec_name"] == "aac"


def test_trim_end_only_and_audio(client, media, outdir):
    j = run(client, {"input": media["wav"], "op": "trim", "output_dir": outdir, "end": 1.25,
                     "options": {"mode": "precise"}})
    assert j["output"].endswith("tone (trim).wav") and abs(duration(j["output"]) - 1.25) < 0.02
    j = run(client, {"input": media["hdr"], "op": "trim", "output_dir": outdir, "start": 0.5,
                     "options": {"mode": "precise"}})
    v = streams(j["output"], "video")[0]
    assert v["codec_name"] == "hevc" and v["pix_fmt"] == "yuv420p10le" and abs(duration(j["output"]) - 1.5) < 0.1


def test_every_op_honours_range(client, media, outdir):
    j = run(client, {"input": media["basic"], "op": "convert", "output_dir": outdir, "start": 1, "end": 2,
                     "options": {"preset": "mp4-h264"}})
    assert abs(duration(j["output"]) - 1.0) < 0.1


# ---------------------------------------------------------------- audio extract

def test_audio_copy(client, media, outdir):
    j = run(client, {"input": media["basic"], "op": "audio", "output_dir": outdir, "options": {"format": "copy"}})
    assert j["output"].endswith("basic.m4a")
    a = streams(j["output"], "audio")
    assert a[0]["codec_name"] == "aac" and streams(j["output"], "video") == []
    src = streams(media["basic"], "audio")[0]
    assert a[0]["bit_rate"][:2] == src["bit_rate"][:2]  # not re-encoded


def test_audio_copy_same_ext_gets_suffix(client, media, outdir):
    j = run(client, {"input": media["m4a"], "op": "audio", "output_dir": outdir, "options": {"format": "copy"}})
    assert os.path.basename(j["output"]) == "tone (audio).m4a"


def test_audio_copy_other_codec_mka(client, media, outdir):
    j = run(client, {"input": media["wav"], "op": "audio", "output_dir": outdir})
    assert j["output"].endswith(".mka") and streams(j["output"], "audio")[0]["codec_name"] == "pcm_s16le"


def test_audio_convert(client, media, outdir):
    j = run(client, {"input": media["basic"], "op": "audio", "output_dir": outdir, "start": 0.5, "end": 2.5,
                     "options": {"format": "mp3", "bitrate": 192}})
    a = streams(j["output"], "audio")[0]
    assert a["codec_name"] == "mp3" and abs(duration(j["output"]) - 2.0) < 0.1


def test_audio_from_silent_video_is_error(client, media, outdir):
    j = run(client, {"input": media["noaudio"], "op": "audio", "output_dir": outdir}, ok=False)
    assert j["status"] == "error" and "no audio" in j["error"].lower()


def test_audio_bad_format(client, media, outdir):
    r = client.post("/api/jobs", json={"jobs": [{"input": media["basic"], "op": "audio", "output_dir": outdir,
                                                 "options": {"format": "mp4-h264"}}]})
    assert r.status_code == 400


# ---------------------------------------------------------------- gif / webp / mp4 loop

def test_gif_high(client, media, outdir):
    j = run(client, {"input": media["basic"], "op": "gif", "output_dir": outdir,
                     "options": {"format": "gif", "fps": 10, "width": 200}})
    assert os.path.basename(j["output"]) == "basic.gif"
    v = streams(j["output"], "video")[0]
    assert v["codec_name"] == "gif" and v["width"] == 200 and v["height"] == 150
    assert abs(duration(j["output"]) - 3) < 0.2
    assert b"NETSCAPE2.0" in read(j["output"])  # loops


def test_gif_small_no_loop(client, media, outdir):
    hi = run(client, {"input": media["basic"], "op": "gif", "output_dir": outdir, "options": {"quality": "high"}})
    sm = run(client, {"input": media["basic"], "op": "gif", "output_dir": outdir,
                      "options": {"quality": "small", "loop": False}})
    assert sm["output_size"] < hi["output_size"]
    assert b"NETSCAPE2.0" not in read(sm["output"])
    assert streams(hi["output"], "video")[0]["width"] == 320  # 480 default, never upscales


@pytest.mark.parametrize("engine", ["ffmpeg", "pillow"])
def test_webp(client, media, outdir, monkeypatch, engine):
    from server.mediaconv import plans
    if engine == "ffmpeg" and not plans.has_encoder("libwebp_anim"):
        pytest.skip("this ffmpeg has no libwebp_anim")
    if engine == "pillow":
        monkeypatch.setattr(plans, "has_encoder", lambda name: False if name == "libwebp_anim" else True)
    j = run(client, {"input": media["basic"], "op": "gif", "output_dir": outdir, "start": 0.5, "end": 2.5,
                     "options": {"format": "webp", "width": 160}})
    data = read(j["output"])
    assert j["output"].endswith("basic.webp")
    assert data[:4] == b"RIFF" and data[8:12] == b"WEBP" and b"ANIM" in data[:200] and data.count(b"ANMF") == 30
    gif = run(client, {"input": media["basic"], "op": "gif", "output_dir": outdir, "start": 0.5, "end": 2.5,
                       "options": {"format": "gif", "width": 160}})
    assert j["output_size"] < gif["output_size"]


def test_webp_no_loop_pillow(client, media, outdir, monkeypatch):
    from PIL import Image

    from server.mediaconv import plans
    monkeypatch.setattr(plans, "has_encoder", lambda name: name != "libwebp_anim")
    j = run(client, {"input": media["basic"], "op": "gif", "output_dir": outdir, "end": 1,
                     "options": {"format": "webp", "width": 64, "fps": 10, "loop": False}})
    with Image.open(j["output"]) as im:
        assert im.n_frames == 10 and im.info.get("loop") == 1 and im.size[0] == 64


def test_loop_mp4(client, media, outdir):
    j = run(client, {"input": media["basic"], "op": "gif", "output_dir": outdir,
                     "options": {"format": "mp4", "width": 201}})
    v = streams(j["output"], "video")
    assert v[0]["codec_name"] == "h264" and v[0]["width"] in (200, 202) and v[0]["height"] % 2 == 0
    assert streams(j["output"], "audio") == []


def test_gif_too_long(client, media, outdir):
    r = client.post("/api/jobs", json={"jobs": [{"input": media["long"], "op": "gif", "output_dir": outdir}]})
    assert r.status_code == 400 and "trim" in r.json()["message"]
    j = run(client, {"input": media["long"], "op": "gif", "output_dir": outdir, "start": 10, "end": 20,
                     "options": {"width": 64}})
    assert abs(duration(j["output"]) - 10) < 0.3


# ---------------------------------------------------------------- compress

@pytest.mark.parametrize("target", [10, 4])
def test_compress_accuracy(client, big, outdir, target):
    j = run(client, {"input": big, "op": "compress", "output_dir": outdir, "options": {"target_mb": target}})
    size = os.path.getsize(j["output"])
    assert size <= target * MB, size
    assert size >= 0.85 * target * MB, size
    assert os.path.basename(j["output"]) == f"big clip ({target} MB).mp4"
    v = streams(j["output"], "video")[0]
    assert v["codec_name"] == "h264" and streams(j["output"], "audio")
    assert abs(duration(j["output"]) - 30) < 0.2
    assert v["height"] < 1080 and "Downscaled" in j["note"]  # 10 MB/30 s is too little for 1080p
    print(f"\ncompress {target} MB → {size / MB:.2f} MB ({size / (target * MB):.1%}) {v['width']}x{v['height']} note={j['note']}")


def test_compress_hevc_trimmed(client, big, outdir):
    j = run(client, {"input": big, "op": "compress", "output_dir": outdir, "start": 5, "end": 15,
                     "options": {"target_mb": 5, "preset": "mp4-hevc"}})
    size = os.path.getsize(j["output"])
    assert 0.85 * 5 * MB <= size <= 5 * MB, size
    v = streams(j["output"], "video")[0]
    assert v["codec_name"] == "hevc" and v["codec_tag_string"] == "hvc1"
    assert abs(duration(j["output"]) - 10) < 0.2


def test_compress_progress_spans_passes(client, big, outdir):
    jobs = submit(client, {"input": big, "op": "compress", "output_dir": outdir, "end": 10,
                           "options": {"target_mb": 3}})["jobs"]
    seen = []
    while True:
        j = client.get(f"/api/jobs/{jobs[0]['id']}").json()
        if j["status"] == "running":
            seen.append((j["stage"], j["progress"], j["speed"], j["eta"]))
        if j["status"] not in ("queued", "running"):
            break
        time.sleep(0.05)
    assert j["status"] == "done", j
    stages = {s for s, *_ in seen}
    assert "Pass 1 of 2" in stages and any(s and s.startswith("Pass 2 of 2") for s in stages), stages
    p1 = [p for s, p, *_ in seen if s == "Pass 1 of 2"]
    p2 = [p for s, p, *_ in seen if s and s.startswith("Pass 2")]
    assert max(p1) <= 35.1 and (not p2 or min(p2) >= 34.9)
    assert any(sp for _, _, sp, _ in seen) and any(e is not None for *_, e in seen)


def test_compress_impossible(client, big, outdir):
    r = client.post("/api/jobs", json={"jobs": [{"input": big, "op": "compress", "output_dir": outdir,
                                                 "options": {"target_mb": 0.2}}]})
    assert r.status_code == 400
    msg = r.json()["message"]
    assert "smallest feasible" in msg and "big clip.mp4" in msg
    assert os.listdir(outdir) == []


def test_compress_needs_video(client, media, outdir):
    j = run(client, {"input": media["wav"], "op": "compress", "output_dir": outdir,
                     "options": {"target_mb": 1}}, ok=False)
    assert j["status"] == "error"


# ---------------------------------------------------------------- cancel / batch

def test_cancel_running(client, big, outdir):
    jobs = submit(client, {"input": big, "op": "convert", "output_dir": outdir,
                           "options": {"preset": "mp4-av1", "quality": 95}})["jobs"]
    jid = jobs[0]["id"]
    t0 = time.time()
    while time.time() - t0 < 30:
        j = client.get(f"/api/jobs/{jid}").json()
        if j["status"] == "running" and j["progress"] > 0:
            break
        time.sleep(0.1)
    assert any(".part." in n for n in os.listdir(outdir))
    from server.mediaconv.app import manager
    procs = list(manager.jobs[jid].procs)
    assert procs and all(p.returncode is None for p in procs)
    r = client.delete(f"/api/jobs/{jid}")
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert os.listdir(outdir) == []  # partial removed, nothing committed
    assert all(p.returncode is not None for p in procs), "ffmpeg still running"
    assert not manager.jobs[jid].procs


def test_cancel_queued_and_clear(client, big, media, outdir):
    # sw queue is 1 wide: the 2nd software job waits.
    jobs = submit(client,
                  {"input": big, "op": "convert", "output_dir": outdir,
                   "options": {"preset": "mp4-h264", "encoder": "software", "quality": 100}},
                  {"input": media["basic"], "op": "convert", "output_dir": outdir,
                   "options": {"preset": "mp4-h264", "encoder": "software"}})["jobs"]
    time.sleep(0.5)
    a, b = (client.get(f"/api/jobs/{j['id']}").json() for j in jobs)
    assert a["status"] == "running" and b["status"] == "queued"
    assert client.delete(f"/api/jobs/{b['id']}").json()["status"] == "cancelled"
    assert client.delete(f"/api/jobs/{a['id']}").json()["status"] == "cancelled"
    assert os.listdir(outdir) == []
    client.post("/api/jobs/clear")
    ids = {j["id"] for j in client.get("/api/jobs").json()["jobs"]}
    assert a["id"] not in ids and b["id"] not in ids


def test_batch_concurrency(client, media, outdir, tmp_path):
    import shutil
    srcs = []
    for i in range(5):
        p = tmp_path / f"in{i}.mp4"
        shutil.copy(media["basic"], p)
        srcs.append(str(p))
    hw = [{"input": s, "op": "convert", "output_dir": outdir, "options": {"preset": "mp4-hevc", "quality": 100}}
          for s in srcs]
    aud = [{"input": s, "op": "audio", "output_dir": outdir, "options": {"format": "flac"}} for s in srcs]
    jobs = submit(client, *hw, *aud)["jobs"]
    ids = [j["id"] for j in jobs]
    max_hw = max_light = 0
    while True:
        js = {j["id"]: j for j in client.get("/api/jobs").json()["jobs"]}
        cur = [js[i] for i in ids]
        max_hw = max(max_hw, sum(1 for j in cur[:5] if j["status"] == "running"))
        max_light = max(max_light, sum(1 for j in cur[5:] if j["status"] == "running"))
        if all(j["status"] not in ("queued", "running") for j in cur):
            break
        time.sleep(0.01)
    assert all(j["status"] == "done" for j in cur), [j["error"] for j in cur]
    assert max_hw <= 2 and max_light <= 4
    assert len([n for n in os.listdir(outdir) if n.endswith(".mp4")]) == 5
    assert len([n for n in os.listdir(outdir) if n.endswith(".flac")]) == 5
    listed = client.get("/api/jobs").json()["jobs"]
    assert listed[0]["created_at"] >= listed[-1]["created_at"]  # newest first
