"""Download and install Ollama for the user, on macOS and Windows.

The same file is in tools/doc-chat/app and tools/pdf-editor/app (a test keeps them identical).

1. Download Ollama's official release from GitHub, and its sha256sum.txt.
2. Check the SHA-256, then the code signature: on Windows a valid Authenticode signature by
   Ollama Inc.; on macOS Developer ID team 3MU9H2V9Y9 (Ollama's), notarized.
3. Windows: run OllamaSetup.exe silently (a per-user install, no admin).
   macOS: put Ollama.app in ~/Applications (no admin). Doc Chat then runs `ollama serve`.
Nothing runs unless every check passes. The download is deleted afterwards.
"""
from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Callable

log = logging.getLogger("ollama-install")

RELEASES = "https://github.com/ollama/ollama/releases/latest/download/"
ASSETS = {"darwin": "Ollama-darwin.zip", "win32": "OllamaSetup.exe"}
MAC_TEAM = "3MU9H2V9Y9"
MAC_REQUIREMENT = f'anchor apple generic and certificate leaf[subject.OU] = "{MAC_TEAM}"'
WIN_SIGNER = "O=Ollama Inc."
FREE_SPACE_FACTOR = 3        # the download, plus what it unpacks to
LOCK_STALE_SECONDS = 3 * 3600
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def asset() -> str | None:
    """The release file for this system, or None where the installer isn't offered."""
    return ASSETS.get(sys.platform)


def mac_destination() -> Path:
    return Path.home() / "Applications" / "Ollama.app"


class InstallError(Exception):
    """A step failed; the message is shown to the user."""


def _run(argv: list[str], timeout: float, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env,
                          creationflags=NO_WINDOW if sys.platform == "win32" else 0)


def verify_mac(app: Path) -> None:
    """Ollama's own signature (team 3MU9H2V9Y9), intact, and accepted by Gatekeeper."""
    r = _run(["codesign", "--verify", "--deep", "--strict", f"-R={MAC_REQUIREMENT}", str(app)], 300)
    if r.returncode != 0:
        raise InstallError(f"The download isn't signed by Ollama ({(r.stderr or r.stdout).strip()}).")
    r = _run(["spctl", "--assess", "--type", "execute", str(app)], 120)
    if r.returncode != 0:
        raise InstallError(f"macOS doesn't accept the download ({(r.stderr or r.stdout).strip()}).")


def verify_windows(exe: Path) -> None:
    """A valid Authenticode signature whose signer is Ollama Inc."""
    script = ("$s = Get-AuthenticodeSignature -LiteralPath $env:WB_OLLAMA_SETUP; "
              "\"$($s.Status)|$($s.SignerCertificate.Subject)\"")
    env = dict(os.environ, WB_OLLAMA_SETUP=str(exe))
    r = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], 300, env)
    status, _, subject = r.stdout.strip().partition("|")
    if r.returncode != 0 or status != "Valid" or WIN_SIGNER not in subject:
        raise InstallError(f"The download isn't signed by Ollama ({status or r.stderr.strip()}: {subject}).")


