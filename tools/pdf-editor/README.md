# PDF Editor

A local PDF viewer and editor (pages, text editing, redaction, forms, OCR, merge/split,
export to images/text/Word) that runs on `127.0.0.1` and is shown inside Workbench, or in
any browser. Nothing leaves your computer. The contract between the server, the page and
Workbench is [API.md](API.md); the page is `app/static/` (with a vendored pdf.js,
Apache-2.0, licence in `app/static/pdfjs/LICENSE`).

## Run it without Workbench

Needs [uv](https://docs.astral.sh/uv/). From this folder:

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv -r requirements.txt
.venv/bin/python -m app.server            # Windows: .venv\Scripts\python -m app.server
```

Then open <http://127.0.0.1:47653/>. Stop with Ctrl+C.

Environment: `PORT` (default 47653), `WORKBENCH_DATA_DIR` (Workbench sets it; standalone
default: `~/Library/Application Support/Workbench/data/pdf-editor` on macOS,
`%LOCALAPPDATA%\Workbench\data\pdf-editor` on Windows), `PDF_EDITOR_WORKERS` (worker
processes, default half the CPU cores, max 6).

In a plain browser on Windows/Linux there is no file picker: Open uploads the file, and
Save As / export / split ask for a typed path. Inside Workbench the native dialogs are used.

## Optional: OCR

Everything works without these; only **OCR** needs them.

| | macOS | Windows |
|---|---|---|
| Tesseract | `brew install tesseract` (more languages: `brew install tesseract-lang`) | [UB Mannheim installer](https://github.com/UB-Mannheim/tesseract/wiki) (default folder `C:\Program Files\Tesseract-OCR`) |
| Ghostscript | only on Intel Macs: `brew install ghostscript` | not needed |

They're found on `PATH` or in those default folders; installing one while the editor runs
is picked up the next time you choose OCR. Apple-silicon Macs and Windows use OCRmyPDF 17,
which renders pages with pypdfium2; Intel Macs get OCRmyPDF 16 (newer versions have no
Intel-Mac wheels), which also needs Ghostscript.

Requirements: Python 3.12 (Workbench installs it with uv), macOS 14+ or Windows 10/11 x64.

## Start tab and AI Assistant

- **Start** is always the first tab: Open, drop PDFs, recent files and saved chats. It can't be closed.
- **AI Assistant** (top right, ⌘J / Ctrl+J) opens a sidebar on the right to chat with a local model
  about the PDF in the active tab. Answers cite pages (click `p.2` to jump there). With no PDF open
  it answers general questions.
- It uses [Ollama](https://ollama.com/download) and the same models as Doc Chat (`gemma3:12b`,
  `nomic-embed-text`), downloaded on first use. Ollama is only started when the assistant is opened,
  and stopped on quit if PDF Editor started it. Nothing leaves the computer.
- Short PDFs are read whole; long ones are searched (embeddings, or word matching while the embedding
  model is missing). Scans need OCR first (Convert ▸ OCR).
- Chats are saved in the data folder under `chats/` (the newest 200 are kept).

## Keyboard

Everything works without a mouse. On a Mac, ⌘ takes the place of Ctrl.

| Where | Keys |
|---|---|
| Anywhere | F6 / Shift+F6: next / previous area (toolbar, tabs, page, tool panel, assistant, status bar). Esc: close or leave |
| Menus | ↓ opens. Arrows, Home, End or a letter choose. ← → go to the next menu |
| Tabs | ← → Home End switch. Ctrl+Shift+← → move the tab. Delete closes it |
| Organize | Arrows choose a page, Shift adds, Ctrl moves without choosing, Space toggles. Alt+arrows move the pages |
| Redact, Crop, Add Text, Add Image | **Place a box** puts one on the page. Arrows move it, Shift+arrows size it, Alt makes steps small. Enter goes on, Delete removes it |
| Edit Text | Tab to a line, Enter edits and applies, Esc cancels |

In a narrow window, tool panels open below the page, and **More** holds what the toolbar has no room for.
File size, page size and version are under **Details** in the status bar.

## How it works

| Module | Role |
|---|---|
| `app/main.py` | routes, Host/JSON guard middleware, static files, error format |
| `app/workspace.py` | open documents, versions (undo/redo), Save/Save As, recent files, in-process reader (thumbnails, text) |
| `app/jobs.py` | process pool that runs all heavy PDF work |
| `app/ops.py` | every `POST /op` operation (one function each, listed in `OPS`) |
| `app/convert.py` | open/decrypt, encrypted save, extract, merge, split, images→PDF, export, search |
| `app/textlayer.py` | text with positions, regex/case/whole-word search, precise glyph removal |
| `app/fonts.py` | font choice for edited/added text, and writing it |
| `app/coords.py` | PDF user space ⇄ PyMuPDF page space |
| `app/pick.py`, `app/applescript/` | native macOS pickers (fallback outside Workbench; macOS only) |
| `app/deps.py` | finds Tesseract / Ghostscript, install hints per OS |
| `app/sysutil.py` | data folder, Windows process flags |
| `app/server.py` | entry point (`python -m app.server`) |

- **Working copies.** Opening copies the file (an instant clone on macOS/APFS) to
  `<data>/work/<id>/v0001.pdf`. Every change writes a new immutable `vNNNN.pdf`;
  undo/redo move a pointer (50 versions kept; the saved and current ones are never pruned).
  `meta.json` holds the state, so documents survive a server restart. Encrypted files are
  decrypted into the working copy; their protection is re-applied on Save unless removed.
- **Save** writes a temp file beside the target and renames it over (atomic). An unchanged
  document writes its original bytes; documents with signatures are copied as-is (keeps
  pdf.js incremental updates); otherwise a clean rewrite (`garbage=3`, deflate, object
  streams), AES-256-encrypted when `set_security` is active, or with the opened file's own
  encryption (same passwords and permissions) when it was protected.
- **Worker processes.** PyMuPDF is single-threaded and holds the GIL, so ops, search and
  conversions run in a spawn-based process pool: the server stays responsive and several
  documents can be processed at once. Thumbnails and per-page text are quick and run
  in-process under one lock.
- **Coordinates.** Everything in and out of the API is PDF user space. `page.transformation_matrix`
  is wrong for rotated pages with an offset CropBox, so `coords.py` computes the map itself;
  content that must look upright on rotated pages is written with `pdfutil.upright()`.
- **Editing text.** The old glyphs are removed with text-only redaction using thin bands
  inside each glyph (MuPDF removes any glyph whose box touches a redaction area, and
  neighbouring lines' boxes overlap). New text goes at the same baseline, size and colour,
  in the first font that has every glyph: the PDF's embedded font → the same font installed
  on this computer (subset with fontTools) → the closest Helvetica/Times/Courier style (Arial/
  Times New Roman/Courier New on Windows) → a broad Unicode font. `result.font_used` / `result.fallback` report the choice.
- **Redaction** is true removal: text, image pixels and fully covered vector art under the
  area, plus annotations, links and form fields touching it.

## Tests

```sh
uv pip install --python .venv -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest -q           # PDFs are generated by the tests; ports 47668–47673
```

The OCR test is skipped without Tesseract; tests needing Arial skip where it isn't installed.

## Known limitations

- Edited/replaced text is set with the font's own advance widths: the original's kerning,
  character spacing and justification aren't reproduced. Subset fonts usually lack new
  characters, so edits then use an installed copy of the font or the closest standard style.
- New text is appended to the page's content stream, so text extraction (and copy/paste of a
  whole page) lists it after the rest of the page; positions are correct.
- `replace_text` matches within one line. `redact_search` also matches over line breaks (a space, a
  hyphen or an @ at the break), but not from one page to the next, and not a word broken without a hyphen. Type3 fonts are never reused.
- Partially covered vector paths are painted over by redaction, not removed.

## Licences

PyMuPDF (MuPDF) is AGPL-3.0, so this tool (and Workbench) is released under AGPL-3.0.
pikepdf (qpdf) and OCRmyPDF are MPL-2.0; pdf2docx is MIT; pdf.js and Tesseract are
Apache-2.0; Ghostscript is AGPL-3.0; FastAPI, Uvicorn, Pillow and fontTools are permissive
(MIT/BSD/HPND).
