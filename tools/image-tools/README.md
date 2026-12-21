# Image Tools

Batch image processing for Workbench, all on this computer:

- **Convert**: HEIC/HEIF, JPG, PNG, WebP, AVIF, GIF, TIFF, BMP in; JPG, PNG, WebP, HEIC, AVIF, GIF, TIFF, BMP out.
- **Resize**: fit inside W×H, exact size (crop to fill), width, height or percent; small images aren't enlarged unless asked.
- **Compress**: quality, or "under N KB each" (highest quality that fits); PNG colour reduction (256/128/64).
- **Metadata**: kept by default (orientation is applied); optionally removed (location, camera, date). Colour profiles are kept.
- **Remove background**: BiRefNet general-lite (MIT), run with ONNX Runtime on the CPU. The model (224 MB) downloads
  once into the data folder when you click **Download model**, and is checked against its MD5 and a pinned SHA-256.
- Results go next to the originals or into a chosen folder, with an optional name suffix. Nothing is ever overwritten:
  a number is added instead. Animated GIF/WebP keep their frames when the output format can hold them.

Run on its own: `python -m app.server` (port from `PORT`, default 47654; data in `WORKBENCH_DATA_DIR`).
In a plain browser, images are uploaded and results go to Downloads unless a folder is typed.

Tests: `uv pip install -r requirements.txt -r requirements-dev.txt && python -m pytest -q`