def install_mac(zip_path: Path, work: Path) -> None:
    dest = mac_destination()
    if dest.exists():
        raise InstallError(f"{dest} already exists. Open it once, then Retry.")
    staging = work / "unpacked"
    shutil.rmtree(staging, ignore_errors=True)
    r = _run(["ditto", "-x", "-k", str(zip_path), str(staging)], 600)
    app = staging / "Ollama.app"
    if r.returncode != 0 or not app.is_dir():
        raise InstallError(f"Couldn't unpack the download ({r.stderr.strip()}).")
    verify_mac(app)
    if not (app / "Contents" / "Resources" / "ollama").is_file():
        raise InstallError("The download doesn't contain the ollama program.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(app), str(dest))
    shutil.rmtree(staging, ignore_errors=True)


def install_windows(exe: Path, work: Path) -> None:
    verify_windows(exe)
    r = _run([str(exe), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-"], 1800)
    if r.returncode != 0:
        raise InstallError(f"Ollama's installer stopped with exit code {r.returncode}.")


class Installer:
    """One install at a time, across tools (a lock file in the shared work folder)."""

    def __init__(self, work_dir: Path, on_done: Callable[[], object] = lambda: None,
                 base_url: str = RELEASES, name: str | None = None,
                 install: Callable[[Path, Path], None] | None = None) -> None:
        self.work = work_dir
        self.on_done = on_done
        self.base_url = base_url
        self.name = name or asset()
        self._install = install or (install_mac if sys.platform == "darwin" else install_windows)
        self.lock = threading.Lock()
        self.state: str | None = None    # downloading | verifying | installing | done | error
        self.done = 0
        self.total = 0
        self.error = ""
        self._thread: threading.Thread | None = None

    def supported(self) -> bool:
        return self.name is not None

    def busy(self) -> bool:
        return self.state in ("downloading", "verifying", "installing")

    def status(self) -> dict | None:
        if self.state is None:
            return None
        return {"state": self.state, "done": self.done, "total": self.total, "error": self.error}

    def start(self) -> bool:
        """Start in the background. False if not offered here or already running."""
        if not self.supported():
            return False
        with self.lock:
            if self._thread and self._thread.is_alive():
                return False
            self.state, self.done, self.total, self.error = "downloading", 0, 0, ""
            self._thread = threading.Thread(target=self._run, daemon=True, name="ollama-install")
            self._thread.start()
        return True

    # ---- the work ---------------------------------------------------------------

    def _take_lock(self) -> Path:
        self.work.mkdir(parents=True, exist_ok=True)
        lock = self.work / "installing.lock"
        try:
            if time.time() - lock.stat().st_mtime > LOCK_STALE_SECONDS:
                lock.unlink()
        except FileNotFoundError:
            pass
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except FileExistsError:
            raise InstallError("Ollama is already being installed (from another Workbench tool).") from None
        return lock

    def _expected_sha256(self) -> str:
        with urllib.request.urlopen(self.base_url + "sha256sum.txt", timeout=60) as r:  # noqa: S310 - fixed https URL
            for line in r.read().decode("utf-8", "replace").splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[1].lstrip("*./") == self.name:
                    return parts[0].lower()
        raise InstallError(f"Ollama's release has no checksum for {self.name}.")

    def _download(self, dest: Path) -> str:
        h = hashlib.sha256()
        with urllib.request.urlopen(self.base_url + self.name, timeout=60) as r:  # noqa: S310 - fixed https URL
            self.total = int(r.headers.get("Content-Length") or 0)
            free = shutil.disk_usage(self.work).free
            if self.total and free < self.total * FREE_SPACE_FACTOR:
                need = self.total * FREE_SPACE_FACTOR / 1e9
                raise InstallError(f"Not enough free disk space: Ollama needs about {need:.1f} GB "
                                   f"({free / 1e9:.1f} GB free).")
            with open(dest, "wb") as out:
                while chunk := r.read(1 << 20):
                    out.write(chunk)
                    h.update(chunk)
                    self.done += len(chunk)
        if self.total and self.done != self.total:
            raise InstallError("The download was cut off. Check the internet connection and try again.")
        return h.hexdigest()

    def _run(self) -> None:
        file = self.work / (self.name or "download")
        lock, error = None, ""
        try:
            lock = self._take_lock()
            expected = self._expected_sha256()
            log.info("downloading %s", self.base_url + self.name)
            got = self._download(file)
            self.state = "verifying"
            if got != expected:
                raise InstallError("The download is damaged (its checksum doesn't match). Try again.")
            self.state = "installing"
            self._install(file, self.work)
        except InstallError as e:
            error = str(e)
        except Exception as e:  # noqa: BLE001 - whatever failed, unlock and say so
            error = f"Couldn't install Ollama: {e}"
        for f in (file, lock) if lock else ():      # without the lock, the download is another tool's
            try:
                f.unlink(missing_ok=True)
            except OSError as e:
                log.warning("couldn't delete %s: %s", f, e)
        if error:
            log.warning("Ollama install failed: %s", error)
            self.error, self.state = error, "error"
        else:
            log.info("Ollama installed")
            self.on_done()
            self.state = "done"
