"""Per-OS helpers: data/bin/downloads folders, file names, absolute paths, child processes.

Everything platform-specific in Media Extractor goes through here, so the rest of the
code is the same on macOS, Windows and Linux.
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
from pathlib import Path

TOOL_ID = "media-extractor"
WINDOWS = sys.platform == "win32"
MAC = sys.platform == "darwin"


# ---------------------------------------------------------------- folders

def _workbench_root(platform: str = sys.platform, env: dict | None = None) -> Path:
    """The Workbench data folder the desktop shell uses (for standalone runs)."""
    env = os.environ if env is None else env
    home = Path(env.get("HOME") or env.get("USERPROFILE") or Path.home())
    if platform == "win32":
        base = env.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        return Path(base) / "Workbench"
    if platform == "darwin":
        return home / "Library" / "Application Support" / "Workbench"
    return Path(env.get("XDG_DATA_HOME") or home / ".local" / "share") / "workbench"


def data_dir(platform: str = sys.platform, env: dict | None = None) -> Path:
    """WORKBENCH_DATA_DIR (set by the shell), else <Workbench data>/data/media-extractor."""
    env = os.environ if env is None else env
    if env.get("WORKBENCH_DATA_DIR"):
        return Path(env["WORKBENCH_DATA_DIR"])
    return _workbench_root(platform, env) / "data" / TOOL_ID


def bin_dir(platform: str = sys.platform, env: dict | None = None) -> Path:
    """WORKBENCH_BIN_DIR (set by the shell), else <Workbench data>/bin."""
    env = os.environ if env is None else env
    if env.get("WORKBENCH_BIN_DIR"):
        return Path(env["WORKBENCH_BIN_DIR"])
    return _workbench_root(platform, env) / "bin"


def _windows_downloads() -> str | None:
    """FOLDERID_Downloads via SHGetKnownFolderPath (follows a moved Downloads folder)."""
    try:
        import ctypes
        import uuid
        from ctypes import wintypes

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        u = uuid.UUID("{374DE290-123F-4565-9164-39C4925E467B}")
        guid = GUID(u.fields[0], u.fields[1], u.fields[2],
                    (ctypes.c_ubyte * 8).from_buffer_copy(u.bytes[8:]))
        out = ctypes.c_wchar_p()
        shell32 = ctypes.windll.shell32  # type: ignore[attr-defined]
        if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(out)) != 0:
            return None
        try:
            return out.value
        finally:
            ctypes.windll.ole32.CoTaskMemFree(out)  # type: ignore[attr-defined]
    except Exception:
        return None


def downloads_dir(platform: str = sys.platform, env: dict | None = None) -> Path:
    """MEDIA_EXTRACTOR_DOWNLOADS_DIR, else the user's Downloads folder."""
    env = os.environ if env is None else env
    if env.get("MEDIA_EXTRACTOR_DOWNLOADS_DIR"):
        return Path(env["MEDIA_EXTRACTOR_DOWNLOADS_DIR"])
    if platform == "win32":
        known = _windows_downloads() if WINDOWS else None
        if known:
            return Path(known)
        profile = env.get("USERPROFILE") or str(Path.home())
        return Path(profile) / "Downloads"
    if platform not in ("darwin", "win32"):
        xdg = _xdg_download_dir(env)
        if xdg:
            return xdg
    home = Path(env.get("HOME") or Path.home())
    return home / "Downloads"


def _xdg_download_dir(env) -> Path | None:
    home = Path(env.get("HOME") or Path.home())
    cfg = Path(env.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
    try:
        for line in cfg.read_text(encoding="utf-8").splitlines():
            m = re.match(r'\s*XDG_DOWNLOAD_DIR="(.*)"\s*$', line)
            if m:
                return Path(m.group(1).replace("$HOME", str(home)))
    except OSError:
        pass
    return None


# ---------------------------------------------------------------- names and paths

WINDOWS_RESERVED = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
    + [f"COM{i}" for i in range(1, 10)] + [f"LPT{i}" for i in range(1, 10)]
    + ["COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³"]
)
_BAD_CHARS = re.compile(r'[\x00-\x1f\x7f/\\:*?"<>|]')


