"""Search index: SQLite (text + keyword search) and embeddings in memory.

Sources are folders (every supported file inside, recursively) and single
files. Search is hybrid: meaning-based (embeddings) + exact words (SQLite
FTS5), merged with reciprocal rank fusion, so both "what does the lease say
about pets?" and "invoice 4471" find the right passage.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np

from . import ollama
from .extract import SUPPORTED, extract_chunks, find_files

EMBED_BATCH = 32


def folder_bounds(folder: str, sep: str = os.sep) -> tuple[str, str]:
    """[lo, hi) string range covering every path inside `folder`. Paths are stored
    with the native separator ('/' on macOS, '\\' on Windows); the character after
    the separator sorts right past every path that starts with folder + sep."""
    lo = folder.rstrip(sep) + sep
    return lo, lo[:-1] + chr(ord(sep) + 1)


class Index:
    def __init__(self, db_path: Path):
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path, check_same_thread=False)
        self._db.execute("pragma journal_mode=wal")
        self._lock = threading.RLock()        # guards the DB and the matrix
        self._file_lock = threading.Lock()    # one file indexed at a time
        self._db.executescript(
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
        self._migrate()
        self.progress: dict = {"state": "idle"}
        self._ids = np.zeros(0, dtype=np.int64)
        self._paths = np.zeros(0, dtype=object)
        self._matrix = np.zeros((0, 0), dtype=np.float32)
        self._load_matrix()

    # ---- sources --------------------------------------------------------
    def _migrate(self) -> None:
        """Older versions stored a single 'folder'."""
        row = self._db.execute("select value from settings where key='folder'").fetchone()
        if row:
            self._save_sources([{"path": row[0], "kind": "folder"}])
            self._db.execute("delete from settings where key='folder'")
            self._db.commit()

    @property
    def sources(self) -> list[dict]:
        row = self._db.execute("select value from settings where key='sources'").fetchone()
        return json.loads(row[0]) if row else []

    def _save_sources(self, sources: list[dict]) -> None:
        self._db.execute(
            "insert into settings values ('sources', ?) "
            "on conflict(key) do update set value=excluded.value",
            (json.dumps(sources),),
        )
        self._db.commit()

    def add_source(self, path: str, kind: str) -> None:
        with self._lock:
            sources = self.sources
            if not any(s["path"] == path for s in sources):
                sources.append({"path": path, "kind": kind})
                self._save_sources(sources)

    def remove_source(self, path: str) -> dict | None:
        with self._lock:
            sources = self.sources
            gone = next((s for s in sources if s["path"] == path), None)
            if gone:
                self._save_sources([s for s in sources if s["path"] != path])
            return gone

    def _wanted_files(self) -> dict[str, os.stat_result]:
        out: dict[str, os.stat_result] = {}
        for s in self.sources:
            p = Path(s["path"])
            try:
                if s["kind"] == "folder" and p.is_dir():
                    for f in find_files(p):
                        out[str(f)] = f.stat()
                elif s["kind"] == "file" and p.is_file() and p.suffix.lower() in SUPPORTED:
                    out[str(p)] = p.stat()
            except OSError:
                pass
        return out

    def prune(self) -> None:
        """Drop indexed files that no source covers any more (fast, no re-reading)."""
        wanted = set(self._wanted_files())
        with self._lock:
            for (p,) in self._db.execute("select path from files").fetchall():
                if p not in wanted:
                    self._remove(p)
            self._db.commit()
            self._load_matrix()

    def sources_summary(self) -> list[dict]:
        out = []
        for s in self.sources:
            if s["kind"] == "folder":
                lo, hi = folder_bounds(s["path"])
                n = self._db.execute(
                    "select count(*) from files where error is null and path >= ? and path < ?",
                    (lo, hi),
                ).fetchone()[0]
                out.append({**s, "name": Path(s["path"]).name, "files": n, "error": None})
            else:
                info = self.file_info(s["path"])
                out.append({**s, "name": Path(s["path"]).name,
                            "files": 1 if info and not info["error"] else 0,
                            "error": info["error"] if info else None})
        return out

    # ---- status ---------------------------------------------------------
    def stats(self) -> dict:
        files, chunks = self._db.execute(
            "select count(*), coalesce(sum(n_chunks),0) from files where error is null"
        ).fetchone()
        failed = [
            {"path": p, "error": e}
            for p, e in self._db.execute("select path, error from files where error is not null")
        ]
        return {"files": files, "chunks": chunks, "failed": failed}

    def file_info(self, path: str) -> dict | None:
        row = self._db.execute("select n_chunks, error from files where path=?", (path,)).fetchone()
        return {"path": path, "chunks": row[0], "error": row[1]} if row else None

    def has_file(self, path: str) -> bool:
        return self.file_info(path) is not None

    # ---- indexing -------------------------------------------------------
    def _load_matrix(self) -> None:
        rows = self._db.execute("select id, path, emb from chunks order by id").fetchall()
        if not rows:
            self._ids = np.zeros(0, dtype=np.int64)
            self._paths = np.zeros(0, dtype=object)
            self._matrix = np.zeros((0, 0), dtype=np.float32)
            return
        self._ids = np.array([r[0] for r in rows], dtype=np.int64)
        self._paths = np.array([r[1] for r in rows], dtype=object)
        self._matrix = np.vstack([np.frombuffer(r[2], dtype=np.float32) for r in rows])

    def _remove(self, path: str) -> None:
        ids = [r[0] for r in self._db.execute("select id from chunks where path=?", (path,))]
        self._db.executemany("delete from chunks_fts where rowid=?", [(i,) for i in ids])
        self._db.execute("delete from chunks where path=?", (path,))
        self._db.execute("delete from files where path=?", (path,))

    def index_file(self, path: str, reload: bool = True) -> dict:
        """(Re)index one file if it changed. Returns its file_info."""
        with self._file_lock:
            st = Path(path).stat()
            row = self._db.execute("select mtime, size from files where path=?", (path,)).fetchone()
            if row != (st.st_mtime, st.st_size):
                try:
                    chunks = extract_chunks(Path(path))
                    embs: list[list[float]] = []
                    for i in range(0, len(chunks), EMBED_BATCH):
                        embs += ollama.embed([c.text for c in chunks[i : i + EMBED_BATCH]], "document")
                    error = None if chunks else "No readable text (scanned PDF or empty file?)"
                except Exception as e:  # one bad file shouldn't stop the rest
                    chunks, embs, error = [], [], f"{type(e).__name__}: {e}"[:300]
                with self._lock:
                    self._remove(path)
                    for c, e in zip(chunks, embs):
                        v = np.asarray(e, dtype=np.float32)
                        v /= np.linalg.norm(v) or 1.0
                        cur = self._db.execute(
                            "insert into chunks(path, page, text, emb) values (?,?,?,?)",
                            (path, c.page, c.text, v.tobytes()),
                        )
                        self._db.execute(
                            "insert into chunks_fts(rowid, text) values (?,?)", (cur.lastrowid, c.text)
                        )
                    self._db.execute(
                        "insert into files values (?,?,?,?,?)",
                        (path, st.st_mtime, st.st_size, len(chunks), error),
                    )
                    self._db.commit()
                    if reload:
                        self._load_matrix()
        return self.file_info(path)

    def sync(self) -> None:
        """Bring the index up to date with all sources (only changed files are redone)."""
        self.progress = {"state": "scanning", "done": 0, "total": 0}
        try:
            wanted = self._wanted_files()
            known = {p: (m, s) for p, m, s in self._db.execute("select path, mtime, size from files")}
            with self._lock:
                for p in set(known) - set(wanted):
                    self._remove(p)
                self._db.commit()
                self._load_matrix()
            todo = [p for p, st in wanted.items() if known.get(p) != (st.st_mtime, st.st_size)]
            self.progress = {"state": "indexing", "done": 0, "total": len(todo), "current": None}
            for n, p in enumerate(todo):
                self.progress.update(done=n, current=Path(p).name)
                try:
                    self.index_file(p, reload=False)
                except OSError:
                    pass  # vanished meanwhile
            with self._lock:
                self._load_matrix()
            self.progress = {"state": "idle", "finished_at": time.time(), "indexed": len(todo)}
        except Exception as e:
            self.progress = {"state": "error", "error": str(e)}

    def sync_in_background(self) -> bool:
        if self.progress.get("state") in ("scanning", "indexing"):
            return False
        threading.Thread(target=self.sync, daemon=True).start()
        return True

    # ---- search ---------------------------------------------------------
    def _rows(self, ids: list[int]) -> list[dict]:
        out = []
        for cid in ids:
            row = self._db.execute("select path, page, text from chunks where id=?", (cid,)).fetchone()
            if row:
                out.append({"path": row[0], "page": row[1], "text": row[2]})
        return out

    def full_text(self, paths: list[str], max_chars: int) -> list[dict] | None:
        """Whole files, in order, if they fit in max_chars; otherwise None."""
        marks = ",".join("?" * len(paths))
        total = self._db.execute(
            f"select coalesce(sum(length(text)),0) from chunks where path in ({marks})", paths
        ).fetchone()[0]
        if not total or total > max_chars:
            return None
        ids = [r[0] for r in self._db.execute(
            f"select id from chunks where path in ({marks}) order by path, id", paths)]
        return self._rows(ids)

    def search(self, query: str, k: int = 6, paths: list[str] | None = None) -> list[dict]:
        with self._lock:
            ids, cpaths, matrix = self._ids, self._paths, self._matrix
        if paths is not None:
            keep = np.isin(cpaths, paths)
            ids, matrix = ids[keep], matrix[keep]
        if len(ids) == 0:
            return []
        ranks: dict[int, float] = {}

        q = np.asarray(ollama.embed([query], "query")[0], dtype=np.float32)
        q /= np.linalg.norm(q) or 1.0
        sims = matrix @ q
        for rank, i in enumerate(np.argsort(-sims)[:30]):
            ranks[int(ids[i])] = ranks.get(int(ids[i]), 0) + 1 / (60 + rank)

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
            for rank, (rid,) in enumerate(self._db.execute(sql, args).fetchall()):
                ranks[rid] = ranks.get(rid, 0) + 1 / (60 + rank)

        return self._rows(sorted(ranks, key=ranks.get, reverse=True)[:k])
