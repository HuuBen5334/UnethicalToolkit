"""Turn files into text passages (chunks) with their location (page)."""
from __future__ import annotations

import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

SUPPORTED = {".pdf", ".md", ".markdown", ".txt", ".text", ".docx", ".rst", ".org"}
SKIP_DIRS = {"node_modules", ".git", "__pycache__", ".venv", "venv", ".Trash",
             "$RECYCLE.BIN", "System Volume Information", "AppData"}
MAX_FILE_MB = 100
CHUNK_CHARS = 1200
OVERLAP_CHARS = 200


@dataclass
class Chunk:
    page: int | None  # 1-based PDF page, None for other files
    text: str


def _skip_dir(name: str) -> bool:
    return name.startswith(".") or name in SKIP_DIRS


def _skip_file(name: str) -> bool:
    return name.startswith((".", "~$")) or Path(name).suffix.lower() not in SUPPORTED


def looks_at(root: Path, path: Path) -> bool:
    """Whether find_files(root) would consider this path."""
    if root not in path.parents:
        return False
    *dirs, name = path.relative_to(root).parts
    return not _skip_file(name) and not any(map(_skip_dir, dirs))


def find_files(root: Path, onerror: Callable[[OSError], None] | None = None) -> list[Path]:
    """The supported files inside. onerror gets each folder or file that couldn't be read."""
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, onerror=onerror):
        dirnames[:] = [d for d in dirnames if not _skip_dir(d)]
        for name in filenames:
            p = Path(dirpath) / name
            if not _skip_file(name) and not p.is_symlink():
                try:
                    if p.stat().st_size <= MAX_FILE_MB * 1024 * 1024:
                        out.append(p)
                except OSError as e:
                    if onerror:
                        onerror(e)
    return sorted(out)


def _pages(path: Path) -> list[tuple[int | None, str]]:
    ext = path.suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        return [(i + 1, page.extract_text() or "") for i, page in enumerate(reader.pages)]
    if ext == ".docx":
        import docx

        d = docx.Document(str(path))
        parts = [p.text for p in d.paragraphs]
        for table in d.tables:
            for row in table.rows:
                parts.append(" | ".join(c.text for c in row.cells))
        return [(None, "\n".join(parts))]
    return [(None, path.read_text(encoding="utf-8", errors="replace"))]


def _clean(text: str) -> str:
    text = text.replace("\x00", "")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _split(text: str) -> list[str]:
    """Split on paragraph/sentence boundaries into ~CHUNK_CHARS pieces with overlap."""
    if len(text) <= CHUNK_CHARS:
        return [text] if text else []
    pieces = re.split(r"(?<=\n\n)|(?<=[.!?])\s+", text)
    chunks: list[str] = []
    cur = ""
    for piece in pieces:
        if not piece:
            continue
        while len(piece) > CHUNK_CHARS:  # very long run without breaks
            head, piece = piece[:CHUNK_CHARS], piece[CHUNK_CHARS:]
            if cur:
                chunks.append(cur)
                cur = ""
            chunks.append(head)
        if len(cur) + len(piece) + 1 > CHUNK_CHARS and cur:
            chunks.append(cur)
            cur = cur[-OVERLAP_CHARS:].lstrip()
        cur = f"{cur} {piece}".strip() if cur else piece
    if cur:
        chunks.append(cur)
    return chunks


def extract_chunks(path: Path) -> list[Chunk]:
    out: list[Chunk] = []
    for page, raw in _pages(path):
        for piece in _split(_clean(raw)):
            if len(piece) >= 20:
                out.append(Chunk(page, piece))
    return out
