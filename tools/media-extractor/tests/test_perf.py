"""Opt-in perf check: CONVERTER_PERF=1 pytest tests/test_perf.py -s"""
import os
import time

import pytest

from conftest import _TMP, duration, ff, run, streams

pytestmark = pytest.mark.skipif(not os.environ.get("CONVERTER_PERF"), reason="set CONVERTER_PERF=1")


def test_hw_vs_sw_h264_1080p60s(client, outdir):
    from conftest import hw_family
    if hw_family() is None:
        pytest.skip("no hardware encoder")
    src = str(_TMP / "perf 1080p.mp4")
    ff("-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=60,noise=alls=8:allf=t",
       "-f", "lavfi", "-i", "sine=duration=60", "-c:v", "libx264", "-preset", "ultrafast", "-b:v", "15M",
       "-c:a", "aac", "-shortest", src)
    res = {}
    for enc in ("hardware", "software"):
        t0 = time.time()
        j = run(client, {"input": src, "op": "convert", "output_dir": outdir,
                         "options": {"preset": "mp4-h264", "encoder": enc}})
        res[enc] = (time.time() - t0, j["output_size"])
        assert abs(duration(j["output"]) - 60) < 0.2 and streams(j["output"], "video")[0]["height"] == 1080
    for enc, (t, size) in res.items():
        print(f"\n{enc:9s} H.264 1080p 60 s: {t:5.1f} s ({60 / t:4.1f}x realtime), {size / 1e6:5.1f} MB")
