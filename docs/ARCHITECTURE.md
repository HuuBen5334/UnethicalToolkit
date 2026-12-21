# Workbench: architecture and the contract between its parts

Workbench is a desktop app with a sidebar of local tools. Each tool is a small Python web
server on 127.0.0.1; the app shows its page in a web view and gives the page a native
bridge (`window.workbench`). This repo builds it for **macOS 14+** (Swift/AppKit + WKWebView, Apple silicon and Intel)
and **Windows 10/11 x64** (C# WinForms + Edge WebView2), from the same tool folders.

Licence: AGPL-3.0 (the PDF Editor uses PyMuPDF, which is AGPL).

## Repo layout

```
LICENSE                     AGPL-3.0
THIRD_PARTY.md              bundled/downloaded components and their licences
README.md                   download + install instructions
docs/ARCHITECTURE.md        this file
tools/
  doc-chat/                 tool.json, requirements.txt, app/ ...
  media-extractor/          tool.json, requirements.txt, server/ (Python), web/ (React source)
  pdf-editor/               tool.json, requirements.txt, app/ ... (incl. vendored pdf.js)
shell/
  mac/                      Workbench.swift, build.sh, make_icon.py, workbench.png
  windows/                  Workbench.csproj, *.cs, installer.iss, workbench.ico
.github/workflows/release.yml   builds Workbench-mac.zip + Workbench-Setup.exe, publishes a Release
```

Never commit: secrets (`.env*`, signing keys, `*.local`), `.venv`, `node_modules`,
`__pycache__`, build output, personal paths (`/Users/<name>/…`) or e-mail addresses.
Nothing from the hosted/Docker version of Media Extractor (accounts, Supabase, Stripe,
Postgres, Celery, docker-compose) goes in this repo.

## Tool manifest (`tools/<id>/tool.json`) — version 2, cross-platform

```json
{
  "id": "pdf-editor",
  "name": "PDF Editor",
  "symbol": "doc.richtext",            // SF Symbol (Mac sidebar); Windows uses "icon" below
  "icon": "icon.png",                  // optional 32x32 PNG in the tool folder (Windows sidebar)
  "order": 30,
  "python": "3.12",                    // uv installs this exact minor version
  "requirements": "requirements.txt",  // pinned, cross-platform (env markers where needed)
  "run": ["{python}", "-m", "app.server"],   // {python} = the tool env's python; cwd = tool folder
  "env": { "PORT": "47653" },
  "url": "http://127.0.0.1:47653/",
  "health": "http://127.0.0.1:47653/api/health",
  "opens": ["pdf"],
  "fileDrops": true
}
```

Ports (fixed, uncommon, never 8080): **doc-chat 47651, media-extractor 47652, pdf-editor 47653, image-tools 47654**.
Tests use 47660–47679.

## What the shell does (both platforms, same behaviour)

1. **Bundled `uv`** (Astral, MIT/Apache): Mac `Workbench.app/Contents/Resources/bin/uv`
   (universal: lipo of aarch64 + x86_64), Windows `<install dir>\bin\uv.exe`.
2. **Data folder** `DATA` = Mac `~/Library/Application Support/Workbench`, Windows
   `%LOCALAPPDATA%\Workbench`. Logs: Mac `~/Library/Logs/Workbench/<id>.log`, Windows
   `%LOCALAPPDATA%\Workbench\logs\<id>.log`.
3. **First launch of a tool (setup)**: if `DATA/envs/<id>/` is missing, or the SHA-256 of
   `requirements.txt` + `python` differs from `DATA/envs/<id>/.workbench-stamp`:
   - `uv venv --python <python> DATA/envs/<id>` then
     `uv pip install --python DATA/envs/<id> -r <tool>/requirements.txt`
   - with `UV_CACHE_DIR=DATA/cache/uv`, `UV_PYTHON_INSTALL_DIR=DATA/python`,
     `UV_PYTHON_PREFERENCE=only-managed` (never touches the user's own Python), and the
     stamp written only on success.
   - The tool's pane shows "Setting up <name>… (first launch, about a minute)" with the
     last log lines; failure shows the error and a Retry button.
4. **Run**: spawn `run` (with `{python}` replaced) in the tool folder, environment =
   parent env + manifest `env` + `WORKBENCH=1`, `WORKBENCH_DATA_DIR=DATA/data/<id>`,
   `WORKBENCH_BIN_DIR=DATA/bin` (tools may put downloaded helper binaries here),
   `PYTHONUNBUFFERED=1`; stdout/stderr → the tool's log. Poll `health` (100 ms, up to 3 min).
   Mac: own process group; Windows: a Job Object with KILL_ON_JOB_CLOSE, so children
   (ffmpeg, ollama pulls…) die with it.
5. **Stop** (⌘. / Ctrl+., quit, Stop in the context menu): graceful terminate (Mac SIGTERM to
   the group; Windows: POST `/api/shutdown` with body `{}` and headers
   `Content-Type: application/json` + `X-Media-Converter: 1` — every tool offers it — else
   terminate). Windows starts tools with CREATE_NO_WINDOW, wait 5 s, then kill the tree. Quitting stops every tool in parallel.
   Tools must not need stop scripts.
6. Everything else is as in the existing Mac Workbench: lazy start on first open, tools stay
   loaded, sidebar with status dot, ⌘/Ctrl+1–9, reload (⌘R / Ctrl+R / F5), show log,
   open in browser, unsaved-changes prompts, downloads to the Downloads folder with a
   "Show in folder" notice, external links in the default browser, Open With routing by
   `opens`, native file drops with real paths when `fileDrops` is true.

7. **Updates** (Mac `Updater` in `Workbench.swift`, Windows `Updater.cs`):
   - **When:** two seconds after launch (unless turned off, or the build has no version), or from
     Check for Updates….
   - **Check:** GET `api.github.com/repos/HuuBen5334/UnethicalToolkit/releases/latest`, compare
     `tag_name` with the app's version, and respect "Skip This Version".
   - **Update Now, the download:** fetch the platform asset (`Workbench-mac.zip` /
     `Workbench-Setup.exe`). Its SHA-256 must match the release's `SHA256SUMS.txt` (written by
     the release job); otherwise nothing is installed.
   - **Mac install:** unpack next to the app with `ditto`, and check that the bundle id and
     version match. A `/bin/sh` helper waits for the app to quit (tools stopped as usual), then
     swaps the bundles (the old one is kept until the new one is in place) and reopens.
   - **Windows install:** a hidden PowerShell helper waits for the app to quit, then runs the
     installer `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART` (it keeps the first install's folder
     and choices), deletes it, logs its exit code and reopens Workbench. CI runs this same
     sequence on every Windows build.
   - **Mac fallback:** run from App Translocation, or from a folder that isn't writable, and the
     Mac app offers the download page instead.
   - **Testing:** `WORKBENCH_UPDATE_URL` points the check at a test server's JSON.

## Page bridge `window.workbench` (identical on both platforms)

Injected before page scripts, top frame of the tool's own origin only. Every call returns
a Promise. `version` = 1. `openFiles({types, multiple, title})` → string[] ·
`chooseFolder({title})` → path|null · `saveFile({suggestedName, types, directory})` → path|null ·
`reveal(path)` · `printPDF(path)` · `setDirty(bool)` · `onOpenFiles(cb)` · `onCloseRequest(cb)`
(⌘W / Ctrl+W; return true if handled) · `onDrag(cb)` ("enter"/"leave").
Pages must keep working in a plain browser (bridge undefined).

## What the tools must do (cross-platform rules)

- Read their port from the manifest env (`PORT`), bind 127.0.0.1 only, keep their existing
  Host/Origin checks (with the new port).
- Store data in `WORKBENCH_DATA_DIR` (fallback when run standalone: a per-OS user data dir).
  No `~/Library` or `/opt/homebrew` hard-coding; no `osascript`/AppleScript unless guarded
  by `sys.platform == "darwin"` with a non-Mac path.
- Helper binaries come from pip packages or are downloaded by the tool into
  `WORKBENCH_BIN_DIR` on first need, with progress shown in the page:
  - **ffmpeg/ffprobe** (Media Extractor): prefer a system ffmpeg that has hardware encoders
    (Mac Homebrew `/opt/homebrew/bin` or `/usr/local/bin`; Windows PATH), else a pinned
    static build. Hardware encoding: VideoToolbox on Mac when available; on Windows use
    NVENC/QSV/AMF only if `ffmpeg -encoders` lists them and a test encode succeeds, else
    software.
  - **deno** (yt-dlp's JS runtime): the official `deno` PyPI package, put on PATH for yt-dlp.
  - **Ollama** (Doc Chat): not installable by pip. Detect the API on 127.0.0.1:11434 or the
    `ollama` binary (start `ollama serve` if installed but not running); if missing, the
    page shows one line with a link to https://ollama.com/download. Models are pulled on
    first use with progress.
  - **Tesseract / Ghostscript** (PDF Editor OCR/compress): optional; detect on PATH and in
    common install locations; when missing, those features show how to install them
    (Homebrew on Mac; official installers on Windows) and everything else works.
- Child processes: argv lists, never a shell. Must exit cleanly on SIGTERM / CTRL_BREAK.
- Tests (pytest) pass on macOS and Windows (CI runs them).
