# Media Converter API (the Convert tab of Media Extractor)

The converter is part of Media Extractor's local server (`python -m server`), which also
serves the page and the download API. It runs ffmpeg directly on the computer: hardware
encoders (VideoToolbox on macOS; NVENC/QSV/AMF on Windows when a test encode works), all
cores, and files read/written in place.

## Process

- One process on **127.0.0.1:$PORT** (47652 in Workbench; tests use 47661).
- ffmpeg/ffprobe: a system ffmpeg if there is one (Homebrew on macOS, PATH), else a
  pinned static build downloaded into `WORKBENCH_BIN_DIR` on first launch
  (`server/ffbin.py`). Always argv lists, **never a shell**.
- Data/temp: `$WORKBENCH_DATA_DIR/converter/` (uploads, temp files), cleaned on start
  and after each job.

## Security

- Every request must have `Host` of `127.0.0.1:<port>` or `localhost:<port>` (DNS
  rebinding), else 403.
- Allowed Origins: `http://127.0.0.1:<port>`, `http://localhost:<port>` (plus
  `MEDIA_EXTRACTOR_EXTRA_ORIGINS`, e.g. the Vite dev server). Any other `Origin` → 403.
- Every non-GET request must carry header `X-Media-Converter: 1` (forces a CORS
  preflight, so other websites can't post to it). JSON bodies must be `application/json`.
- GET `/api/preview` accepts only a `token` issued by `/api/probe` for that file, never
  a raw path.
- Paths from the client: must be absolute (on Windows with a drive or UNC prefix), are
  resolved (`realpath`), inputs must be existing regular files, output folders existing
  directories. Inputs/outputs go to ffmpeg as `file:<path>` (also `file:C:\…`), so
  nothing is read as an option or protocol.
- **Never overwrite**: outputs are `<stem><suffix>.<ext>` and get ` 2`, ` 3`, … if the
  name exists (compared case-insensitively on Windows/macOS). Write to
  `.<name>.part.<ext>` in the output folder and link/rename when ffmpeg succeeds;
  delete it on failure or cancel. Windows-reserved names (CON, NUL, COM1…) get a `_`.

## Errors

Non-2xx responses are `{"error": "<code>", "message": "<readable sentence>"}`.

## Endpoints (all JSON)

### `GET /api/health`
`{"ok": true, "ffmpeg": "9.1" | null, "ffmpeg_state": "ready" | "downloading" | "error" | "missing",
"ffmpeg_progress": 0–100 | null, "ffmpeg_message": str | null, "ffmpeg_source": str | null,
"hardware": bool, "encoder": "videotoolbox" | "nvenc" | "qsv" | "amf" | null, "downloads_dir": str}`.
`ok` = the server answers; jobs need `ffmpeg_state == "ready"` (probe returns 503 `ffmpeg_not_ready` until then).

### `POST /api/ffmpeg/retry` → health (looks for ffmpeg again / restarts a failed download)

### `POST /api/probe` `{"paths": [str]}` → `{"files": [FileInfo]}`
Paths may include folders: `{"paths": [...], "recursive": bool}` expands a folder to
the media files in it (extensions below; recursive only if asked; skips hidden files;
sorted by name; max 5000). Unreadable/non-media entries come back with `error` set
instead of failing the whole request.

```
FileInfo = {
  "path": str, "name": str, "size": int,           // bytes
  "token": str,                                      // for /api/preview
  "kind": "video" | "audio" | "image" | null,       // image = gif/webp/png sequence not needed; gif counts as video
  "duration": float | null,                          // seconds
  "format": str,                                     // container, e.g. "mov,mp4,m4a"
  "video": {"codec": str, "width": int, "height": int, "fps": float, "bitrate": int|null, "hdr": bool} | null,
  "audio": {"codec": str, "channels": int, "sample_rate": int, "bitrate": int|null} | null,
  "error": str | null,
  "error_code": str | null                          // "ffmpeg_not_ready": probe it again once ffmpeg is ready
}
```
Media extensions: mp4 m4v mov mkv webm avi wmv flv mpg mpeg ts m2ts mts 3gp ogv gif
mp3 m4a aac wav flac aif aiff ogg oga opus wma alac caf.

### `POST /api/upload` (browser fallback, multipart, field `files`, header `X-Media-Converter: 1`)
Saves to the converter's uploads folder and returns `{"files": [FileInfo]}`.
Outputs of uploaded files go to the Downloads folder (the UI shows that).

### `POST /api/import` `{"url": "/api/files/<id>?expires=..&sig=.."}`
"Convert" button on a finished Media Extractor download. The service fetches
`http://127.0.0.1:<port>` + url (url **must** start with `/api/files/`; nothing else is
fetched), saves it to `<Downloads>/<filename from Content-Disposition>` (never
overwrite, same suffix rule), → `{"files": [FileInfo]}`.

### `GET /api/preview?token=…` → the file, with HTTP Range support (for `<video>`/`<audio>` scrubbing)

### `GET /api/presets` → `{"presets": [Preset]}`
The service owns the preset list; the UI renders from it.
```
Preset = {"id": str, "group": "Video" | "Audio" | "Remux", "label": str, "ext": str,
          "description": str, "hardware": bool}    // hardware = a hardware encoder will be used
```
Presets (id → what it does):
- `mp4-h264` MP4 · H.264 + AAC (plays everywhere)
- `mp4-hevc` MP4 · HEVC + AAC (≈half the size, `hvc1` tag so Apple players play it)
- `webm-vp9` WebM · VP9 + Opus
- `mp4-av1` MP4 · AV1 (SVT-AV1) + AAC (smallest, slow, software only)
- `mov-prores` MOV · ProRes 422 + PCM (for editing; hardware only with VideoToolbox)
- `remux-mp4` / `remux-mkv` change container only, no re-encode (instant, lossless);
  error with a clear message if the codecs don't fit the container
- `mp3` (VBR V0 by default), `m4a-aac`, `opus`, `flac`, `wav`, `alac` (m4a)

### `POST /api/jobs` `{"jobs": [JobSpec]}` → `{"jobs": [Job]}` (202)
One JobSpec per input file (batch = many). Queued in memory and run with limited
concurrency: hardware video jobs 2 at a time, software video 1 (ffmpeg already uses
all cores), audio/remux 4.

```
JobSpec = {
  "input": str,                                   // absolute path (or an uploaded file's path)
  "op": "convert" | "compress" | "trim" | "audio" | "gif",
  "output_dir": str | null,                       // null = same folder as input (uploads: Downloads)
  "start": float | null, "end": float | null,     // seconds; every op honours them (trim requires one)
  "options": {...}                                // per op, below; unknown keys → 400
}
```

`convert` options:
`preset` (id), `encoder`: `"hardware"` | `"software"` (default hardware when the
preset has it), `quality`: 0–100 (default 70; mapped to CRF for x264/x265/VP9/AV1,
`-q:v` for VideoToolbox, `-cq`/`-global_quality`/QP for NVENC/QSV/AMF), `height`: null | 2160 | 1440 | 1080 | 720 | 480 | 360
(downscale only, keep aspect, even dimensions), `fps`: null | 60 | 30 | 24,
`audio_bitrate`: null | kbps, `audio`: true (false = drop audio).
Audio presets take `bitrate` (kbps, null = preset default/VBR) and `sample_rate`.

`compress` options: `target_mb` (float > 0), `preset`: `"mp4-h264"` | `"mp4-hevc"`
(default h264), `audio_kbps` (default 128, 96 if target very small),
`two_pass`: true. Video bitrate = (target·8·1024² / duration) · 0.97 − audio; software
two-pass libx264/libx265 by default for accuracy. If the bitrate is too low for the
resolution, downscale automatically (≥ ~0.07 bits/pixel/frame) and say so in the job's
`note`. If the result is still over target, redo once with the bitrate scaled down,
and report the final size. 400 if the target can't be met even at 360p (message says
the smallest feasible size).

