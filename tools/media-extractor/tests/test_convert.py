import os

import pytest

from conftest import duration, ffprobe, hw_family, hw_prores, run, streams

VIDEO_CASES = [
    # preset, encoder, video codec, audio codec, ext
    ("mp4-h264", "hardware", "h264", "aac", "mp4"),
    ("mp4-h264", "software", "h264", "aac", "mp4"),
    ("mp4-hevc", "hardware", "hevc", "aac", "mp4"),
    ("mp4-hevc", "software", "hevc", "aac", "mp4"),
    ("webm-vp9", None, "vp9", "opus", "webm"),
    ("mp4-av1", None, "av1", "aac", "mp4"),
    ("mov-prores", "hardware", "prores", "pcm_s16le", "mov"),
    ("mov-prores", "software", "prores", "pcm_s16le", "mov"),
]


@pytest.mark.parametrize("preset,encoder,vcodec,acodec,ext", VIDEO_CASES)
def test_video_presets(client, media, outdir, preset, encoder, vcodec, acodec, ext):
    if encoder == "hardware":
        fam = hw_family()
        if fam is None or (preset == "mov-prores" and not hw_prores()):
            pytest.skip("no hardware encoder for this preset on this machine")
    opts = {"preset": preset}
    if encoder:
        opts["encoder"] = encoder
    j = run(client, {"input": media["basic"], "op": "convert", "output_dir": outdir, "options": opts})
    out = j["output"]
    assert out.endswith("." + ext)
    assert os.path.basename(out) == ("basic (converted).mp4" if ext == "mp4" else f"basic.{ext}")
    v = streams(out, "video")
    a = streams(out, "audio")
    assert len(v) == 1 and v[0]["codec_name"] == vcodec
    assert len(a) == 1 and a[0]["codec_name"] == acodec
    assert abs(duration(out) - 3) < 0.15
    assert (v[0]["width"], v[0]["height"]) == (320, 240)
    if vcodec in ("h264", "hevc"):
        assert v[0]["pix_fmt"] == "yuv420p"
    if vcodec == "hevc":
        assert v[0]["codec_tag_string"] == "hvc1"
    want = "(hardware)" if encoder == "hardware" else "(software)"
    assert j["label"].endswith(want)
    assert j["progress"] == 100 and j["finished_at"] and j["input_size"] > 0


def test_faststart(client, media, outdir):
    j = run(client, {"input": media["basic"], "op": "convert", "output_dir": outdir,
                     "options": {"preset": "mp4-h264"}})
    with open(j["output"], "rb") as fh:
        head = fh.read(4096)
    assert head.find(b"moov") != -1 and (head.find(b"mdat") == -1 or head.find(b"moov") < head.find(b"mdat"))


def test_no_overwrite_naming(client, media, outdir):
    spec = {"input": media["basic"], "op": "convert", "output_dir": outdir, "options": {"preset": "webm-vp9"}}
    with open(os.path.join(outdir, "basic.webm"), "wb") as fh:
        fh.write(b"keep me")
    j1 = run(client, spec)
    j2 = run(client, spec)
    assert os.path.basename(j1["output"]) == "basic 2.webm"
    assert os.path.basename(j2["output"]) == "basic 3.webm"
    with open(os.path.join(outdir, "basic.webm"), "rb") as fh:
        assert fh.read() == b"keep me"


def test_same_folder_default(client, media, tmp_path):
    import shutil
    src = tmp_path / "clip.mp4"
    shutil.copy(media["basic"], src)
    j = run(client, {"input": str(src), "op": "convert", "options": {"preset": "mp4-hevc"}})
    assert j["output"] == os.path.realpath(str(tmp_path / "clip (converted).mp4"))


def test_noaudio_input(client, media, outdir):
    j = run(client, {"input": media["noaudio"], "op": "convert", "output_dir": outdir,
                     "options": {"preset": "mp4-h264"}})
    assert streams(j["output"], "audio") == []
    assert streams(j["output"], "video")[0]["codec_name"] == "h264"


