"""Settings from the environment: PORT, WORKBENCH_DATA_DIR (or DATA_DIR), PDF_EDITOR_WORKERS."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from . import sysutil

APP_DIR = Path(__file__).parent
STATIC_DIR = APP_DIR / "static"
MAX_UPLOAD = 1 << 30          # 1 GB for raw uploads and commits
MAX_VERSIONS = 50             # undo depth kept on disk per document
MAX_RECENT = 20


DEFAULT_PORT = 47653


@dataclass
class Settings:
    port: int = field(default_factory=lambda: int(os.environ.get("PORT") or DEFAULT_PORT))
    data_dir: Path = field(default_factory=sysutil.data_dir)
    workers: int = field(default_factory=lambda: int(os.environ.get("PDF_EDITOR_WORKERS") or min(6, max(2, (os.cpu_count() or 4) // 2))))

    @property
    def work_dir(self) -> Path:
        return self.data_dir / "work"

    @property
    def incoming_dir(self) -> Path:
        return self.data_dir / "incoming"

    @property
    def recent_file(self) -> Path:
        return self.data_dir / "recent.json"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"
