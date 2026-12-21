"""The local Ollama server: finding it, starting it, pulling models, and a minimal
client. Everything stays on this computer (127.0.0.1); nothing is uploaded anywhere."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from . import ollama_install, sysutil

log = logging.getLogger("pdf-editor.ollama")

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
CHAT_MODEL = os.environ.get("CHAT_MODEL", "gemma3:12b")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "nomic-embed-text")
DOWNLOAD_URL = "https://ollama.com/download"



def _request(method: str, path: str, body: dict | None = None, timeout: float = 300):
    """Python's own HTTP client (Ollama's API is plain JSON over HTTP on this machine)."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(OLLAMA_URL + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"} if data else {})
    return urllib.request.urlopen(req, timeout=timeout)  # noqa: S310 - fixed local URL


def _json(method: str, path: str, body: dict | None = None, timeout: float = 300) -> dict:
    with _request(method, path, body, timeout) as r:
        return json.loads(r.read() or b"{}")


def _lines(path: str, body: dict, timeout: float | None = None):
    """POST and yield each JSON line of a streamed answer."""
    with _request("POST", path, body, timeout if timeout is not None else 600) as r:
        for raw in r:
            raw = raw.strip()
            if raw:
                yield json.loads(raw)


# ---- finding and starting Ollama ---------------------------------------------------

def candidate_paths() -> list[str]:
    """Where the Ollama installers put the `ollama` program (besides PATH)."""
    home = Path.home()
    if sysutil.IS_MAC:
        return [
            "/Applications/Ollama.app/Contents/Resources/ollama",
            str(home / "Applications/Ollama.app/Contents/Resources/ollama"),
            "/opt/homebrew/bin/ollama",
            "/usr/local/bin/ollama",
        ]
    if sysutil.IS_WIN:
        out = []
        for var, rel in (("LOCALAPPDATA", ("Programs", "Ollama")), ("ProgramFiles", ("Ollama",))):
            base = os.environ.get(var)
            if base:
                out.append(os.path.join(base, *rel, "ollama.exe"))
        return out
    return ["/usr/local/bin/ollama", "/usr/bin/ollama", str(home / ".local/bin/ollama")]


def find_binary() -> str | None:
    return sysutil.find_program("ollama", candidate_paths())


def serve_argv(exe: str) -> list[str]:
    return [exe, "serve"]


def api_up(timeout: float = 2.0) -> bool:
    try:
        with _request("GET", "/api/version", timeout=timeout) as r:
            return r.status == 200
    except (OSError, urllib.error.URLError):
        return False


def _model_names() -> list[str] | None:
    try:
        tags = _json("GET", "/api/tags", timeout=5)
    except (OSError, urllib.error.URLError, ValueError):
        return None
    return [m.get("name") or m.get("model") or "" for m in tags.get("models", [])]


def _has(names: list[str], model: str) -> bool:
    return any(n == model or n == f"{model}:latest" for n in names)


