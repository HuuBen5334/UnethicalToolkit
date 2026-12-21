# Third-party components

Workbench itself is licensed under the **GNU Affero General Public License v3.0** (see
[LICENSE](LICENSE)). It is AGPL because the PDF Editor uses PyMuPDF (AGPL-3.0); everything else
it uses is under licences compatible with that.

Workbench uses third-party software in three ways, and only the first is part of what you
download from the Releases page:

1. **Bundled** in `Workbench-mac.zip` / `Workbench-Setup.exe`.
2. **Installed on first launch** of a tool: the bundled `uv` downloads a Python and the
   tool's pinned Python packages (from python.org builds and PyPI) into your own data folder
   (macOS `~/Library/Application Support/Workbench`, Windows `%LOCALAPPDATA%\Workbench`).
3. **Downloaded by a tool when it first needs it**, or **installed by you** (optional).

The exact package versions are in each tool's `requirements.txt` (`tools/<id>/requirements.txt`).
Each package's own licence file is installed with it.

## 1. Bundled

| Component | Used by | Licence | Notes |
|---|---|---|---|
| [uv](https://github.com/astral-sh/uv) (Astral) | both apps | MIT OR Apache-2.0 | `Workbench.app/Contents/Resources/bin/uv`, Windows `bin\uv.exe` |
| [PDF.js](https://github.com/mozilla/pdf.js) (Mozilla) | PDF Editor | Apache-2.0 | vendored in `tools/pdf-editor/app/static/pdfjs/` with its licence files |
| ├ PDFium JBIG2 decoder (wasm) | PDF Editor | BSD-3-Clause | `pdfjs/web/wasm/LICENSE_JBIG2`, `LICENSE_PDFJS_JBIG2` (Apache-2.0) |
| ├ OpenJPEG (wasm) | PDF Editor | BSD-2-Clause | `pdfjs/web/wasm/LICENSE_OPENJPEG`, `LICENSE_PDFJS_OPENJPEG` |
| ├ QuickJS (wasm) | PDF Editor | MIT | `pdfjs/web/wasm/LICENSE_QUICKJS`, `LICENSE_PDFJS_QUICKJS` |
| ├ qcms (wasm) | PDF Editor | MIT | `pdfjs/web/wasm/LICENSE_QCMS`, `LICENSE_PDFJS_QCMS` |
| └ ICC colour profile | PDF Editor | CC0-1.0 | `pdfjs/web/iccs/LICENSE` |
| [React](https://react.dev) / React DOM | Media Extractor page | MIT | compiled into `tools/media-extractor/web/dist` |
| [Tailwind CSS](https://tailwindcss.com) | Media Extractor page | MIT | generated CSS in `web/dist` |
| Other npm packages in `tools/media-extractor/web/package-lock.json` | Media Extractor page | see each package (MIT unless stated) | only what Vite bundles into `web/dist` ships |
| [Microsoft Edge WebView2 SDK](https://www.nuget.org/packages/Microsoft.Web.WebView2) | Windows app | BSD-3-Clause | `Microsoft.Web.WebView2.*.dll`, `WebView2Loader.dll`; the WebView2 *Runtime* is part of Windows |
| [Inno Setup](https://jrsoftware.org/isinfo.php) | Windows installer | Inno Setup licence (permissive) | only the installer/uninstaller stub, if the installer is built with Inno Setup |

The macOS app uses the system's AppKit, WebKit and PDFKit; the Windows app uses .NET Framework
and WebView2 from Windows. These are not redistributed.

## 2. Installed on first launch (not in the download)

| Component | Used by | Licence |
|---|---|---|
| CPython 3.12 ([python-build-standalone](https://github.com/astral-sh/python-build-standalone), via uv) | all tools | PSF-2.0 (bundles OpenSSL Apache-2.0, SQLite public domain, zlib, libffi MIT, …) |
| [PyMuPDF](https://github.com/pymupdf/PyMuPDF) (`pymupdf`) | PDF Editor | **AGPL-3.0** (or Artifex commercial) |
| [pdf2docx](https://github.com/ArtifexSoftware/pdf2docx) | PDF Editor | MIT (upstream repository and PyPI) |
| [pikepdf](https://github.com/pikepdf/pikepdf) (with QPDF, Apache-2.0) | PDF Editor | MPL-2.0 |
| [OCRmyPDF](https://github.com/ocrmypdf/OCRmyPDF) | PDF Editor | MPL-2.0 |
| img2pdf, fpdf2 (via OCRmyPDF) | PDF Editor | LGPL-3.0 |
| pdfminer.six, pdf2docx's fire / opencv-python-headless | PDF Editor | MIT / Apache-2.0 / Apache-2.0 |
| fontTools, uharfbuzz, pypdfium2 | PDF Editor | MIT / Apache-2.0 / BSD-3-Clause AND Apache-2.0 |
| Pillow | PDF Editor, Media Extractor, Image Tools | MIT-CMU |
| [pillow-heif](https://github.com/bigcat88/pillow_heif) (bundles libheif LGPL-3.0, libde265 LGPL-3.0, x265 GPL-2.0-or-later, aom BSD-2-Clause) | Image Tools (HEIC) | BSD-3-Clause |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime) (with flatbuffers, protobuf, sympy, coloredlogs) | Image Tools (background removal) | MIT / Apache-2.0 / BSD-3-Clause / BSD-3-Clause / MIT |
| onnxruntime, pymupdf4llm, pymupdf-layout (pulled in by recent PyMuPDF) | PDF Editor | MIT / see package / see package — **check before each release** |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp), yt-dlp-ejs | Media Extractor | Unlicense / Unlicense AND MIT AND ISC |
| mutagen (via yt-dlp) | Media Extractor | GPL-2.0-or-later |
| pycryptodomex, websockets, brotli, requests, urllib3 (via yt-dlp) | Media Extractor | BSD + public domain / BSD-3-Clause / MIT / Apache-2.0 / MIT |
| [deno](https://pypi.org/project/deno/) (the Deno runtime, as yt-dlp's JavaScript runtime) | Media Extractor | MIT |
| python-multipart | Media Extractor | Apache-2.0 |
| pypdf, python-docx, lxml, numpy | Doc Chat (lxml, numpy also PDF Editor) | BSD-3-Clause / MIT / BSD-3-Clause / BSD-3-Clause (+ bundled 0BSD, MIT, Zlib, CC0) |
| [FastAPI](https://github.com/fastapi/fastapi), Starlette, Pydantic, Uvicorn, AnyIO, h11 | all tools | MIT / BSD-3-Clause / MIT / BSD-3-Clause / MIT / MIT |
| httpx, httpcore, idna, click, certifi | all tools | BSD-3-Clause ×4 / MPL-2.0 (certifi) |
| colorama (Windows only), typing-extensions, opentelemetry-api | all tools | BSD-3-Clause / PSF-2.0 / Apache-2.0 |

Other transitive packages (for example attrs, rich, pygments, jsonschema, networkx, psutil,
protobuf, pyyaml, tabulate, cryptography, cffi) are under MIT, BSD, Apache-2.0 or similar
permissive licences; see `requirements.txt` for the exact set and each package's metadata.

## 3. Downloaded by a tool when needed, or installed by you

| Component | Used by | Licence | How it gets there |
|---|---|---|---|
| [FFmpeg](https://ffmpeg.org) / ffprobe | Media Extractor | LGPL-2.1-or-later; the static builds used are GPL-3.0-or-later builds | A Homebrew/PATH ffmpeg is used if present; otherwise a pinned static build is downloaded into the data folder on first need (macOS: ffmpeg.martin-riedl.de; Windows: gyan.dev or BtbN FFmpeg-Builds). Not redistributed by this project. |
| [BiRefNet](https://github.com/ZhengPeng7/BiRefNet) general-lite model (ONNX export from [rembg](https://github.com/danielgatis/rembg)'s releases) | Image Tools (background removal) | MIT | Downloaded into the data folder when you click **Download model**; checked against its published MD5 and a pinned SHA-256. Not redistributed by this project. |
| [Ollama](https://ollama.com) | Doc Chat | MIT | Installed by you from ollama.com; models are pulled on first use, each under its own licence |
| [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) | PDF Editor (OCR) | Apache-2.0 | Optional, installed by you |
| [Ghostscript](https://www.ghostscript.com) | PDF Editor (compress / OCR) | AGPL-3.0 (or Artifex commercial) | Optional, installed by you |

## Source code

The complete source of Workbench, including the build scripts that produce the release
files, is in this repository. Under the AGPL, if you run a modified version of a tool for
users over a network, you must offer them its source.
