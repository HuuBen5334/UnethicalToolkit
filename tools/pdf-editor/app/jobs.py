"""Heavy PDF work runs in a pool of worker processes.

PyMuPDF is single-threaded and holds the GIL while it works, so running ops in
server threads would stall every other request. Worker processes keep the server
responsive, let several documents be processed at once, and contain crashes."""
from __future__ import annotations

import importlib
import multiprocessing as mp
import os
import signal
import sys
import threading
import time
import traceback
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool

from .errors import ApiError


def _init_worker() -> None:
    # Ctrl+C / Ctrl+Break go to the whole process group; the server shuts the
    # pool down itself, so workers ignore them (SIGTERM still ends a worker).
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, signal.SIG_IGN)
    importlib.import_module("app.ops")
    importlib.import_module("app.convert")


def _ping() -> int:
    return os.getpid()


def _call(module: str, name: str, args: tuple):
    """Runs in the worker: turns any unexpected error into an ApiError (which pickles)."""
    try:
        return getattr(importlib.import_module(module), name)(*args)
    except ApiError:
        raise
    except MemoryError:
        raise ApiError(507, "Not enough memory for this operation.", "no_memory") from None
    except Exception as e:  # noqa: BLE001
        traceback.print_exc(file=sys.stderr)
        raise ApiError(500, f"{type(e).__name__}: {e}", "internal") from None


class Jobs:
    def __init__(self, workers: int):
        self.workers = max(1, workers)
        self._pool: ProcessPoolExecutor | None = None
        self._lock = threading.Lock()

    def _get(self) -> ProcessPoolExecutor:
        with self._lock:
            if self._pool is None:
                self._pool = ProcessPoolExecutor(
                    self.workers, mp_context=mp.get_context("spawn"),
                    initializer=_init_worker, max_tasks_per_child=500)
            return self._pool

    def warm(self) -> None:
        pool = self._get()
        for _ in range(self.workers):
            pool.submit(_ping)

    def run(self, fn, *args):
        """Run module-level function `fn` in a worker and return its result."""
        pool = self._get()
        try:
            return pool.submit(_call, fn.__module__, fn.__name__, args).result()
        except BrokenProcessPool:
            with self._lock:
                if self._pool is pool:
                    self._pool = None
            pool.shutdown(wait=False, cancel_futures=True)
            raise ApiError(500, "The PDF engine crashed while working on this file.", "engine_crash") from None

    def run_many(self, fn, arglist: list[tuple]) -> list:
        """Run fn(*args) for each args in parallel; results in order."""
        pool = self._get()
        futs = [pool.submit(_call, fn.__module__, fn.__name__, args) for args in arglist]
        try:
            return [f.result() for f in futs]
        except BrokenProcessPool:
            with self._lock:
                if self._pool is pool:
                    self._pool = None
            pool.shutdown(wait=False, cancel_futures=True)
            raise ApiError(500, "The PDF engine crashed while working on this file.", "engine_crash") from None
        finally:
            for f in futs:
                f.cancel()

    def shutdown(self, timeout: float = 2.0) -> None:
        """Stop the workers: idle ones exit at once; busy ones (a long OCR, say) are
        terminated after `timeout` seconds so the server can exit promptly."""
        with self._lock:
            pool, self._pool = self._pool, None
        if not pool:
            return
        procs = list((getattr(pool, "_processes", None) or {}).values())
        pool.shutdown(wait=False, cancel_futures=True)
        deadline = time.monotonic() + timeout
        for p in procs:
            p.join(max(0.0, deadline - time.monotonic()))
        for p in procs:
            if p.is_alive():
                p.terminate()
                p.join(2)
