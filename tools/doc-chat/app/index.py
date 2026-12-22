"""Search index: SQLite (text + keyword search) and embeddings in memory.

Sources are folders (every supported file inside, recursively) and single
files. Search is hybrid: meaning-based (embeddings) + exact words (SQLite
FTS5), merged with reciprocal rank fusion, so both "what does the lease say
about pets?" and "invoice 4471" find the right passage.
"""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import stat
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from . import ollama, sysutil
from .extract import SUPPORTED, extract_chunks, find_files, looks_at

log = logging.getLogger("doc-chat")

EMBED_BATCH = 32
AI_UNAVAILABLE = "The local AI wasn't available, so this file isn't searchable yet. It will be retried."
SYNC_STOPPED = "The local AI wasn't available. The remaining files will be retried."


def folder_bounds(folder: str, sep: str = os.sep) -> tuple[str, str]:
    """[lo, hi) string range covering every path inside `folder`. Paths are stored
    with the native separator ('/' on macOS, '\\' on Windows); the character after
    the separator sorts right past every path that starts with folder + sep."""
    lo = folder.rstrip(sep) + sep
    return lo, lo[:-1] + chr(ord(sep) + 1)


def covered(sources: list[dict], path: str) -> bool:
    return any(looks_at(Path(s["path"]), Path(path)) if s["kind"] == "folder" else s["path"] == path
               for s in sources)


def volume(path: str) -> Path:
    """The drive, network share or (macOS) mounted volume that a path is on."""
    p = Path(path)
    if sysutil.IS_MAC and p.parts[1:2] == ("Volumes",):
        return Path(*p.parts[:3])
    return Path(p.anchor)


def deleted(path: str) -> bool:
    """Really gone, not just out of reach: the path isn't there, but its volume is."""
    try:
        os.lstat(path)
    except FileNotFoundError:
        return os.path.isdir(volume(path))
    except OSError:
        pass
    return False


