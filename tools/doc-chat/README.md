# Doc Chat

Ask questions about your documents (PDF, Word, Markdown, text): a folder of them, or files
you attach to a chat. Everything runs on your computer through [Ollama](https://ollama.com):
the documents, the search index and the AI. Nothing is uploaded anywhere.

## Use it
- **Attach files**, or drop them anywhere in the window. A chat with attached files answers
  from those files only; small files are read whole, which is best for "summarize this".
- **Sources** lists what every other chat searches: folders (subfolders included) and files,
  and the files that couldn't be read. **Refresh** picks up new or changed files (only those
  are re-read).
- Answers cite passages as numbers. Click one to see the passage and open its file.
- **Chats** lists your saved chats. A chat is saved from the first word of its first answer,
  with the passages it cites, and kept until you delete it. An answer goes on while you open
  another chat; **Stop** keeps what was written so far.
- `sample-docs/` has three made-up documents to try it with.

## Ollama (required, installed separately)
Doc Chat needs Ollama, a free app that runs AI models locally:
<https://ollama.com/download>. If it isn't installed, the page says so with a download link
and a Retry button.
- If Ollama is already running (its app, or a service), Doc Chat uses it and leaves it alone.
- If it's installed but not running, Doc Chat starts `ollama serve` and stops it again
  when Doc Chat stops. It looks on `PATH` and in the usual places: macOS
  `/Applications/Ollama.app`, Homebrew; Windows `%LOCALAPPDATA%\Programs\Ollama\ollama.exe`.
- On first use it downloads the models it needs, with progress in the page:
  `nomic-embed-text` (~270 MB, search) and `gemma3:12b` (~8 GB, answers; needs about 10 GB
  of free memory). For a smaller model set `CHAT_MODEL`, e.g. `gemma3:4b`.

## Run it without Workbench
Needs [uv](https://docs.astral.sh/uv/). From this folder:

```sh
uv venv --python 3.12 .venv
uv pip install --python .venv -r requirements.txt
.venv/bin/python -m app.server            # Windows: .venv\Scripts\python -m app.server
```

Then open <http://127.0.0.1:47651/>. Stop with Ctrl+C. In a plain browser on Windows/Linux
there's no folder picker: "Add a folder" asks for a typed path, and attached files are
uploaded (copied into the data folder; removing them deletes the copy).

Environment: `PORT` (default 47651), `WORKBENCH_DATA_DIR` (Workbench sets it; standalone
default `~/Library/Application Support/Workbench/data/doc-chat` on macOS,
`%LOCALAPPDATA%\Workbench\data\doc-chat` on Windows), `OLLAMA_URL`
(default `http://127.0.0.1:11434`), `CHAT_MODEL`, `EMBED_MODEL`.

## How it works
- Files are split into ~1,200-character passages. Each passage gets an embedding
  (`nomic-embed-text`) and goes into a keyword index (SQLite FTS5).
- A question pulls the best passages using both meaning and exact words, and the chat
  model answers from only those passages.
- Scanned PDFs (images with no text layer) can't be read; they're listed under Sources.
  The PDF Editor's OCR can make them searchable.
- Saved chats are JSON files in the data folder (`chats/`), one per chat. The model sees a chat's
  last six messages.

## Security
- The server listens on 127.0.0.1 only; requests with another Host header are refused
  (blocks DNS rebinding); POSTs must be JSON (blocks cross-site form posts); uploads need
  a custom header.
- "Open file" works only for indexed files.

## Tests
```sh
uv pip install --python .venv -r requirements.txt -r requirements-dev.txt
.venv/bin/python -m pytest -q
```
The tests fake the models and a fake Ollama server, so they need neither Ollama nor
a download. They use ports 47660–47667 (plus a random free port for the fake Ollama).