def fix_reserved(stem: str) -> str:
    """'CON' → '_CON' (also 'con.backup' etc.): Windows can't create those names."""
    if stem.split(".")[0].strip().upper() in WINDOWS_RESERVED:
        return "_" + stem
    return stem


def safe_stem(stem: str | None, fallback: str, max_bytes: int = 200) -> str:
    """A file name stem valid on Windows, macOS and Linux (from an untrusted source)."""
    stem = _BAD_CHARS.sub("_", stem or "")
    stem = re.sub(r"\s+", " ", stem).strip().lstrip(".").rstrip(". ").strip()
    if len(stem.encode()) > max_bytes:
        stem = stem.encode()[:max_bytes].decode("utf-8", "ignore").rstrip(". ").strip()
    return fix_reserved(stem) if stem else fallback


_EXT = re.compile(r"\.[A-Za-z0-9]{1,10}$")


def safe_name(name: str | None, fallback: str, max_bytes: int = 200) -> str:
    """A file name valid on Windows, macOS and Linux (from an untrusted source).

    Drops any folder part, replaces characters Windows forbids, strips leading dots
    (no hidden files) and trailing dots/spaces, avoids reserved device names and caps
    the length in UTF-8 bytes, keeping the extension.
    """
    name = (name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    m = _EXT.search(name)
    ext = m.group(0) if m and m.start() > 0 else ""
    stem = name[: len(name) - len(ext)] if ext else name
    stem = safe_stem(stem, "", max_bytes - len(ext))
    if not stem:
        return fallback
    return stem + ext


def is_abs(p: str) -> bool:
    """Absolute path. On Windows it must have a drive or be UNC ('C:\\x', '\\\\server\\share\\x')."""
    if not os.path.isabs(p):
        return False
    if WINDOWS:
        return bool(os.path.splitdrive(p)[0])
    return True


def path_key(p: str) -> str:
    """Comparison key for paths on case-insensitive file systems (Windows, macOS default)."""
    p = os.path.normcase(p)
    return p.casefold() if (WINDOWS or MAC) else p


def is_hidden(path: str, name: str | None = None) -> bool:
    name = name if name is not None else os.path.basename(path)
    if name.startswith("."):
        return True
    if WINDOWS:
        try:
            attrs = os.stat(path, follow_symlinks=False).st_file_attributes  # type: ignore[attr-defined]
            return bool(attrs & 0x2)  # FILE_ATTRIBUTE_HIDDEN
        except (OSError, AttributeError):
            return False
    return False


def ff_path(p: str) -> str:
    """A path argument for ffmpeg that is never read as an option or protocol.

    ffmpeg's file protocol strips 'file:' and opens the rest as-is, which also works
    for Windows drive and UNC paths ('file:C:\\x.mp4').
    """
    return "file:" + p


# ---------------------------------------------------------------- child processes

def popen_kwargs() -> dict:
    """Keyword arguments for subprocess.Popen / asyncio.create_subprocess_exec.

    POSIX: its own session (process group), so a kill reaches the whole tree.
    Windows: its own process group (CTRL_BREAK sent to us doesn't hit it) and no console
    window. The desktop shell's Job Object still kills it if we die.
    """
    if WINDOWS:
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
        return {"creationflags": flags}
    return {"start_new_session": True}


def run_kwargs() -> dict:
    """For short subprocess.run calls (ffmpeg -version etc.): no console window on Windows."""
    if WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW}  # type: ignore[attr-defined]
    return {}


def kill_tree(proc) -> None:
    """Kill a child started with popen_kwargs() (subprocess.Popen or asyncio Process)."""
    if proc.returncode is not None:
        return
    if not WINDOWS:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    try:
        proc.kill()  # TerminateProcess on Windows
    except (ProcessLookupError, OSError):
        pass


def exe(name: str) -> str:
    return name + ".exe" if WINDOWS else name
