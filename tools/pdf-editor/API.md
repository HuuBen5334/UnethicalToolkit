# PDF Editor — contract between the backend, the front end and Workbench

This file is the single source of truth. The backend (`app/*.py`), the front end
(`app/static/**`) and the Workbench shell (`../../shell`, see `../../docs/ARCHITECTURE.md`) are built in
parallel against it. If something here is ambiguous, choose the simplest
reading, and note it in your final report. Don't silently change the shape.

## Basics

- **Server:** FastAPI on `127.0.0.1:$PORT`, started with `python -m app.server`. `PORT`
  defaults to 47653; tests use 47668–47673. Data lives in `$WORKBENCH_DATA_DIR` (set by
  Workbench), else `$DATA_DIR`, else Workbench's per-user folder + `data/pdf-editor`
  (macOS `~/Library/Application Support/Workbench`, Windows `%LOCALAPPDATA%\Workbench`).
- **Stopping:** SIGTERM / Ctrl+C, Ctrl+Break (Windows) or `POST /api/shutdown {}`.
- **Allowed requests:**
  - Requests whose `Host` isn't `127.0.0.1:$PORT` or `localhost:$PORT` get **403**.
  - `POST` bodies must be `application/json`, except the raw-bytes endpoints
    (`/api/docs/upload`, `/api/docs/{id}/commit`). Those require the header
    `X-PDF-Editor: 1`, and get **403** without it.
- **Errors:** any 4xx or 5xx returns `{"detail": "<message a human can read>", "code"?: "<machine code>"}`.
- **Page numbers:** always **1-based**.
- **Rectangles:** always `[x0, y0, x1, y1]` in **PDF user space**: points, origin
  bottom-left, unrotated, in the page's own coordinate system (MediaBox/CropBox
  offsets included). This is exactly what pdf.js uses in
  `PageViewport.convertToViewportPoint()` (pdf.js 6; convert both corners) and `convertToPdfPoint()`. The backend
  converts to and from PyMuPDF space with `page.transformation_matrix`.
- **Colors:** `"#rrggbb"`.
- **Paths:** absolute native paths (`/…` on macOS, `C:\…` on Windows).

## Documents and versions

Opening a file never touches the original. The backend copies it into a working
folder (`$DATA_DIR/work/<id>/`), and every change creates a new **version** there:
every op, every commit of viewer annotations, undo and redo.
- **Undo/redo** move a pointer through the versions, with at least 50 kept.
- **Save** writes the current version to `path` atomically: write a temp file in
  the same folder, then rename it over the original.
- **Save As** writes to a new path and makes that the doc's `path`.
- **Working copies are never encrypted.** A password-protected PDF is decrypted on
  open, after the right password is given. Passwords chosen with `set_security`
  are applied only when saving.

```ts
Doc = {
  id: string,                 // short url-safe id
  name: string,               // display name, e.g. "Report.pdf"
  path: string | null,        // file on disk; null until first Save As (merged, uploaded, extracted…)
  version: number,            // increments on every change (undo/redo change it too)
  saved_version: number|null, // version last written to `path`
  dirty: boolean,             // version !== saved_version (always true when path is null)
  can_undo: boolean,
  can_redo: boolean,
  page_count: number,
  pages: [{ w: number, h: number, rotation: 0|90|180|270 }],  // displayed size in points (after /Rotate, CropBox)
  file_url: string,           // "/api/docs/<id>/file?v=<version>" — load this in pdf.js
  current_file: string,       // absolute path of the current working copy (for native printing)
  size_bytes: number,
  encrypted: boolean,         // the original on disk is password-protected
  security: { on_save: boolean },          // set_security active (applied at save)
  metadata: { title, author, subject, keywords, creator, producer },  // strings, "" if unset
  has_signatures: boolean,    // contains digital signatures (a full rewrite invalidates them)
  has_forms: boolean,
  outline: [[level, title, page]],          // bookmarks, level >= 1
  last_op: string | null      // human description of what produced this version, e.g. "Rotated 2 pages"
}
```

## Endpoints

