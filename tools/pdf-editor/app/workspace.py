"""Open documents, their working copies and versions (undo/redo), Save/Save As,
and the recent-files list.

$DATA_DIR/work/<id>/vNNNN.pdf   one file per version (immutable once written)
$DATA_DIR/work/<id>/meta.json   state, reloaded on startup so a restart loses nothing
$DATA_DIR/work/<id>/orig.pdf    original bytes of an encrypted file
$DATA_DIR/work/<id>/thumbs/     PNG thumbnails per version/page/width
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import threading
import time
from collections import OrderedDict
from collections.abc import Iterator
from pathlib import Path

import pymupdf

from . import convert, ops
from .config import MAX_RECENT, MAX_VERSIONS, Settings
from .coords import as_list, rect_to_pdf
from .errors import ApiError
from .jobs import Jobs
from .pdfutil import disk_id, doc_info, fast_copy, plural, replace_into, temp_beside
from .textlayer import page_lines, span_json

log = logging.getLogger("pdf-editor")
MAIN_OPS = {"set_security", "remove_security"}


def same_file_key(path: str) -> str:
    """Compare paths the way the file system does (case-insensitive on Windows)."""
    return os.path.normcase(os.path.realpath(path))


class Reader:
    """Quick reads in the server process (thumbnails, text, info). PyMuPDF isn't
    thread-safe, so every call holds one lock; open documents are kept in an LRU."""

    def __init__(self, size: int = 8):
        self.lock = threading.RLock()
        self.size = size
        self.docs: OrderedDict[str, pymupdf.Document] = OrderedDict()

    def _open(self, path: str) -> pymupdf.Document:
        d = self.docs.pop(path, None)
        if d is None:
            d = pymupdf.open(path)
        self.docs[path] = d
        while len(self.docs) > self.size:
            _, old = self.docs.popitem(last=False)
            old.close()
        return d

    def info(self, path: str) -> dict:
        with self.lock:
            return doc_info(self._open(path))

    def thumb(self, path: str, pno: int, width: int) -> bytes:
        with self.lock:
            page = self._open(path)[pno]
            z = width / max(page.rect.width, 1)
            return page.get_pixmap(matrix=pymupdf.Matrix(z, z), alpha=False).tobytes("png")

    def text(self, path: str, pno: int) -> dict:
        with self.lock:
            page = self._open(path)[pno]
            to_pdf = lambda r: as_list(rect_to_pdf(page, r))  # noqa: E731
            lines = [{"bbox": to_pdf(l["bbox"]), "text": l["text"], "spans": [span_json(s, to_pdf) for s in l["spans"]]}
                     for l in page_lines(page)]
            return {"page": pno + 1, "lines": lines}

    def plain_text(self, path: str) -> Iterator[str]:
        """Each page's text; other reads can go in between."""
        pno = 0
        while True:
            with self.lock:
                doc = self._open(path)
                if pno >= doc.page_count:
                    return
                text = doc[pno].get_text("text")
            yield text
            pno += 1

    def forget(self, prefix: str) -> None:
        with self.lock:
            for p in [p for p in self.docs if p.startswith(prefix)]:
                self.docs.pop(p).close()