def test_drop_audio_option(client, media, outdir):
    j = run(client, {"input": media["basic"], "op": "convert", "output_dir": outdir,
                     "options": {"preset": "mp4-h264", "audio": False}})
    assert streams(j["output"], "audio") == []


def test_height_fps_and_portrait(client, media, outdir):
    j = run(client, {"input": media["portrait"], "op": "convert", "output_dir": outdir,
                     "options": {"preset": "mp4-h264", "height": 360, "fps": 24}})
    v = streams(j["output"], "video")[0]
    assert (v["width"], v["height"]) == (360, 640)  # short side 360, aspect kept, even
    num, den = v["avg_frame_rate"].split("/")
    assert abs(int(num) / int(den) - 24) < 0.1
    assert "360p" in j["note"]


def test_rotated_input(client, media, outdir):
    j = run(client, {"input": media["rotated"], "op": "convert", "output_dir": outdir,
                     "options": {"preset": "mp4-h264", "encoder": "software"}})
    v = streams(j["output"], "video")[0]
    rot = [sd for sd in v.get("side_data_list", []) if "rotation" in sd]
    w, h = v["width"], v["height"]
    if rot and abs(int(rot[0]["rotation"])) % 180 == 90:
        w, h = h, w
    assert (w, h) == (240, 320)  # displayed portrait either way


def test_upscale_never(client, media, outdir):
    j = run(client, {"input": media["basic"], "op": "convert", "output_dir": outdir,
                     "options": {"preset": "mp4-h264", "height": 1080}})
    v = streams(j["output"], "video")[0]
    assert (v["width"], v["height"]) == (320, 240)


def test_weird_name(client, media, outdir):
    j = run(client, {"input": media["weird"], "op": "convert", "output_dir": outdir,
                     "options": {"preset": "mp4-hevc"}})
    assert os.path.basename(j["output"]) == "-dash ünïcode file 'q' (converted).mp4"
    assert streams(j["output"], "video")[0]["codec_name"] == "hevc"


def test_hdr_input(client, media, outdir):
    j = run(client, {"input": media["hdr"], "op": "convert", "output_dir": outdir,
                     "options": {"preset": "mp4-hevc"}})
    v = streams(j["output"], "video")[0]
    assert v["pix_fmt"] in ("yuv420p10le", "p010le") and v["profile"] == "Main 10"
    assert v.get("color_transfer") == "smpte2084"
    assert "HDR" in j["note"]
    j = run(client, {"input": media["hdr"], "op": "convert", "output_dir": outdir,
                     "options": {"preset": "mp4-h264"}})
    v = streams(j["output"], "video")[0]
    assert v["pix_fmt"] == "yuv420p" and v["codec_name"] == "h264"
    assert "tone mapping" in j["note"]


def test_quality_changes_size(client, media, outdir):
    lo = run(client, {"input": media["basic"], "op": "convert", "output_dir": outdir,
                      "options": {"preset": "mp4-h264", "encoder": "software", "quality": 20}})
    hi = run(client, {"input": media["basic"], "op": "convert", "output_dir": outdir,
                      "options": {"preset": "mp4-h264", "encoder": "software", "quality": 95}})
    assert hi["output_size"] > lo["output_size"] * 1.5


AUDIO_CASES = [
    ("mp3", "mp3", "mp3"), ("m4a-aac", "aac", "m4a"), ("opus", "opus", "opus"),
    ("flac", "flac", "flac"), ("wav", "pcm_s16le", "wav"), ("alac", "alac", "m4a"),
]


@pytest.mark.parametrize("preset,codec,ext", AUDIO_CASES)
def test_audio_presets(client, media, outdir, preset, codec, ext):
    j = run(client, {"input": media["wav"], "op": "convert", "output_dir": outdir, "options": {"preset": preset}})
    assert j["output"].endswith("." + ext)
    a = streams(j["output"], "audio")
    assert len(a) == 1 and a[0]["codec_name"] == codec
    assert streams(j["output"], "video") == []
    assert abs(duration(j["output"]) - 3) < 0.15


