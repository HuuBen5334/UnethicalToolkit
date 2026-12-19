# Media Extractor

A Workbench tool with two tabs:

- **Download**: saves a video link as MP3 audio or MP4 video (yt-dlp; quality picker).
- **Convert**: converts, compresses to a target size, trims, extracts audio or makes
  GIF/WebP/looping MP4 from files on this computer (ffmpeg; batch queue with progress,
  cancel, hardware encoding where available). Never overwrites a file.

Everything runs locally in one Python process on `127.0.0.1:47652`. No accounts.

## ffmpeg, deno and hardware encoding

- **ffmpeg/ffprobe**: a system ffmpeg is used if there is one (macOS: Homebrew first, then
  PATH). Otherwise, on first launch, a pinned static build (sha256-checked) is downloaded
  into `WORKBENCH_BIN_DIR` in the background, and the page shows the progress: macOS from
  ffmpeg.martin-riedl.de, Windows from FFmpeg-Builds (fallback: gyan.dev). See
  `server/ffbin.py`. On Linux, install ffmpeg with the package manager.
- **deno** (yt-dlp's JavaScript runtime) comes from the `deno` PyPI package.
- **Hardware**: VideoToolbox on macOS; on Windows NVENC, Quick Sync or AMF when ffmpeg
  lists them and a tiny test encode works (checked once per run). Otherwise software.
  `MEDIA_EXTRACTOR_HW=off` forces software.
- Animated WebP uses ffmpeg's libwebp when the build has it, else Pillow.

## Run on its own

```sh
cd tools/media-extractor
uv venv --python 3.12 .venv
uv pip install --python .venv -r requirements.txt
(cd web && npm ci && npm run build)       # the page, into web/dist (needs Node.js)
.venv/bin/python -m server                 # Windows: .venv\Scripts\python -m server
```

Then open http://127.0.0.1:47652/. Data goes to `WORKBENCH_DATA_DIR`, or when that's unset
to the Workbench data folder (`~/Library/Application Support/Workbench/data/media-extractor`
on macOS, `%LOCALAPPDATA%\Workbench\data\media-extractor` on Windows).

Page development: start the server with `MEDIA_EXTRACTOR_EXTRA_ORIGINS=http://localhost:5173`,
then `cd web && npm run dev` (Vite proxies `/api` to the server).

Other environment settings: `PORT`, `MEDIA_EXTRACTOR_DOWNLOADS_DIR`,
`MEDIA_EXTRACTOR_FFMPEG` + `MEDIA_EXTRACTOR_FFPROBE`, `MEDIA_EXTRACTOR_NO_FFMPEG_DOWNLOAD=1`,
`MEDIA_EXTRACTOR_DIST`.

## Test

```sh
uv pip install --python .venv -r requirements-dev.txt
.venv/bin/python -m pytest tests -q
```

Tests make synthetic media with the ffmpeg the tool resolves (downloading the pinned build
if the machine has none; `MEDIA_EXTRACTOR_TEST_BIN_DIR` keeps it between runs). yt-dlp is
mocked, so no network is needed otherwise. Hardware-encoder tests are skipped where there is
none. Opt-in perf check: `CONVERTER_PERF=1 pytest tests/test_perf.py -s`.

## Layout

```
tool.json              Workbench manifest (v2)
requirements.in/.txt   direct deps / fully pinned (uv pip compile --universal)
requirements-dev.txt   + pytest, httpx
server/
  main.py              entry (python -m server): page, routers, uvicorn, /api/shutdown
  osutil.py            per-OS folders, safe file names, paths, child processes
  ffbin.py             ffmpeg locate/download, deno
  downloads.py         Download API (SQLite history, thread pool)
  ytmedia.py           yt-dlp logic
  mediaconv/           Convert API: config, media (ffprobe, capabilities, naming),
                       plans (ffmpeg arguments), jobs (queue, progress, cancel),
                       webpenc (Pillow WebP), app (security middleware, endpoints), API.md
web/                   React + Vite + Tailwind page (built to web/dist)
tests/
```
