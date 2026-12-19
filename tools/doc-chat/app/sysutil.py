"""Cross-platform helpers: the data folder, finding programs, starting and stopping
child processes, and opening files with their default app."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

TOOL_ID = "doc-chat"
IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform == "win32"

# Child processes on Windows: no console window popping up.
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
WIN_RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)$", re.I)


def data_root() -> Path:
    """Workbench's per-user data folder (used when run without Workbench)."""
    if IS_MAC:
        return Path.home() / "Library" / "Application Support" / "Workbench"
    if IS_WIN:
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "Workbench"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "workbench"


def data_dir() -> Path:
    """WORKBENCH_DATA_DIR (set by Workbench), else DATA_DIR, else the per-OS default."""
    env = os.environ.get("WORKBENCH_DATA_DIR") or os.environ.get("DATA_DIR")
    if env:
        return Path(env).expanduser()
    return data_root() / "data" / TOOL_ID


def find_program(name: str, extra: list[str] | None = None) -> str | None:
    """`name` on PATH, else the first existing file in `extra`."""
    hit = shutil.which(name)
    if hit:
        return hit
    for p in extra or []:
        if p and os.path.isfile(p):
            return p
    return None


def popen_kwargs() -> dict:
    """Keyword arguments for a background child process."""
    if IS_WIN:
        return {"creationflags": NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {}


def stop_process(proc: subprocess.Popen, timeout: float = 5.0) -> None:
    """Stop a child we started (and, on Windows, its own children)."""
    if proc.poll() is not None:
        return
    try:
        if IS_WIN:
            # No shared console, so no Ctrl+Break: end the whole tree.
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                           capture_output=True, timeout=timeout, creationflags=NO_WINDOW)
        else:
            proc.terminate()
        proc.wait(timeout=timeout)
    except (subprocess.TimeoutExpired, OSError):
        proc.kill()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass


def open_in_default_app(path: str) -> None:
    if IS_WIN:
        os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
    elif IS_MAC:
        subprocess.run(["open", path], check=False)
    else:
        subprocess.Popen(["xdg-open", path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def safe_filename(name: str, default: str = "document") -> str:
    """A file name that is valid on macOS and Windows."""
    name = re.sub(r"[^\w .()\-\[\]]", "_", name).strip(" .") or default
    if WIN_RESERVED.match(name.partition(".")[0]):
        name = "_" + name
    if len(name) > 200:
        p = Path(name)
        name = p.stem[: 200 - len(p.suffix)] + p.suffix
    return name
