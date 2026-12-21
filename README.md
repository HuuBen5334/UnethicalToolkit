# Workbench

One desktop app for local utility tools, for **macOS** and **Windows**. Everything runs on
your own computer.

| Tool | What it does |
|---|---|
| **Media Extractor** | Download a video link as MP3 or MP4 (any quality the site offers). **Convert** tab: convert between formats, compress to a target size, trim, extract audio, make GIFs, batch-process whole folders. |
| **PDF Editor** | Fast PDF viewer (pdf.js) with tabs, search, forms and annotations, plus editing: edit text in place, find & replace, true redaction, OCR, page organizer, merge/split, watermarks, page numbers, passwords, compression, export to Word/images/text. A **Start** tab with recent files and chats, and an **AI Assistant** sidebar that answers questions about the open PDF with a local model (same as Doc Chat). |
| **Image Tools** | Batch-process photos: convert **HEIC to JPG** or PNG/WebP/AVIF, resize, compress (quality or a target size like "under 300 KB"), remove metadata, and **remove backgrounds** with a local AI model (one-time 224 MB download; images never leave your computer). Originals are never changed. |
| **Doc Chat** | Ask questions about your own documents and folders with a local AI model (via [Ollama](https://ollama.com)). Nothing is uploaded. |

## Download

| System | Download |
|---|---|
| **macOS** 14 or later (Apple Silicon and Intel) | [**Workbench-mac.zip**](https://github.com/HuuBen5334/UnethicalToolkit/releases/latest/download/Workbench-mac.zip) |
| **Windows** 10 or 11 (64-bit) | [**Workbench-Setup.exe**](https://github.com/HuuBen5334/UnethicalToolkit/releases/latest/download/Workbench-Setup.exe) |

All versions: [Releases](https://github.com/HuuBen5334/UnethicalToolkit/releases).

## Install on macOS

1. Open **Workbench-mac.zip** (it unzips to `Workbench.app`) and drag **Workbench.app** into
   your **Applications** folder.
2. Open it. Because the app isn't signed with a paid Apple Developer ID, macOS blocks it the
   first time. Get past the warning in **one** of these ways:

   **A. System Settings (no Terminal)**
   1. Double-click Workbench. When macOS says it *"cannot be opened"* / *"Apple could not
      verify…"*, click **Done** (or **OK**). Don't click Move to Trash.
   2. Open **System Settings → Privacy & Security** and scroll down to **Security**.
   3. Next to *"Workbench was blocked to protect your Mac"*, click **Open Anyway**, then enter
      your password.
   4. Open Workbench again and click **Open Anyway** in the dialog. macOS remembers this;
      you only do it once.

   **B. Terminal (also fixes *"Workbench is damaged and can't be opened"*)**
   ```bash
   xattr -dr com.apple.quarantine /Applications/Workbench.app
   ```
   Then open Workbench normally. This removes the "downloaded from the internet" flag that
   triggers the warning. It doesn't change any system security setting.

3. Optional: right-click a PDF, video or audio file → **Open With → Workbench**. Your default
   apps (Preview, QuickTime, Music) stay the defaults.

## Install on Windows

1. Run **Workbench-Setup.exe**.
2. If Windows shows *"Windows protected your PC"* (SmartScreen, because the installer isn't
   code-signed), click **More info → Run anyway**.
3. In the installer, choose your options:
   - **Create a desktop shortcut** — tick to put Workbench on your desktop.
   - **Add Workbench to "Open with"** for PDF and media files (your default apps don't change).
4. No administrator rights are needed: Workbench installs for your user only. To remove it,
   see [Uninstall](#uninstall).

## First launch

Each tool sets itself up the first time you open it (about a minute, needs internet): it
downloads its own private copy of Python and its libraries into Workbench's data folder.
Your own Python installation is never touched. After that, tools start in about a second.

Extra components, only if you use the feature:

| Feature | Needs | How |
|---|---|---|
| Media Extractor | FFmpeg, Deno | Downloaded automatically on first use |
| Image Tools (background removal) | BiRefNet model (224 MB) | Downloaded once when you click **Download model** |
| Doc Chat, PDF Editor's AI Assistant | [Ollama](https://ollama.com/download) + a model (~8 GB) | Install Ollama yourself; the model downloads on first use (shared by both) |
| PDF OCR (scanned PDFs) | Tesseract | Mac: `brew install tesseract` · Windows: [UB Mannheim installer](https://github.com/UB-Mannheim/tesseract/wiki) |
| PDF compression (best results) | Ghostscript | Mac: `brew install ghostscript` · Windows: [ghostscript.com](https://ghostscript.com/releases/gsdnld.html) |

## Updates

Each time Workbench opens, it asks GitHub whether a newer release exists. If one does, you can
choose **Update Now**, **Later** or **Skip This Version**.

**Update Now** does everything for you:
1. Workbench downloads the new version.
2. It checks the download against the release's published checksum (`SHA256SUMS.txt`) and
   discards it if they don't match.
3. It stops its tools, installs the update and reopens.

Your data and tool setups are kept. Because Workbench downloads the update itself, the
security warnings from [Install on macOS](#install-on-macos) don't appear again.

| | macOS | Windows |
|---|---|---|
| Check now | Workbench ▸ Check for Updates… | Help ▸ Check for Updates… |
| Turn the automatic check off | Workbench ▸ Check for Updates Automatically | Help ▸ Check for Updates Automatically |

The check sends nothing about you. GitHub sees only what any download shows it: your IP
address and the app name.

## Keyboard shortcuts

| macOS | Windows | Action |
|---|---|---|
| ⌘1 – ⌘9 | Ctrl+1 – Ctrl+9 | Switch tool |
| ⌘R | Ctrl+R / F5 | Reload the tool (or start it) |
| ⌘. | Ctrl+. | Stop the tool (frees memory) |
| ⌘W | Ctrl+W | Close the current tab (e.g. a PDF), else the window |
| ⇧⌘L | Ctrl+Shift+L | Show the tool's log |
| ⇧⌘O | Ctrl+Shift+O | Open the tool in your browser |

## Where things are stored

| | macOS | Windows |
|---|---|---|
| App | `/Applications/Workbench.app` | `%LOCALAPPDATA%\Programs\Workbench` |
| Data, Python, tool libraries | `~/Library/Application Support/Workbench` | `%LOCALAPPDATA%\Workbench` |
| Logs | `~/Library/Logs/Workbench` | `%LOCALAPPDATA%\Workbench\logs` |

## Uninstall

The uninstall script removes everything Workbench put on your computer: the app, Python and
the tools' libraries, each tool's data (Doc Chat documents and chats, PDF editor files,
download history, the background-removal model), logs, settings, caches and "Open with"
entries. It shows the list with sizes and asks before deleting anything. Files you saved in
your own folders (downloads, converted videos, edited PDFs, processed images) are never
touched.

Download the script for your system, read it if you like, then run it:

| System | Script |
|---|---|
| macOS | [uninstall-mac.sh](uninstall/uninstall-mac.sh) |
| Windows | [uninstall-windows.ps1](uninstall/uninstall-windows.ps1) |

**macOS** (in Terminal):

```bash
curl -fLO https://raw.githubusercontent.com/HuuBen5334/UnethicalToolkit/main/uninstall/uninstall-mac.sh
```

```bash
bash uninstall-mac.sh
```

**Windows** (in PowerShell):

```powershell
Invoke-WebRequest https://raw.githubusercontent.com/HuuBen5334/UnethicalToolkit/main/uninstall/uninstall-windows.ps1 -OutFile uninstall-windows.ps1
```

```powershell
powershell -ExecutionPolicy Bypass -File .\uninstall-windows.ps1
```

`-ExecutionPolicy Bypass` applies to this one run only; it doesn't change your settings.

Options (same on both, spelled `--keep-data` on macOS and `-KeepData` on Windows):

| Option | What it does |
|---|---|
| `--keep-data` / `-KeepData` | Keep each tool's own data, so a later reinstall picks up where you left off |
| `--dry-run` / `-DryRun` | Only show what would be removed |
| `--yes` / `-Yes` | Don't ask (for scripts) |

Quit Workbench first, or the script asks it to quit. On Windows, **Settings → Apps →
Workbench → Uninstall** also works, but it keeps your data, logs and settings; the script
removes those too.

## Building from source

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). In short: `shell/mac/build.sh` builds
`Workbench-mac.zip` on a Mac; `shell/windows/build.ps1` builds `Workbench-Setup.exe` on
Windows. Pushing a `v*` tag builds both on GitHub Actions and publishes a Release.

## License

[AGPL-3.0](LICENSE). Third-party components and their licenses: [THIRD_PARTY.md](THIRD_PARTY.md).

Use Media Extractor only for content you have the right to download.
