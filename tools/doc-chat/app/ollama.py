"""The local Ollama server: finding it, starting it, pulling models, and a minimal
client. Everything stays on this computer (127.0.0.1); nothing is uploaded anywhere."""
from __future__ import annotations

import ipaddress
import json
import logging
import os
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx

from . import ollama_install, sysutil

log = logging.getLogger("doc-chat")

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434")
CHAT_MODEL = os.environ.get("CHAT_MODEL", "gemma3:12b")
EMBED_MODEL = os.environ.get("EMBED_MODEL", "nomic-embed-text")
DOWNLOAD_URL = "https://ollama.com/download"


def is_loopback(url: str) -> bool:
    host = httpx.URL(url).host
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost" or host.endswith(".localhost")


# trust_env: proxies from the environment or the system settings
_client = httpx.Client(base_url=OLLAMA_URL, timeout=httpx.Timeout(300, connect=5),
                       trust_env=not is_loopback(OLLAMA_URL))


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
        return _client.get("/api/version", timeout=timeout).status_code == 200
    except httpx.HTTPError:
        return False


def _model_names() -> list[str] | None:
    try:
        tags = _client.get("/api/tags", timeout=5).json()
    except (httpx.HTTPError, ValueError):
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
            with _client.stream("POST", "/api/pull", json={"model": model, "stream": True},
                                timeout=httpx.Timeout(None, connect=5)) as r:
                r.raise_for_status()
                for line in r.iter_lines():
                    if self._stopping:
                        return
                    if not line:
                        continue
                    data = json.loads(line)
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
    r = _client.post(
        "/api/embed",
        json={"model": EMBED_MODEL, "input": [prefix + t for t in texts], "keep_alive": "30m"},
    )
    r.raise_for_status()
    return r.json()["embeddings"]


def unavailable(e: Exception) -> bool:
    """Whether every request would fail now: no answer from Ollama, or no such model (404)."""
    return isinstance(e, httpx.TransportError) or (
        isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 404)


def chat_stream(messages: list[dict]) -> Iterator[str]:
    with _client.stream(
        "POST",
        "/api/chat",
        json={
            "model": CHAT_MODEL,
            "messages": messages,
            "stream": True,
            "keep_alive": "30m",
            "options": {"temperature": 0.2, "num_ctx": 16384},
        },
    ) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if not line:
                continue
            data = json.loads(line)
            if data.get("error"):
                raise RuntimeError(data["error"])
            piece = data.get("message", {}).get("content", "")
            if piece:
                yield piece
            if data.get("done"):
                break