| Method & path | Body / query | Returns |
|---|---|---|
| `GET /` | — | `app/static/index.html` (no-store) |
| `GET /static/...` | — | front-end files; pdf.js viewer at `/static/pdfjs/web/viewer.html` |
| `GET /api/health` | `?fresh=1` re-checks OCR programs now | `{ok: true, versions: {pymupdf, pikepdf, ocrmypdf\|null, tesseract\|null, ghostscript\|null, docx: bool}, ocr: {available, missing: ["tesseract"\|"ghostscript"], install: "how to install, for this OS", needs_ghostscript}, platform: {os: "mac"\|"windows"\|"linux", native_picker, sep, downloads}}` |
| `POST /api/shutdown` | `{}` | `{ok: true}`; the server exits gracefully (409 when not run via `app.server`) |
| `GET /api/recent` | — | `{files: [{path, name, opened_at}]}`; last 20 opened or saved, existing files only |
| `POST /api/docs/open` | `{path, password?}` | `Doc`. Already open (same path) → returns that Doc. Encrypted, with no or the wrong password → **401** `{code: "password_required"}`. Not a PDF / missing → 400 |
| `POST /api/docs/upload` | raw PDF bytes; headers `X-PDF-Editor: 1`, `X-Filename: <encodeURIComponent(name)>` | `Doc` with `path: null` |
| `GET /api/docs` | — | `{docs: [Doc]}` |
| `GET /api/docs/{id}` | — | `Doc` |
| `GET /api/docs/{id}/file` | `?v=` (cache-buster) | `application/pdf`, current version, `Cache-Control: no-store` |
| `GET /api/docs/{id}/thumb/{page}` | `?w=180&v=` | `image/png` thumbnail `w` px wide (cache by version/page/w) |
| `GET /api/docs/{id}/text/{page}` | — | `{page, lines: [{bbox, text, spans: [{bbox, text, font, size, color, bold, italic}]}]}` |
| `GET /api/docs/{id}/search` | `?q=&regex=0&case=0&whole=0&wrap=0` | `{count, matches: [{page, text, rects: [rect]}]}`. `wrap=1`: matches may run over line breaks (one rect per line), as in `redact_search` |
| `POST /api/docs/{id}/commit` | raw bytes from pdf.js `pdfDocument.saveDocument()`; header `X-PDF-Editor: 1` | `Doc`, a new version containing the viewer's annotation and form changes |
| `POST /api/docs/{id}/op` | `{op, args}` (see Ops) | `{doc: Doc, result: {...}}` |
| `POST /api/docs/{id}/undo` / `redo` | `{}` | `Doc` |
| `POST /api/docs/{id}/save` | `{path?, overwrite?: false}` (`path` omitted = Save; given = Save As; must end in `.pdf`) | `Doc`. Save with `path: null` on a document that has no file yet → **409** `{code: "needs_path"}`. The document's own file was changed by another app since it was opened or last saved (Save, or Save As onto the same path) → **409** `{code: "changed_on_disk"}` and the file is left alone; `overwrite: true` replaces it anyway. A deleted file is written again |
| `POST /api/docs/{id}/close` | `{}` | `{ok: true}` (deletes the working folder) |
| `POST /api/docs/{id}/extract` | `{pages: [n]}` | new unsaved `Doc` named `"<stem> (pages a-b).pdf"` |
| `POST /api/docs/{id}/split` | `{mode: "every"\|"ranges"\|"bookmarks", value, out_dir}`; `every`: value = N pages per file; `ranges`: value = `"1-3,4,5-9"`; `bookmarks`: value = outline level (1) | `{files: [path]}`, named `"<stem> - part N.pdf"` (bookmarks: `"<stem> - <title>.pdf"`) |
| `POST /api/docs/{id}/export` | `{format: "png"\|"jpeg"\|"txt"\|"md"\|"docx", pages?, dpi?: 150, quality?: 90, out_dir?, out_path?}`; images use `out_dir`, text/docx use `out_path` | `{files: [path]}` |
| `POST /api/merge` | `{items: [{doc_id} \| {path, pages?, password?}]}`, in order | new unsaved `Doc` named `"Merged.pdf"` |
| `POST /api/convert/images` | `{paths: [image paths], page_size: "fit"\|"letter"\|"a4", margin: 0}` | new unsaved `Doc` named `"Images.pdf"` |
| `POST /api/pick` | `{kind: "open"\|"save"\|"folder", types?: ["pdf"], multiple?, suggested_name?, prompt?}` | `{paths: [...]}` (empty = cancelled). Native macOS pickers via `osascript`, a fallback for when the page isn't running inside Workbench. Elsewhere **501** `{code: "picker_unavailable"}`: the page then uploads (Open) or asks for a typed path |

## Ops — `POST /api/docs/{id}/op {op, args}`

Each op makes one new version, with `last_op` set to a readable description. A
`pages` argument that's omitted or null means all pages. Bad args get a 400 with
a clear `detail`.

**Pages**

| op | args | notes |
|---|---|---|
| `rotate` | `{pages, angle: 90\|180\|270\|-90}` | adds to the current rotation |
| `delete` | `{pages}` | refuses to delete every page |
| `reorder` | `{order: [n…]}` | a permutation of 1..page_count |
| `move` | `{pages, to}` | moves them, in order, so the first lands before original page `to` (`page_count+1` = end) |
| `duplicate` | `{pages}` | each copy right after its original |
| `insert_blank` | `{after: 0..n, count: 1, size?: [w, h]}` | default size: the neighboring page |
| `insert_file` | `{after, path, pages?, password?}` | |
| `crop` | `{pages, rect?}` or `{pages, margins: {top, right, bottom, left}}` | sets the CropBox; margins in points, relative to the current visible box |

**Content**