class Doc:
    FIELDS = ("id", "name", "path", "versions", "cur", "next_n", "saved", "original", "encrypted",
              "orig_file", "inherited", "opened_at", "disk")

    def __init__(self, ws: "Workspace", meta: dict):
        self.ws = ws
        self.lock = threading.Lock()
        self.info_cache: dict[int, dict] = {}
        for k in self.FIELDS:
            setattr(self, k, meta.get(k))
        self.dir = ws.settings.work_dir / self.id

    # ---- versions
    def file(self, n: int) -> Path:
        return self.dir / f"v{n:04d}.pdf"

    @property
    def current_file(self) -> Path:
        return self.file(self.cur)

    @property
    def original_file(self) -> Path:
        """The bytes that were opened."""
        return self.dir / self.orig_file if self.orig_file else self.file(self.original)

    def _idx(self) -> int:
        return next(i for i, e in enumerate(self.versions) if e["n"] == self.cur)

    @property
    def entry(self) -> dict:
        return self.versions[self._idx()]

    @property
    def security(self) -> dict | None:
        return self.entry.get("security")

    def info(self) -> dict:
        n = self.cur
        if n not in self.info_cache:
            self.info_cache[n] = self.ws.reader.info(os.fspath(self.file(n)))
        return self.info_cache[n]

    def _drop(self, n: int) -> None:
        self.ws.reader.forget(os.fspath(self.file(n)))   # close it first: Windows can't delete open files
        self.info_cache.pop(n, None)
        try:
            self.file(n).unlink(missing_ok=True)
            for t in (self.dir / "thumbs").glob(f"{n}-*.png"):
                t.unlink(missing_ok=True)
        except OSError as e:            # e.g. still being read on Windows; it goes when the doc closes
            log.warning("Couldn't delete old version %s: %s", n, e)

    def add_version(self, tmp: Path, op: str, info: dict | None = None, security="keep") -> None:
        """Make `tmp` the next version (after the current one; the redo branch goes)."""
        sec = self.security if security == "keep" else security
        n = self.next_n
        self.next_n += 1
        os.replace(tmp, self.file(n))
        i = self._idx()
        for e in self.versions[i + 1:]:
            self._drop(e["n"])
        self.versions = self.versions[: i + 1] + [{"n": n, "op": op, "security": sec}]
        self.cur = n
        if info is not None:
            self.info_cache[n] = info
        while len(self.versions) > MAX_VERSIONS:
            old = next((e for e in self.versions if e["n"] not in (self.cur, self.saved)), None)
            if old is None:
                break
            self.versions.remove(old)
            self._drop(old["n"])
        self.save_meta()

    def undo(self) -> None:
        i = self._idx()
        if i == 0:
            raise ApiError(409, "Nothing to undo.", "nothing_to_undo")
        self.cur = self.versions[i - 1]["n"]
        self.save_meta()

    def redo(self) -> None:
        i = self._idx()
        if i >= len(self.versions) - 1:
            raise ApiError(409, "Nothing to redo.", "nothing_to_redo")
        self.cur = self.versions[i + 1]["n"]
        self.save_meta()

    # ---- persistence
    def save_meta(self) -> None:
        meta = {k: getattr(self, k) for k in self.FIELDS}
        tmp = self.dir / "meta.json.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)   # may hold passwords for Save
        with os.fdopen(fd, "w") as f:
            json.dump(meta, f)
        os.replace(tmp, self.dir / "meta.json")

    def to_json(self) -> dict:
        info = self.info()
        try:
            size = self.current_file.stat().st_size
        except OSError:
            size = 0
        i = self._idx()
        return {
            "id": self.id,
            "name": self.name,
            "path": self.path,
            "version": self.cur,
            "saved_version": self.saved,
            "dirty": self.path is None or self.cur != self.saved,
            "can_undo": i > 0,
            "can_redo": i < len(self.versions) - 1,
            "page_count": info["page_count"],
            "pages": info["pages"],
            "file_url": f"/api/docs/{self.id}/file?v={self.cur}",
            "current_file": os.fspath(self.current_file),
            "size_bytes": size,
            "encrypted": bool(self.encrypted),
            "security": {"on_save": bool(self.security)},
            "metadata": info["metadata"],
            "has_signatures": info["has_signatures"],
            "has_forms": info["has_forms"],
            "outline": info["outline"],
            "last_op": self.entry.get("op"),
        }


