"""Background removal with BiRefNet (general, lite: Swin-T backbone, MIT licence), run
locally with ONNX Runtime on the CPU. The model (224 MB) is downloaded once, when the
user asks, into DATA/models and checked against its published checksum."""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image

log = logging.getLogger("image-tools.bg")

MODEL_NAME = "birefnet-general-lite.onnx"
MODEL_URL = ("https://github.com/danielgatis/rembg/releases/download/v0.0.0/"
             "BiRefNet-general-bb_swin_v1_tiny-epoch_232.onnx")
MODEL_SIZE = 224_005_088
MODEL_MD5 = "4fab47adc4ff364be1713e97b7e66334"          # as published by rembg
MODEL_SHA256 = "5600024376f572a557870a5eb0afb1e5961636bef4e1e22132025467d0f03333"
INPUT = 1024
MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)

try:
    import onnxruntime as ort

    RUNTIME = True
except Exception as e:  # pragma: no cover
    log.warning("onnxruntime unavailable: %s", e)
    ort = None
    RUNTIME = False


class Remover:
    def __init__(self, models_dir: Path, url: str = MODEL_URL):
        self.dir = models_dir
        self.path = models_dir / MODEL_NAME
        self.url = url
        self._session = None
        self._load_lock = threading.Lock()
        self._run_lock = threading.Lock()       # one inference at a time: it uses every core
        self._dl_lock = threading.Lock()
        self.downloading = False
        self.received = 0
        self.total = MODEL_SIZE
        self.error = ""
        self._cancel = threading.Event()

    # ---- state

    @property
    def installed(self) -> bool:
        return self.path.is_file()

    def status(self) -> dict:
        return {"available": RUNTIME, "installed": self.installed, "downloading": self.downloading,
                "received": self.received, "total": self.total, "error": self.error, "size": MODEL_SIZE}

    # ---- download

    def start_download(self) -> None:
        with self._dl_lock:
            if self.downloading or self.installed:
                return
            self.downloading, self.received, self.error = True, 0, ""
            self._cancel.clear()
        threading.Thread(target=self._download, daemon=True, name="model-download").start()

    def cancel_download(self) -> None:
        self._cancel.set()

    def _download(self) -> None:
        part = self.path.with_suffix(".part")
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            md5, sha = hashlib.md5(), hashlib.sha256()
            req = urllib.request.Request(self.url, headers={"User-Agent": "Workbench-ImageTools"})
            with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
                self.total = int(r.headers.get("Content-Length") or MODEL_SIZE)
                while True:
                    if self._cancel.is_set():
                        raise InterruptedError
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    md5.update(chunk)
                    sha.update(chunk)
                    self.received += len(chunk)
            if md5.hexdigest() != MODEL_MD5 or (MODEL_SHA256 and sha.hexdigest() != MODEL_SHA256):
                raise ValueError("the download doesn't match the published checksum")
            os.replace(part, self.path)
            log.info("model installed: %s (sha256 %s)", self.path, sha.hexdigest())
        except InterruptedError:
            self.error = ""
        except Exception as e:
            log.warning("model download failed: %s", e)
            self.error = f"Download failed: {e}"
        finally:
            part.unlink(missing_ok=True)
            self.downloading = False

    def delete(self) -> None:
        with self._load_lock:
            self._session = None
            self.path.unlink(missing_ok=True)

    # ---- inference

    def _get_session(self):
        with self._load_lock:
            if self._session is None:
                if not RUNTIME:
                    raise RuntimeError("ONNX Runtime isn't available on this computer.")
                if not self.installed:
                    raise RuntimeError("Download the background-removal model first.")
                so = ort.SessionOptions()
                so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
                so.log_severity_level = 3
                self._session = ort.InferenceSession(str(self.path), so, providers=["CPUExecutionProvider"])
            return self._session

    def mask(self, im: Image.Image) -> Image.Image:
        """An L-mode mask the size of `im`: 255 = subject, 0 = background."""
        sess = self._get_session()
        rgb = im.convert("RGB").resize((INPUT, INPUT), Image.Resampling.BILINEAR)
        x = (np.asarray(rgb, dtype=np.float32) / 255.0 - MEAN) / STD
        x = x.transpose(2, 0, 1)[None].astype(np.float32)
        with self._run_lock:
            out = sess.run(None, {sess.get_inputs()[0].name: x})[0]
        pred = 1.0 / (1.0 + np.exp(-out[0, 0]))
        m = Image.fromarray(np.clip(pred * 255.0 + 0.5, 0, 255).astype(np.uint8), "L")
        return m.resize(im.size, Image.Resampling.LANCZOS)

    def __call__(self, im: Image.Image) -> Image.Image:
        """`im` with its background made transparent (RGBA)."""
        mask = self.mask(im)
        out = im.convert("RGBA")
        if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
            from PIL import ImageChops
            mask = ImageChops.multiply(mask, out.getchannel("A"))
        out.putalpha(mask)
        return out
