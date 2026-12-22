"""Saved chats: one JSON file per chat in the data folder. Kept until the user deletes them."""
from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from collections.abc import Iterable
from pathlib import Path

log = logging.getLogger("doc-chat")

_ID = re.compile(r"[a-f0-9]{12}")
TITLE_CHARS = 60


class NoSuchChat(Exception):
    pass


class DamagedChat(OSError):
    def __str__(self) -> str:
        return "its file is damaged"


def new_chat(question: str) -> dict:
    now = time.time()
    return {"id": secrets.token_hex(6), "title": title_of(question), "created": now, "updated": now,
            "files": [], "messages": []}


def title_of(question: str) -> str:
    q = " ".join(question.split())
    return q if len(q) <= TITLE_CHARS else q[:TITLE_CHARS - 1].rstrip() + "…"


class ChatStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.Lock()       # readers too: Windows can't replace a file being read
        self._deleted: set[str] = set()     # an answer still being written must not bring its chat back

    def _file(self, cid: str) -> Path:
        if not _ID.fullmatch(cid):
            raise NoSuchChat(cid)
        return self.root / f"{cid}.json"

    def _read(self, cid: str) -> dict:
        try:
            chat = json.loads(self._file(cid).read_text("utf-8"))
        except FileNotFoundError:
            raise NoSuchChat(cid) from None
        except ValueError as e:
            raise DamagedChat from e
        if not isinstance(chat, dict) or not new_chat("").keys() <= chat.keys():
            raise DamagedChat
        return chat

    def _write(self, chat: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        f = self._file(chat["id"])
        tmp = f.with_suffix(".part")
        try:
            tmp.write_text(json.dumps(chat, ensure_ascii=False), "utf-8")
            tmp.replace(f)
        finally:
            tmp.unlink(missing_ok=True)

    def get(self, cid: str) -> dict:
        with self._lock:
            return self._read(cid)

    def list(self) -> list[dict]:
        """Every chat without its messages, newest first. `error`: why it can't be read, or None."""
        out = []
        with self._lock:
            for f in self.root.glob("*.json"):
                try:
                    c = self._read(f.stem)
                    out.append({k: c[k] for k in ("id", "title", "updated")}
                               | {"files": [x["name"] for x in c["files"]], "error": None})
                except NoSuchChat:
                    pass                    # not a chat's file, or deleted meanwhile
                except OSError as e:
                    log.warning("can't read chat %s: %s", f, e)
                    out.append({"id": f.stem, "title": "Unreadable chat", "updated": f.stat().st_mtime,
                                "files": [], "error": f"Can't be read: {e}."})
        return sorted(out, key=lambda c: c["updated"], reverse=True)

    def add(self, chat: dict, files: list[dict], messages: Iterable[dict]) -> None:
        """Add messages to the chat as it is now, which may be newer than `chat`."""
        with self._lock:
            if chat["id"] in self._deleted:
                return
            try:
                chat = self._read(chat["id"])
            except NoSuchChat:
                pass                        # its first messages
            self._write({**chat, "files": files, "updated": time.time(),
                         "messages": [*chat["messages"], *messages]})

    def finish(self, cid: str, mid: str, content: str, incomplete: str | None) -> None:
        """Store the final text of the answer with message id `mid`."""
        with self._lock:
            if cid in self._deleted:
                return
            chat = self._read(cid)
            for m in chat["messages"]:
                if m["id"] == mid:
                    m.update(content=content, incomplete=incomplete)
            self._write({**chat, "updated": time.time()})

    def delete(self, cid: str) -> None:
        with self._lock:
            self._file(cid).unlink(missing_ok=True)
            self._deleted.add(cid)