class Workspace:
    def __init__(self, settings: Settings, jobs: Jobs, reader: Reader):
        self.settings = settings
        self.jobs = jobs
        self.reader = reader
        self.lock = threading.RLock()
        self.open_lock = threading.Lock()
        self.docs: dict[str, Doc] = {}
        for d in (settings.data_dir, settings.work_dir, settings.incoming_dir, settings.cache_dir):
            d.mkdir(parents=True, exist_ok=True)
        os.chmod(settings.work_dir, 0o700)
        for f in settings.incoming_dir.glob("*"):
            f.unlink(missing_ok=True)
        self._load()

    def _load(self) -> None:
        """Bring back documents that were open when the server stopped."""
        found = []
        for mf in self.settings.work_dir.glob("*/meta.json"):
            try:
                meta = json.loads(mf.read_text())
                doc = Doc(self, meta)
                if not doc.current_file.is_file():
                    raise FileNotFoundError(doc.current_file)
                for p in doc.dir.glob("*.part*"):
                    p.unlink(missing_ok=True)
                found.append(doc)
            except Exception as e:  # noqa: BLE001
                log.warning("Skipping working folder %s: %s", mf.parent, e)
        for doc in sorted(found, key=lambda d: d.opened_at or 0):
            self.docs[doc.id] = doc

    # ---- lookup
    def get(self, doc_id: str) -> Doc:
        doc = self.docs.get(doc_id)
        if doc is None:
            raise ApiError(404, "That document isn't open.", "not_found")
        return doc

    def list(self) -> list[dict]:
        return [d.to_json() for d in list(self.docs.values())]

    def _by_path(self, path: str) -> Doc | None:
        key = same_file_key(path)
        for d in self.docs.values():
            if d.path and same_file_key(d.path) == key:
                return d
        return None

    # ---- creating documents
    def _new_dir(self) -> tuple[str, Path]:
        while True:
            did = secrets.token_hex(5)       # lower-case: folder names on case-insensitive disks
            ddir = self.settings.work_dir / did
            if not ddir.exists():
                ddir.mkdir(mode=0o700)
                (ddir / "thumbs").mkdir()
                return did, ddir

    def _register(self, did: str, name: str, path: str | None, info: dict, op: str | None,
                  encrypted: bool = False, security: dict | None = None, original: int | None = 1,
                  disk: dict | None = None) -> Doc:
        meta = {"id": did, "name": name, "path": path, "versions": [{"n": 1, "op": op, "security": security}],
                "cur": 1, "next_n": 2, "saved": 1 if path else None, "original": original,
                "encrypted": encrypted, "orig_file": "orig.pdf" if encrypted else None,
                "inherited": security, "opened_at": time.time(), "disk": disk}
        doc = Doc(self, meta)
        doc.info_cache[1] = info
        doc.save_meta()
        with self.lock:
            self.docs[did] = doc
        return doc

    def _prepare(self, src: Path, name: str, path: str | None, password: str | None) -> Doc:
        did, ddir = self._new_dir()
        try:
            res = self.jobs.run(convert.prepare_open, os.fspath(src), os.fspath(ddir), password, name)
        except BaseException:
            shutil.rmtree(ddir, ignore_errors=True)
            raise
        return self._register(did, name, path, res["info"], None, res["encrypted"], res["security"],
                              disk=res["disk"] if path else None)

    def open_path(self, path: str, password: str | None) -> Doc:
        if not isinstance(path, str) or not path:
            raise ApiError(400, "Missing path.")
        p = Path(path).expanduser()
        if not p.is_absolute():
            raise ApiError(400, f"Path must be absolute: {path}")
        if not p.is_file():
            raise ApiError(400, f"File not found: {p}", "not_found")
        p = p.resolve()
        with self.open_lock:
            existing = self._by_path(os.fspath(p))
            if existing:
                return existing
            doc = self._prepare(p, p.name, os.fspath(p), password)
        self.add_recent(os.fspath(p))
        return doc

    def open_upload(self, tmp: Path, name: str, password: str | None) -> Doc:
        return self._prepare(tmp, name, None, password)

    def create(self, name: str, fn, *args, op: str | None = None) -> Doc:
        """A new unsaved document produced by job `fn(..., dst)`; dst is passed last."""
        did, ddir = self._new_dir()
        try:
            res = self.jobs.run(fn, *args, os.fspath(ddir / "v0001.pdf"))
        except BaseException:
            shutil.rmtree(ddir, ignore_errors=True)
            raise
        return self._register(did, name, None, res["info"], op, original=None)

    # ---- changing documents
    def run_op(self, doc_id: str, op: str, args: dict) -> dict:
        doc = self.get(doc_id)
        if not isinstance(op, str) or (op not in ops.OPS and op not in MAIN_OPS):
            raise ApiError(400, f"Unknown op “{op}”.", "unknown_op")
        if not isinstance(args, dict):
            raise ApiError(400, "“args” must be an object.")
        with doc.lock:
            if op in MAIN_OPS:
                return self._security_op(doc, op, args)
            tmp = doc.dir / f"op-{secrets.token_hex(4)}.part.pdf"
            ctx = {"name": doc.name, "cache_dir": os.fspath(self.settings.cache_dir)}
            try:
                out = self.jobs.run(ops.run_op, os.fspath(doc.current_file), os.fspath(tmp), op, args, ctx)
                doc.add_version(tmp, out["desc"], out["info"])
            finally:
                tmp.unlink(missing_ok=True)
            return {"doc": doc.to_json(), "result": out["result"]}

    def _security_op(self, doc: Doc, op: str, args: dict) -> dict:
        tmp = doc.dir / f"op-{secrets.token_hex(4)}.part.pdf"
        if op == "set_security":
            user = args.get("user_password") or ""
            owner = args.get("owner_password") or ""
            if not isinstance(user, str) or not isinstance(owner, str):
                raise ApiError(400, "Passwords must be text.")
            raw_allow = args.get("allow") or {}
            if not isinstance(raw_allow, dict):
                raise ApiError(400, "“allow” must be an object.")
            allow = {k: bool(raw_allow.get(k, True)) for k in ("print", "copy", "modify", "annotate", "forms")}
            if not user and not owner and all(allow.values()):
                raise ApiError(400, "Set a password or restrict at least one permission.")
            sec = {"user_password": user, "owner_password": owner or secrets.token_urlsafe(24),
                   "allow": allow, "inherited": False}
            desc = "Password protection set (applied on save)" if user else "Permissions set (applied on save)"
            result = {"on_save": True}
        else:
            sec = None
            desc = "Security removed"
            result = {"on_save": False}
        fast_copy(doc.current_file, tmp)
        doc.add_version(tmp, desc, doc.info(), security=sec)
        return {"doc": doc.to_json(), "result": result}

    def commit(self, doc_id: str, tmp: Path) -> Doc:
        doc = self.get(doc_id)
        with doc.lock:
            try:
                info = self.jobs.run(convert.info_of, os.fspath(tmp))
            except ApiError as e:
                raise ApiError(400, f"The viewer sent an unreadable PDF: {e.detail}", "bad_commit") from None
            doc.add_version(tmp, "Updated annotations and form fields", info)
        return doc

    def undo(self, doc_id: str) -> Doc:
        doc = self.get(doc_id)
        with doc.lock:
            doc.undo()
        return doc

    def redo(self, doc_id: str) -> Doc:
        doc = self.get(doc_id)
        with doc.lock:
            doc.redo()
        return doc

    def save(self, doc_id: str, path: str | None, overwrite: bool = False) -> Doc:
        doc = self.get(doc_id)
        with doc.lock:
            if path is None:
                if not doc.path:
                    raise ApiError(409, "Choose where to save this document.", "needs_path")
                dest = Path(doc.path)
            else:
                if not isinstance(path, str) or not path.strip():
                    raise ApiError(400, "Missing path.")
                dest = Path(path).expanduser()
                if not dest.is_absolute():
                    raise ApiError(400, f"Path must be absolute: {path}")
                if dest.suffix.lower() != ".pdf":
                    raise ApiError(400, "The file name must end in .pdf.")
                if not dest.parent.is_dir():
                    raise ApiError(400, f"Folder not found: {dest.parent}", "not_found")
                if dest.is_dir():
                    raise ApiError(400, f"That's a folder: {dest}")
                other = self._by_path(os.fspath(dest))
                if other and other is not doc:
                    raise ApiError(409, f"“{dest.name}” is open in another tab.", "path_in_use")
            ours = doc.path and same_file_key(doc.path) == same_file_key(os.fspath(dest))
            check = (lambda: self._check_disk(doc, dest)) if ours and not overwrite else None
            doc.disk = self._write(doc, dest, check)
            doc.path = os.fspath(dest.resolve())
            doc.name = dest.name
            doc.saved = doc.cur
            doc.save_meta()
        self.add_recent(doc.path)
        return doc

    def _check_disk(self, doc: Doc, dest: Path) -> None:
        """Refuse to replace a file that isn't the one opened or last saved here."""
        try:
            now = disk_id(dest)
        except FileNotFoundError:
            return
        was = doc.disk
        if was is None and doc.saved == doc.original:      # metadata from before `disk`: never saved with changes
            was = disk_id(doc.original_file)
        if was is None:
            raise ApiError(409, f"“{dest.name}” was last saved by an older version of PDF Editor, so it may have "
                                "changed since.", "changed_on_disk")
        if (now["size"], now["sha256"]) != (was["size"], was["sha256"]):
            raise ApiError(409, f"Another app changed “{dest.name}” after it was opened or last saved here.",
                           "changed_on_disk")

    def _write(self, doc: Doc, dest: Path, check=None) -> dict:
        """Atomic: a temp file beside dest, then rename over it. Returns the new file's disk_id."""
        sec = doc.security
        tmp = temp_beside(dest)
        try:
            unchanged = doc.original is not None and doc.cur == doc.original and sec == doc.inherited
            if unchanged:
                fast_copy(doc.original_file, tmp)         # exactly the bytes that were opened
            elif sec:
                self.jobs.run(convert.save_rewrite, os.fspath(doc.current_file), os.fspath(tmp), sec,
                              os.fspath(doc.original_file))
            elif doc.info()["has_signatures"]:
                fast_copy(doc.current_file, tmp)          # keep incremental updates (signatures)
            else:
                self.jobs.run(convert.save_rewrite, os.fspath(doc.current_file), os.fspath(tmp), None)
            if os.name != "nt":                         # keep the file's permissions (POSIX)
                try:
                    mode = dest.stat().st_mode & 0o777
                except FileNotFoundError:
                    mode = 0o644
                os.chmod(tmp, mode)
            disk = disk_id(tmp)
            replace_into(tmp, dest, check)
            return disk
        except BaseException:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def close(self, doc_id: str) -> None:
        doc = self.get(doc_id)
        with doc.lock:
            with self.lock:
                self.docs.pop(doc_id, None)
            self.reader.forget(os.fspath(doc.dir) + os.sep)
            shutil.rmtree(doc.dir, ignore_errors=True)

    # ---- recent files
    def recent(self) -> list[dict]:
        try:
            items = json.loads(self.settings.recent_file.read_text())
        except (OSError, ValueError):
            items = []
        return [i for i in items if isinstance(i, dict) and os.path.isfile(i.get("path", ""))][:MAX_RECENT]

    def add_recent(self, path: str) -> None:
        with self.lock:
            items = [i for i in self.recent() if i.get("path") != path]
            items.insert(0, {"path": path, "name": os.path.basename(path), "opened_at": time.time()})
            tmp = self.settings.recent_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(items[:MAX_RECENT]))
            os.replace(tmp, self.settings.recent_file)


__all__ = ["Workspace", "Reader", "Doc", "plural"]