class Database:
    """The only way to the SQLite file: read() sees one committed state, write() is
    one transaction at a time."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._path = path
        self._lock = threading.Lock()
        self._writer = sqlite3.connect(path, check_same_thread=False)
        self._writer.execute("pragma journal_mode=wal")

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        con = sqlite3.connect(self._path)
        try:
            con.execute("pragma query_only=on")
            con.execute("begin")
            yield con
        finally:
            con.close()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        with self._lock, self._writer:      # commits, or rolls back on an error
            yield self._writer

    def close(self) -> None:
        with self._lock:
            self._writer.close()


class Index:
    def __init__(self, db_path: Path):
        self._db = Database(db_path)
        self._file_lock = threading.Lock()    # one file indexed at a time
        self._load_lock = threading.Lock()    # the newest vectors are stored last
        self._sync_lock = threading.Lock()    # guards the two flags below
        self._syncing = self._sync_again = False
        with self._db.write() as db:
            db.executescript(
                """
                create table if not exists settings (key text primary key, value text);
                create table if not exists files (
                    path text primary key, mtime real, size integer, n_chunks integer, error text);
                create table if not exists chunks (
                    id integer primary key, path text not null, page integer,
                    text text not null, emb blob not null);
                create index if not exists chunks_path on chunks(path);
                create virtual table if not exists chunks_fts
                    using fts5(text, tokenize='porter unicode61');
                """
            )
            self._migrate(db)
        self.progress: dict = {"state": "idle"}
        self._load_matrix()

    def close(self) -> None:
        self._db.close()

    # ---- sources --------------------------------------------------------
    def _migrate(self, db: sqlite3.Connection) -> None:
        """Older versions stored a single 'folder', and embedding failures as final."""
        row = db.execute("select value from settings where key='folder'").fetchone()
        if row:
            self._save_sources(db, [{"path": row[0], "kind": "folder"}])
            db.execute("delete from settings where key='folder'")
        if db.execute("pragma user_version").fetchone()[0] < 1:
            db.execute("update files set mtime=null, size=null where error is not null")
            db.execute("pragma user_version=1")

    @property
    def sources(self) -> list[dict]:
        with self._db.read() as db:
            return self._sources(db)

    @staticmethod
    def _sources(db: sqlite3.Connection) -> list[dict]:
        row = db.execute("select value from settings where key='sources'").fetchone()
        return json.loads(row[0]) if row else []

    @staticmethod
    def _save_sources(db: sqlite3.Connection, sources: list[dict]) -> None:
        db.execute(
            "insert into settings values ('sources', ?) "
            "on conflict(key) do update set value=excluded.value",
            (json.dumps(sources),),
        )

    def add_source(self, path: str, kind: str) -> None:
        with self._db.write() as db:
            sources = self._sources(db)
            if not any(s["path"] == path for s in sources):
                self._save_sources(db, [*sources, {"path": path, "kind": kind}])

    def remove_source(self, path: str) -> dict | None:
        with self._db.write() as db:
            sources = self._sources(db)
            gone = next((s for s in sources if s["path"] == path), None)
            if gone:
                self._save_sources(db, [s for s in sources if s["path"] != path])
            return gone

    @staticmethod
    def _scan(sources: list[dict]) -> tuple[dict[str, os.stat_result], set[str]]:
        """The files in these sources, and the folders and files that are out of reach."""
        found: dict[str, os.stat_result] = {}
        unreachable: set[str] = set()

        def failed(e: OSError) -> None:
            if not deleted(str(e.filename)):
                unreachable.add(str(e.filename))
        for s in sources:
            p = Path(s["path"])
            for f in find_files(p, failed) if s["kind"] == "folder" else [p]:
                try:
                    st = f.stat()
                except OSError as e:
                    failed(e)
                    continue
                if stat.S_ISREG(st.st_mode) and f.suffix.lower() in SUPPORTED:
                    found[str(f)] = st
        return found, unreachable

    def prune(self) -> None:
        """Drop indexed files that no source covers any more (fast, doesn't look at the disk)."""
        with self._db.write() as db:
            sources = self._sources(db)
            for (p,) in db.execute("select path from files").fetchall():
                if not covered(sources, p):
                    self._remove(db, p)
        self._load_matrix()

    def sources_summary(self) -> list[dict]:
        out = []
        with self._db.read() as db:
            for s in self._sources(db):
                if s["kind"] == "folder":
                    n = db.execute(
                        "select count(*) from files where error is null and path >= ? and path < ?",
                        folder_bounds(s["path"]),
                    ).fetchone()[0]
                    out.append({**s, "name": Path(s["path"]).name, "files": n, "error": None})
                else:
                    info = self._info(db, s["path"])
                    out.append({**s, "name": Path(s["path"]).name,
                                "files": 1 if info and not info["error"] else 0,
                                "error": info["error"] if info else None})
        return out

    # ---- status ---------------------------------------------------------
    def stats(self) -> dict:
        with self._db.read() as db:
            files, chunks = db.execute(
                "select count(*), coalesce(sum(n_chunks),0) from files where error is null"
            ).fetchone()
            failed = [
                {"path": p, "error": e, "ai_unavailable": e == AI_UNAVAILABLE}
                for p, e in db.execute("select path, error from files where error is not null")
            ]
        return {"files": files, "chunks": chunks, "failed": failed}

    def file_info(self, path: str) -> dict | None:
        with self._db.read() as db:
            return self._info(db, path)

    @staticmethod
    def _info(db: sqlite3.Connection, path: str) -> dict | None:
        row = db.execute("select n_chunks, error from files where path=?", (path,)).fetchone()
        return {"path": path, "chunks": row[0], "error": row[1]} if row else None

    def has_file(self, path: str) -> bool:
        return self.file_info(path) is not None

    # ---- indexing -------------------------------------------------------
    def _load_matrix(self) -> None:
        with self._load_lock:
            with self._db.read() as db:
                rows = db.execute("select id, path, emb from chunks order by id").fetchall()
            self._vectors = (           # replaced as a whole, never changed in place
                np.array([r[0] for r in rows], dtype=np.int64),
                np.array([r[1] for r in rows], dtype=object),
                np.vstack([np.frombuffer(r[2], dtype=np.float32) for r in rows])
                if rows else np.zeros((0, 0), dtype=np.float32),
            )

    @staticmethod
    def _remove(db: sqlite3.Connection, path: str) -> None:
        ids = db.execute("select id from chunks where path=?", (path,)).fetchall()
        db.executemany("delete from chunks_fts where rowid=?", ids)
        db.execute("delete from chunks where path=?", (path,))
        db.execute("delete from files where path=?", (path,))

    def index_file(self, path: str) -> dict | None:
        """(Re)index one file if it changed and a source covers it. Returns its file_info."""
        if self._index_file(path) != "unchanged":
            self._load_matrix()
        return self.file_info(path)

    def _index_file(self, path: str) -> str:
        """Returns "unchanged", "done" or "unavailable" (no point in trying other files now)."""
        with self._file_lock:
            st = Path(path).stat()
            stamp = (st.st_mtime, st.st_size)
            with self._db.read() as db:
                row = db.execute("select mtime, size from files where path=?", (path,)).fetchone()
                wanted = covered(self._sources(db), path)
            if row == stamp or not wanted:
                return "unchanged"
            result, embs = "done", []
            try:
                chunks = extract_chunks(Path(path))
                error = None if chunks else "No readable text (scanned PDF or empty file?)"
            except Exception as e:  # one bad file shouldn't stop the rest
                chunks, error = [], f"{type(e).__name__}: {e}"[:300]
            try:
                for i in range(0, len(chunks), EMBED_BATCH):
                    embs += ollama.embed([c.text for c in chunks[i : i + EMBED_BATCH]], "document")
            except Exception as e:
                log.warning("Couldn't embed %s: %s: %s", path, type(e).__name__, e)
                chunks, embs, error = [], [], AI_UNAVAILABLE
                stamp = (None, None)    # never matches the file, so it's tried again
                if ollama.unavailable(e):
                    result = "unavailable"
            with self._db.write() as db:
                self._remove(db, path)
                if not covered(self._sources(db), path):    # removed meanwhile
                    return result
                for c, e in zip(chunks, embs):
                    v = np.asarray(e, dtype=np.float32)
                    v /= np.linalg.norm(v) or 1.0
                    cur = db.execute(
                        "insert into chunks(path, page, text, emb) values (?,?,?,?)",
                        (path, c.page, c.text, v.tobytes()),
                    )
                    db.execute("insert into chunks_fts(rowid, text) values (?,?)", (cur.lastrowid, c.text))
                db.execute("insert into files values (?,?,?,?,?)", (path, *stamp, len(chunks), error))
            return result

    def sync(self) -> None:
        """Bring the index up to date with all sources (only changed files are redone)."""
        self.progress = {"state": "scanning", "done": 0, "total": 0}
        try:
            with self._db.read() as db:
                sources = self._sources(db)
                known = {p: (m, s) for p, m, s in db.execute("select path, mtime, size from files")}
            wanted, unreachable = self._scan(sources)

            def missing(p: str, stamp: tuple) -> bool:
                """The scan would have found it: indexed before, in reach, not from a newer source."""
                return (p not in wanted and known.get(p) == stamp and not covered(added, p)
                        and unreachable.isdisjoint({p, *map(str, Path(p).parents)}))
            with self._db.write() as db:
                current = self._sources(db)
                added = [s for s in current if s not in sources]
                for p, m, s in db.execute("select path, mtime, size from files").fetchall():
                    if not covered(current, p) or missing(p, (m, s)):
                        self._remove(db, p)
            self._load_matrix()
            todo = [p for p, st in wanted.items() if known.get(p) != (st.st_mtime, st.st_size)]
            todo.sort(key=lambda p: known.get(p) == (None, None))   # earlier failures last
            self.progress = {"state": "indexing", "done": 0, "total": len(todo), "current": None}
            result = None
            for n, p in enumerate(todo):
                self.progress.update(done=n, current=Path(p).name)
                try:
                    result = self._index_file(p)
                except OSError:
                    continue  # vanished meanwhile
                if result == "unavailable":
                    break
            self._load_matrix()
            if result == "unavailable":
                self.progress = {"state": "error", "error": SYNC_STOPPED}
            else:
                with self._sync_lock:   # not done while another sync is waiting
                    self.progress = ({"state": "scanning", "done": 0, "total": 0} if self._sync_again else
                                     {"state": "idle", "finished_at": time.time(), "indexed": len(todo)})
        except Exception as e:
            self.progress = {"state": "error", "error": str(e)}

    def sync_in_background(self) -> bool:
        """Start a sync, or have the running one followed by one more. Returns whether it started."""
        with self._sync_lock:
            if self._syncing:
                self._sync_again = True
                return False
            threading.Thread(target=self._sync_until_done, daemon=True).start()
            self._syncing = True
            return True

    def _sync_until_done(self) -> None:
        while True:
            self.sync()
            with self._sync_lock:
                self._syncing, self._sync_again = self._sync_again, False
                if not self._syncing:
                    return

    # ---- search ---------------------------------------------------------
    @staticmethod
    def _rows(db: sqlite3.Connection, ids: list[int]) -> list[dict]:
        out = []
        for cid in ids:
            row = db.execute("select path, page, text from chunks where id=?", (cid,)).fetchone()
            if row:
                out.append({"path": row[0], "page": row[1], "text": row[2]})
        return out

    def full_text(self, paths: list[str], max_chars: int) -> list[dict] | None:
        """Whole files, in order, if they fit in max_chars; otherwise None."""
        marks = ",".join("?" * len(paths))
        with self._db.read() as db:
            total = db.execute(
                f"select coalesce(sum(length(text)),0) from chunks where path in ({marks})", paths
            ).fetchone()[0]
            if not total or total > max_chars:
                return None
            ids = [r[0] for r in db.execute(
                f"select id from chunks where path in ({marks}) order by path, id", paths)]
            return self._rows(db, ids)

    def search(self, query: str, k: int = 6, paths: list[str] | None = None) -> list[dict]:
        ids, cpaths, matrix = self._vectors
        if paths is not None:
            keep = np.isin(cpaths, paths)
            ids, cpaths, matrix = ids[keep], cpaths[keep], matrix[keep]
        if len(ids) == 0:
            return []
        ranks: dict[int, float] = {}

        q = np.asarray(ollama.embed([query], "query")[0], dtype=np.float32)
        q /= np.linalg.norm(q) or 1.0
        sims = matrix @ q
        with self._db.read() as db:
            for rank, i in enumerate(np.argsort(-sims)[:30]):
                # The vectors can be older than the database, where ids get reused.
                cid = int(ids[i])
                if db.execute("select 1 from chunks where id=? and path=?", (cid, cpaths[i])).fetchone():
                    ranks[cid] = 1 / (60 + rank)

            words = re.findall(r"\w+", query.lower())
            if words:
                fts_q = " OR ".join(f'"{w}"' for w in words[:30])
                sql = ("select f.rowid from chunks_fts f join chunks c on c.id = f.rowid "
                       "where chunks_fts match ?")
                args: list = [fts_q]
                if paths is not None:
                    sql += f" and c.path in ({','.join('?' * len(paths))})"
                    args += paths
                sql += " order by bm25(chunks_fts) limit 30"
                for rank, (rid,) in enumerate(db.execute(sql, args).fetchall()):
                    ranks[rid] = ranks.get(rid, 0) + 1 / (60 + rank)

            return self._rows(db, sorted(ranks, key=ranks.get, reverse=True)[:k])