| op | args | notes |
|---|---|---|
| `edit_text` | `{page, bbox, text, size?, color?}` | replaces the text of one line (`bbox` from `/text`) with `text`. Removes the old glyphs only (true redaction of text, not images or vector art), then writes the new text at the same baseline with the same font, size and color. Reuses the embedded font when it has the glyphs, otherwise the closest base-14 font (serif/sans/mono + bold/italic). `result: {font_used, fallback: bool}` |
| `replace_text` | `{find, replace, case: false, whole: false, regex: false, pages?}` | the same technique per match. `result: {replaced: n}` |
| `add_image` | `{page, rect, path, keep_aspect: true}` | permanent page content, not an annotation |
| `add_text` | `{page, rect, text, size: 12, color, font: "helv"\|"tiro"\|"cour", align: "left"\|"center"\|"right"}` | permanent page content |
| `watermark` | `{text?, image_path?, pages?, opacity: 0.2, rotation: 45, size: 72, color: "#888888", position: "center"\|"top"\|"bottom", behind: false}` | |
| `header_footer` | `{header?: {left, center, right}, footer?: {left, center, right}, size: 9, color: "#000000", margin: 24, font: "helv", pages?, start: 1}` | tokens `{page}`, `{pages}`, `{date}`, `{name}`; page numbers = footer center `"{page} / {pages}"` |
| `bates` | `{prefix: "", suffix: "", start: 1, digits: 6, position: "bottom-right"\|"bottom-left"\|"bottom-center"\|"top-right"\|"top-left", size: 9, pages?}` | `result: {first, last}` |
| `redact` | `{areas: [{page, rect}], fill: "#000000", label?: ""}` | **true** redaction: removes text, image pixels and vector art under each area. `result: {areas: n}` |
| `redact_search` | `{query, regex: false, case: false, whole: false, pages?, fill: "#000000"}` | matches may run over line breaks, not pages. `result: {redacted: n}` |
| `flatten` | `{annotations: true, forms: true}` | burns annotations and form fields into page content |
| `remove_annotations` | `{types?: ["Highlight", "Ink", ...]}` | none given = all, except Link and Widget. Replies go with their annotation and are counted; popups go too, uncounted |

**Document**

| op | args | notes |
|---|---|---|
| `ocr` | `{language: "eng", mode: "skip"\|"redo"\|"force", deskew: false, rotate_pages: true}` | OCRmyPDF; may take minutes. `result: {pages: n}`. Without tesseract → 501 `{code: "ocr_unavailable"}` |
| `compress` | `{preset: "lossless"\|"balanced"\|"small"}` | `lossless`: object streams + clean; `balanced`: images over 150 dpi resampled to 150, JPEG q80; `small`: 96 dpi, q60. `result: {before, after}` in bytes |
| `set_security` | `{user_password?: "", owner_password?: "", allow: {print, copy, modify, annotate, forms}}` | AES-256, applied at save |
| `remove_security` | `{}` | |
| `metadata` | `{title?, author?, subject?, keywords?}` | |
| `sanitize` | `{metadata: true, javascript: true, attachments: true, links: false, annotations: false, xmp: true}` | `result: {removed: {...counts}}`. `attachments` empties every embedded file, however it's referenced; if any is left → 500 `{code: "attachments_left"}` and no new version. Popups go with their annotation |
| `bookmarks` | `{outline: [[level, title, page]]}` | replaces the outline |

## Workbench bridge (when the page runs inside Workbench)

Workbench injects `window.workbench` into the tool's top-level page before any
page script runs. Every call returns a Promise. When the page is opened in a
normal browser, `window.workbench` is undefined: fall back to `/api/pick` (macOS), a
file input + `/api/docs/upload` and typed paths (elsewhere), and to HTML5
drag-and-drop with `/api/docs/upload`.

```ts
window.workbench = {
  version: 1,
  openFiles({types?: string[] /* extensions, e.g. ["pdf"] */, multiple?: boolean, title?: string}): Promise<string[]>, // [] = cancelled
  chooseFolder({title?}): Promise<string | null>,
  saveFile({suggestedName?: string, types?: string[], directory?: string}): Promise<string | null>, // asks before overwriting
  reveal(path: string): Promise<void>,              // select it in Finder
  printPDF(path: string): Promise<void>,            // native print dialog for a PDF file (PDFKit)
  setDirty(dirty: boolean): void,                   // Workbench asks before quitting while dirty
  onOpenFiles(cb: (paths: string[]) => void): void, // files dropped on the window or opened with "Open With → Workbench";
                                                    //   queued until the first onOpenFiles call
  onCloseRequest(cb: () => boolean | Promise<boolean>): void, // ⌘W: return true if handled (e.g. closed a tab);
                                                              //   false → Workbench closes the window (quits)
  onDrag(cb: (state: "enter" | "leave") => void): void        // native file drag over the window, for showing a drop overlay
}
```

When a tool's manifest has `"fileDrops": true`, Workbench handles file drops
natively: the page gets **real paths** through `onOpenFiles`, and HTML5 drop
events don't fire. With `"opens": ["pdf"]`, Workbench registers as an "Open With"
app for those files and routes them to the tool.