def test_audio_preset_options(client, media, outdir):
    j = run(client, {"input": media["wav"], "op": "convert", "output_dir": outdir,
                     "options": {"preset": "mp3", "bitrate": 128, "sample_rate": 44100}})
    a = streams(j["output"], "audio")[0]
    assert a["sample_rate"] == "44100" and abs(int(a["bit_rate"]) - 128000) < 5000


def test_audio_preset_from_video(client, media, outdir):
    j = run(client, {"input": media["basic"], "op": "convert", "output_dir": outdir, "options": {"preset": "flac"}})
    assert streams(j["output"], "video") == [] and streams(j["output"], "audio")[0]["codec_name"] == "flac"


def test_video_preset_on_audio_is_job_error(client, media, outdir):
    j = run(client, {"input": media["wav"], "op": "convert", "output_dir": outdir,
                     "options": {"preset": "mp4-h264"}}, ok=False)
    assert j["status"] == "error" and "audio preset" in j["error"]


def test_remux(client, media, outdir):
    j = run(client, {"input": media["basic"], "op": "convert", "output_dir": outdir, "options": {"preset": "remux-mkv"}})
    assert j["output"].endswith("basic.mkv")
    assert streams(j["output"], "video")[0]["codec_name"] == "h264"
    assert streams(j["output"], "audio")[0]["codec_name"] == "aac"
    j2 = run(client, {"input": j["output"], "op": "convert", "output_dir": outdir, "options": {"preset": "remux-mp4"}})
    assert j2["output"].endswith("basic.mp4") and abs(duration(j2["output"]) - 3) < 0.1
    assert "mp4" in ffprobe(j2["output"])["format"]["format_name"]


def test_remux_incompatible(client, media, outdir):
    j = run(client, {"input": media["vp8"], "op": "convert", "output_dir": outdir,
                     "options": {"preset": "remux-mp4"}}, ok=False)
    assert j["status"] == "error" and "VP8" in j["error"] and "MKV" in j["error"]
    assert os.listdir(outdir) == []


def test_ffmpeg_error_is_short(client, media, outdir, tmp_path):
    # Truncated file: probes OK-ish but fails to decode → readable one-line error, no partial output.
    with open(media["basic"], "rb") as fh:
        data = fh.read()
    bad = tmp_path / "broken.mp4"
    bad.write_bytes(data[: len(data) // 3])
    j = run(client, {"input": str(bad), "op": "convert", "output_dir": outdir,
                     "options": {"preset": "mp4-h264"}}, ok=False)
    if j["status"] == "error":
        assert "\n" not in j["error"] and len(j["error"]) <= 300
    assert not [n for n in os.listdir(outdir) if ".part." in n]


def test_case_insensitive_no_overwrite(client, media, outdir):
    # "BASIC.webm" exists: on Windows and (default) macOS that is the same name as "basic.webm".
    with open(os.path.join(outdir, "BASIC.webm"), "wb") as fh:
        fh.write(b"keep me")
    j = run(client, {"input": media["basic"], "op": "convert", "output_dir": outdir,
                     "options": {"preset": "webm-vp9"}})
    names = sorted(os.listdir(outdir))
    with open(os.path.join(outdir, "BASIC.webm"), "rb") as fh:
        assert fh.read() == b"keep me"
    assert os.path.basename(j["output"]) in ("basic.webm", "basic 2.webm") and len(names) == 2


def test_output_name_reserved_on_windows(client, media, tmp_path):
    import shutil
    src = tmp_path / "con.mp4"   # can't exist on Windows, but can arrive from a Mac/Linux disk
    if os.name == "nt":
        pytest.skip("Windows can't create con.mp4")
    shutil.copy(media["basic"], src)
    j = run(client, {"input": str(src), "op": "audio", "output_dir": str(tmp_path), "options": {"format": "copy"}})
    assert os.path.basename(j["output"]) == "_con.m4a"