class Manager:
    """Makes sure Ollama is running and the models are there.

    - API already up (Ollama app running, or a service): use it, never stop it.
    - Installed but not running: start `ollama serve`, and stop it again on shutdown.
    - Not installed: state "missing"; the page links to the download.
    - Missing models are pulled once, with progress (`pull`)."""

    def __init__(self, log_dir: Path | None = None):
        self.lock = threading.Lock()
        self.state = "idle"            # idle | checking | starting | running | missing | error
        self.error: str | None = None
        self.proc: subprocess.Popen | None = None   # the `ollama serve` we started
        self.pull: dict | None = None   # {model, status, completed, total}
        self.pull_error: str | None = None
        self.log_dir = log_dir
        self.on_models_ready: Callable[[], None] | None = None
        self._thread: threading.Thread | None = None
        self._stopping = False

    # ---- lifecycle
    def ensure(self) -> bool:
        """Start the check / start / pull sequence in the background (once at a time)."""
        with self.lock:
            if self._thread and self._thread.is_alive():
                return False
            self.error = None
            self.pull_error = None
            self._thread = threading.Thread(target=self._run, daemon=True, name="ollama-ensure")
            self._thread.start()
            return True

    def _run(self) -> None:
        try:
            self.state = "checking"
            if not api_up():
                exe = find_binary()
                if not exe:
                    self.state = "missing"
                    return
                self.state = "starting"
                self._start(exe)
                deadline = time.monotonic() + 45
                while not api_up(1.0):
                    if self._stopping:
                        return
                    if self.proc is not None and self.proc.poll() is not None:
                        raise RuntimeError(f"`ollama serve` exited with code {self.proc.returncode}"
                                           + (f"; see {self._log_path()}" if self._log_path() else ""))
                    if time.monotonic() > deadline:
                        raise RuntimeError("Ollama didn't answer within 45 seconds.")
                    time.sleep(0.5)
            self.state = "running"
            self._pull_missing()
        except Exception as e:  # noqa: BLE001
            log.warning("Ollama: %s", e)
            self.state = "error"
            self.error = str(e)

    def _log_path(self) -> Path | None:
        return self.log_dir / "ollama.log" if self.log_dir else None

    def _start(self, exe: str) -> None:
        env = dict(os.environ)
        env.setdefault("OLLAMA_HOST", "127.0.0.1:11434")   # this computer only
        env.setdefault("OLLAMA_FLASH_ATTENTION", "1")
        env.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")
        out = subprocess.DEVNULL
        lp = self._log_path()
        if lp:
            lp.parent.mkdir(parents=True, exist_ok=True)
            out = open(lp, "ab")  # noqa: SIM115 - kept open for the child's lifetime
        log.info("Starting %s serve", exe)
        self.proc = subprocess.Popen(serve_argv(exe), stdin=subprocess.DEVNULL, stdout=out,
                                     stderr=subprocess.STDOUT, env=env, **sysutil.popen_kwargs())
        if out is not subprocess.DEVNULL:
            out.close()

    def stop(self) -> None:
        """Stop `ollama serve` if (and only if) we started it."""
        self._stopping = True
        proc, self.proc = self.proc, None
        if proc is not None:
            log.info("Stopping the Ollama server this app started (pid %s)", proc.pid)
            sysutil.stop_process(proc)

    # ---- models
    def _pull_missing(self) -> None:
        names = _model_names() or []
        for model in (EMBED_MODEL, CHAT_MODEL):     # the small one first
            if not _has(names, model):
                self.pull_model(model)
                if self.pull_error:
                    return
        if self.on_models_ready:
            self.on_models_ready()

    def pull_model(self, model: str) -> None:
        """Download a model through Ollama's API, keeping progress in self.pull."""
        layers: dict[str, tuple[int, int]] = {}
        self.pull = {"model": model, "status": "starting", "completed": 0, "total": 0}
        try:
            for data in _lines("/api/pull", {"model": model, "stream": True}, timeout=3600):
                if self._stopping:
                    return
                if data.get("error"):
                    raise RuntimeError(data["error"])
                if data.get("digest") and data.get("total"):
                    layers[data["digest"]] = (int(data.get("completed") or 0), int(data["total"]))
                self.pull = {
                    "model": model,
                    "status": data.get("status", ""),
                    "completed": sum(c for c, _ in layers.values()),
                    "total": sum(t for _, t in layers.values()),
                }
        except Exception as e:  # noqa: BLE001
            self.pull_error = f"Couldn't download {model}: {e}"
        finally:
            self.pull = None

    # ---- status
    def status(self) -> dict:
        names = _model_names()
        running = names is not None
        if running and self.state in ("missing", "error") and not self._stopping and not installer.busy():
            self.ensure()            # the user started Ollama meanwhile: check the models
        out = {
            "running": running,
            "state": self.state,
            "error": self.error,
            "installed": running or find_binary() is not None,
            "started_here": self.proc is not None,
            "download_url": DOWNLOAD_URL,
            "can_install": installer.supported(),
            "install": installer.status(),
            "chat_model": CHAT_MODEL,
            "embed_model": EMBED_MODEL,
            "chat_ready": bool(running and _has(names, CHAT_MODEL)),
            "embed_ready": bool(running and _has(names, EMBED_MODEL)),
            "pull": self.pull,
            "pull_error": self.pull_error,
        }
        return out


manager = Manager()
# "Install Ollama" in the page: download, verify and install it, then start it as above.
# Its folder is shared by the tools (their data folders' parent), so only one installs at a time.
installer = ollama_install.Installer(sysutil.data_dir().parent / ".ollama-install",
                                     on_done=lambda: manager.ensure())


def status() -> dict:
    return manager.status()


# ---- using the models ----------------------------------------------------------------

def embed(texts: list[str], kind: str) -> list[list[float]]:
    """kind: 'document' or 'query' (nomic-embed-text expects these prefixes)."""
    prefix = "search_document: " if kind == "document" else "search_query: "
    return _json("POST", "/api/embed",
                 {"model": EMBED_MODEL, "input": [prefix + t for t in texts], "keep_alive": "30m"})["embeddings"]


def chat_stream(messages: list[dict]) -> Iterator[str]:
    for data in _lines("/api/chat", {
        "model": CHAT_MODEL,
        "messages": messages,
        "stream": True,
        "keep_alive": "30m",
        "options": {"temperature": 0.2, "num_ctx": 16384},
    }):
        if data.get("error"):
            raise RuntimeError(data["error"])
        piece = data.get("message", {}).get("content", "")
        if piece:
            yield piece
        if data.get("done"):
            break
