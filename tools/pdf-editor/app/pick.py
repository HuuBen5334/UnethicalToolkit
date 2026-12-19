"""Native macOS file pickers via osascript: the fallback when the page isn't
running inside Workbench (which has its own pickers). Not available on other
systems: there the page uses Workbench's bridge, or browser uploads / typed paths."""
from __future__ import annotations

import subprocess
from pathlib import Path

from . import sysutil
from .errors import ApiError

AVAILABLE = sysutil.IS_MAC

SCRIPTS = Path(__file__).parent / "applescript"
UTI = {
    "pdf": "com.adobe.pdf", "png": "public.png", "jpg": "public.jpeg", "jpeg": "public.jpeg",
    "tif": "public.tiff", "tiff": "public.tiff", "heic": "public.heic", "heif": "public.heif",
    "gif": "com.compuserve.gif", "bmp": "com.microsoft.bmp", "webp": "org.webmproject.webp",
    "txt": "public.plain-text", "md": "net.daringfireball.markdown",
    "docx": "org.openxmlformats.wordprocessingml.document",
}


def command(kind: str, types: list[str] | None = None, multiple: bool = False,
            suggested_name: str | None = None, prompt: str | None = None) -> list[str]:
    types = [t.lower().lstrip(".") for t in (types or []) if isinstance(t, str) and t.strip()]
    if kind == "open":
        argv = [prompt or "Choose a file", "1" if multiple else "0", *[UTI.get(t, t) for t in types]]
    elif kind == "save":
        argv = [prompt or "Save as", suggested_name or ("Untitled." + (types[0] if types else "pdf"))]
    elif kind == "folder":
        argv = [prompt or "Choose a folder"]
    else:
        raise ApiError(400, "kind must be open, save or folder.")
    return ["/usr/bin/osascript", str(SCRIPTS / f"{kind}.applescript"), *argv]


def pick(kind: str, types: list[str] | None = None, multiple: bool = False,
         suggested_name: str | None = None, prompt: str | None = None) -> list[str]:
    cmd = command(kind, types, multiple, suggested_name, prompt)
    if not AVAILABLE:
        raise ApiError(501, "No native file picker on this system: open PDFs in Workbench, or drop them here.",
                       "picker_unavailable")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    except subprocess.TimeoutExpired:
        return []
    if r.returncode != 0:
        if "-128" in r.stderr:            # user cancelled
            return []
        raise ApiError(500, f"File picker failed: {r.stderr.strip()[:200]}", "picker_failed")
    paths = [line.strip() for line in r.stdout.splitlines() if line.strip()]
    if kind == "save" and paths:
        ext = "." + ((types or ["pdf"])[0].lower().lstrip("."))
        if not paths[0].lower().endswith(ext):
            paths[0] += ext
    if kind == "folder":
        paths = [p.rstrip("/") or "/" for p in paths]
    return paths