`trim` options: `mode`: `"fast"` (stream copy, cuts on keyframes, instant) |
`"precise"` (re-encode with the source's codecs at high quality, frame-accurate).
Output suffix ` (trim)`.

`audio` options (extract audio): `format`: `"copy"` (keep the original stream, no
quality loss; picks the right container: aac→m4a, opus→opus, mp3→mp3, else mka) or
any audio preset id; `bitrate`.

`gif` options: `format`: `"gif"` | `"webp"` (animated WebP, much smaller) | `"mp4"`
(looping, tiny), `fps` (default 15), `width` (default 480, keep aspect),
`loop` (true), `quality`: `"high"` (palettegen stats_mode=diff + paletteuse
dither=sierra2_4a) | `"small"` (bayer dither, max_colors 128). Requires start/end or
a duration ≤ 60 s (400 otherwise, message says to trim).

Output suffix per op: convert → no suffix if the extension differs from the input,
` (converted)` if the same; compress ` (<N> MB)`; trim ` (trim)`; audio none/
` (audio)`; gif none.

### `GET /api/jobs` → `{"jobs": [Job]}` (newest first, this run only)
### `GET /api/jobs/{id}` → Job
### `DELETE /api/jobs/{id}` → cancels a queued/running job (kills ffmpeg, removes the partial file) → Job
### `POST /api/jobs/clear` → removes finished/failed/cancelled jobs from the list

```
Job = {
  "id": str, "input": str, "name": str, "op": str, "label": str,   // label e.g. "MP4 · H.264 (hardware)"
  "status": "queued" | "running" | "done" | "error" | "cancelled",
  "progress": float,                      // 0–100 (from ffmpeg -progress; two-pass = both passes)
  "stage": str | null,                    // "Pass 1 of 2", "Encoding", "Building palette"
  "speed": float | null,                  // e.g. 4.2 (×realtime)
  "eta": float | null,                    // seconds
  "output": str | null,                   // final path when done
  "output_size": int | null,
  "input_size": int,
  "note": str | null,                     // e.g. "Downscaled to 720p to fit 10 MB"
  "error": str | null,                    // readable; last useful ffmpeg error line, not the whole log
  "created_at": float, "finished_at": float | null
}
```

## UI (Convert tab in the Media Extractor page)

- Tabs at the top of the card: **Download** | **Convert**. The tab is in the URL
  (`/convert`), using the existing `lib/router.ts`.
- If the converter service doesn't answer `/api/health`, the tab says so in one line.
- **Add files…** / **Add folder…** (with "Include subfolders") via `window.workbench`
  (`openFiles({types: [...media exts], multiple: true})`, `chooseFolder()`), and
  `onOpenFiles` for drops/Open With (switch to the Convert tab). Browser fallback: a
  file `<input multiple>` + drag-and-drop → `/api/upload`.
- File list: name, duration, resolution/codec, size; remove; selecting one shows a
  `<video>`/`<audio>` preview (`/api/preview?token=`) with **Set start**/**Set end** at
  the playhead and editable start/end times (also shown for every op).
- Operation picker: Convert · Compress to size · Trim · Extract audio · Make GIF, each
  with its options above. Sensible defaults; one **Start** button that applies to all
  files in the list (batch). Output: "Same folder as original" / "Downloads" /
  "Choose…" (chooseFolder).
- Queue below: per job name, label, progress bar, speed/ETA, Cancel; when done:
  output size (and % vs input), **Show in folder** (`workbench.reveal`), and in a
  plain browser a link to download it isn't needed (outputs are on disk; show the path).
  Poll `/api/jobs` every 500 ms while any job is active.
- Finished downloads in the Download tab get a **Convert** button → `/api/import`
  then switch to the Convert tab with that file added.
- Keep the existing look (Tailwind, zinc, dark mode). Utility first, no fluff text.

## Changes

Additions (no existing shape changed):
- `GET /api/health` also returns `"downloads_dir": "<abs path of the Downloads folder>"`.
- FileInfo has `"source": "local" | "upload" | "import"` (upload → outputs go to `downloads_dir`).

Clarifications from the implementation:
- `POST /api/jobs` validates the whole batch atomically; a 400 `message` starts with the
  offending file's name. Problems found only after probing one file (not media, no audio
  for Extract audio, a video preset on an audio file, codecs that can't be remuxed) don't
  fail the batch: that job is returned with `status: "error"` and a readable `error`.
  Compress-impossible and GIF-too-long stay 400, as above.
- An `Origin` outside the allowlist gets 403 on every method, GET included. A non-empty
  non-upload POST body that isn't `application/json` gets 415.
- Animated WebP uses ffmpeg's `libwebp_anim` encoder when the build has it, else Pillow
  (frames → PNG → a child Python process, so cancel works); 503 `no_webp` if neither.
- A preset whose encoder this ffmpeg lacks (e.g. libsvtav1 in a minimal system build)
  gives that job a readable `no_encoder` error.
- Compress: "can't be met even at 360p" means below ~0.035 bits/pixel/frame (H.264;
  0.025 HEVC) at 360p and ≤ 30 fps. 60 fps sources drop to 30 fps before going below
  the downscale threshold. If the source's own bitrate is already under the budget, it
  keeps its resolution and bitrate (result is smaller than the target).
- `audio` op options also accept `sample_rate` (same as audio presets).
