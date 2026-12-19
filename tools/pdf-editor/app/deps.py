"""Optional helper programs: Tesseract (OCR, through OCRmyPDF) and Ghostscript.

Both are found on PATH or in their usual install folders; neither is required for
anything but OCR. OCRmyPDF 17+ rasterizes with pypdfium2, so it needs Ghostscript
only on platforms where an older OCRmyPDF is pinned (Intel Macs, see requirements.txt).
"""
from __future__ import annotations

import glob
import importlib.metadata
import os
import re
import subprocess
import threading
import time

from . import sysutil

TESSERACT_WIN_URL = "https://github.com/UB-Mannheim/tesseract/wiki"
GHOSTSCRIPT_URL = "https://ghostscript.com/releases/gsdnld.html"


def _version_key(path: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", os.path.basename(os.path.dirname(os.path.dirname(path)))))


def tesseract_candidates() -> list[str]:
    if sysutil.IS_MAC:
        return ["/opt/homebrew/bin/tesseract", "/usr/local/bin/tesseract", "/opt/local/bin/tesseract"]
    if sysutil.IS_WIN:
        out = [os.path.join(pf, "Tesseract-OCR", "tesseract.exe") for pf in sysutil.program_files()]
        la = os.environ.get("LOCALAPPDATA")
        if la:
            out.append(os.path.join(la, "Programs", "Tesseract-OCR", "tesseract.exe"))
            out.append(os.path.join(la, "Tesseract-OCR", "tesseract.exe"))
        return out
    return ["/usr/bin/tesseract", "/usr/local/bin/tesseract"]


def ghostscript_candidates() -> list[str]:
    if sysutil.IS_MAC:
        return ["/opt/homebrew/bin/gs", "/usr/local/bin/gs", "/opt/local/bin/gs"]
    if sysutil.IS_WIN:
        found = []
        for pf in sysutil.program_files():
            found += glob.glob(os.path.join(pf, "gs", "gs*", "bin", "gswin64c.exe"))
        return sorted(found, key=_version_key, reverse=True)     # newest first
    return ["/usr/bin/gs", "/usr/local/bin/gs"]


def find_tesseract() -> str | None:
    return sysutil.find_program("tesseract", tesseract_candidates())


def find_ghostscript() -> str | None:
    return sysutil.find_program("gswin64c" if sysutil.IS_WIN else "gs", ghostscript_candidates())


def ocrmypdf_version() -> str | None:
    try:
        return importlib.metadata.version("ocrmypdf")
    except importlib.metadata.PackageNotFoundError:
        return None


def ocr_needs_ghostscript() -> bool:
    v = ocrmypdf_version()
    m = re.match(r"(\d+)", v or "")
    return bool(m and int(m.group(1)) < 17)


def tool_env(base: dict | None = None) -> dict:
    """An environment whose PATH finds Tesseract and Ghostscript wherever they were found."""
    env = dict(os.environ if base is None else base)
    dirs = []
    for exe in (find_tesseract(), find_ghostscript()):
        if exe:
            d = os.path.dirname(exe)
            if d not in dirs:
                dirs.append(d)
    if dirs:
        env["PATH"] = os.pathsep.join(dirs + [env.get("PATH", "")])
    return env


def _run_version(exe: str | None, args: list[str], pattern: str) -> str | None:
    if not exe:
        return None
    try:
        r = subprocess.run([exe, *args], capture_output=True, text=True, timeout=15, **sysutil.no_window())
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(pattern, (r.stdout or "") + (r.stderr or ""))
    return m.group(1) if m else "unknown"


def install_hint(missing: list[str]) -> str:
    """How to install what's missing, for this platform."""
    if not missing:
        return ""
    if sysutil.IS_MAC:
        pkgs = " ".join({"tesseract": "tesseract", "ghostscript": "ghostscript"}[m] for m in missing)
        return f"Install with Homebrew (https://brew.sh): brew install {pkgs}"
    if sysutil.IS_WIN:
        parts = []
        if "tesseract" in missing:
            parts.append(f"Tesseract: the UB Mannheim installer from {TESSERACT_WIN_URL}")
        if "ghostscript" in missing:
            parts.append(f"Ghostscript (64-bit): {GHOSTSCRIPT_URL}")
        return "Install " + "; ".join(parts) + ". Then try again (no restart needed)."
    pkgs = " ".join({"tesseract": "tesseract-ocr", "ghostscript": "ghostscript"}[m] for m in missing)
    return f"Install with your package manager, e.g. sudo apt install {pkgs}"


def languages_hint() -> str:
    if sysutil.IS_MAC:
        return "Install more with: brew install tesseract-lang"
    if sysutil.IS_WIN:
        return "Run the Tesseract installer again and pick the languages under “Additional language data”."
    return "Install more with your package manager (e.g. sudo apt install tesseract-ocr-deu)."


def ocr_status() -> dict:
    """What OCR needs and what's there. Runs the programs (~0.1 s); see `cached`."""
    tess = find_tesseract()
    gs = find_ghostscript()
    needs_gs = ocr_needs_ghostscript()
    missing = []
    if not tess:
        missing.append("tesseract")
    if needs_gs and not gs:
        missing.append("ghostscript")
    return {
        "ocrmypdf": ocrmypdf_version(),
        "tesseract": _run_version(tess, ["--version"], r"tesseract\s+v?([\d.]+)"),
        "ghostscript": _run_version(gs, ["--version"], r"([\d.]+)"),
        "tesseract_path": tess,
        "ghostscript_path": gs,
        "needs_ghostscript": needs_gs,
        "available": not missing and ocrmypdf_version() is not None,
        "missing": missing,
        "install": install_hint(missing),
    }


class Cached:
    """ocr_status() refreshed in the background at most every `ttl` seconds, so
    /api/health stays fast and notices a Tesseract installed while running."""

    def __init__(self, ttl: float = 20.0):
        self.ttl = ttl
        self.value: dict | None = None
        self.at = 0.0
        self.lock = threading.Lock()
        self.busy = False

    def refresh(self) -> dict:
        v = ocr_status()
        self.value, self.at = v, time.monotonic()
        return v

    def get(self) -> dict:
        if self.value is None:
            return self.refresh()
        if time.monotonic() - self.at > self.ttl:
            with self.lock:
                if not self.busy:
                    self.busy = True

                    def run():
                        try:
                            self.refresh()
                        finally:
                            self.busy = False
                    threading.Thread(target=run, daemon=True).start()
        return self.value
