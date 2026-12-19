"""In-memory job queue that runs ffmpeg with progress, cancel and safe output handling."""
from __future__ import annotations

import asyncio
import glob
import json
import logging
import os
import shutil
import sys
import time
import uuid
from collections import deque
from pathlib import Path

from .. import ffbin, osutil
from . import config
from .media import ApiError, commit_output, part_path, release_output, reserve_output, summarize_stderr
from .plans import Plan, compress_video_args

log = logging.getLogger("mediaconv")


class JobError(Exception):
    pass


class Job:
    def __init__(self, input_path: str, op: str, input_size: int):
        self.id = uuid.uuid4().hex[:12]
        self.input = input_path
        self.name = os.path.basename(input_path)
        self.op = op
        self.label = ""
        self.status = "queued"
        self.progress = 0.0
        self.stage: str | None = None
        self.speed: float | None = None
        self.eta: float | None = None
        self.output: str | None = None
        self.output_size: int | None = None
        self.input_size = input_size
        self.note: str | None = None
        self.error: str | None = None
        self.created_at = time.time()
        self.finished_at: float | None = None
        # internal
        self.plan: Plan | None = None
        self.task: asyncio.Task | None = None
        self.procs: set = set()
        self.temps: set[str] = set()
        self.reserved: str | None = None

    def public(self) -> dict:
        return {
            "id": self.id, "input": self.input, "name": self.name, "op": self.op, "label": self.label,
            "status": self.status, "progress": round(self.progress, 1), "stage": self.stage,
            "speed": None if self.speed is None else round(self.speed, 2),
            "eta": None if self.eta is None else round(self.eta, 1),
            "output": self.output, "output_size": self.output_size, "input_size": self.input_size,
            "note": self.note, "error": self.error, "created_at": self.created_at,
            "finished_at": self.finished_at,
        }

    @property
    def active(self) -> bool:
        return self.status in ("queued", "running")


TOOL_ROOT = Path(__file__).resolve().parents[2]   # tools/media-extractor


def _base() -> list[str]:
    return [ffbin.ffmpeg(), "-hide_banner", "-nostdin", "-loglevel", "error",
            "-progress", "pipe:1", "-nostats", "-n"]


def _kill(proc) -> None:
    osutil.kill_tree(proc)


class Manager:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.sems: dict[str, asyncio.Semaphore] = {}
        self.partials: set[str] = set()

    # ------------------------------------------------------------ lifecycle

    def startup(self) -> None:
        self.sems = {k: asyncio.Semaphore(v) for k, v in config.QUEUE_LIMITS.items()}
        for d in (config.UPLOADS_DIR, config.TEMP_DIR):
            shutil.rmtree(d, ignore_errors=True)
            d.mkdir(parents=True, exist_ok=True)
        # Partial outputs left by a crash (only files we recorded, only .part names).
        try:
            stale = json.loads(config.PARTIALS_FILE.read_text())
        except (OSError, ValueError):
            stale = []
        for p in stale if isinstance(stale, list) else []:
            b = os.path.basename(p) if isinstance(p, str) else ""
            if b.startswith(".") and ".part." in b:
                try:
                    os.unlink(p)
                except OSError:
                    pass
        self._save_partials()

    async def shutdown(self) -> None:
        tasks = [j.task for j in self.jobs.values() if j.task and not j.task.done()]
        for j in self.jobs.values():
            for p in list(j.procs):
                _kill(p)
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=10)

    def kill_all_sync(self) -> None:
        """atexit fallback: make sure no ffmpeg outlives us."""
        for j in self.jobs.values():
            for p in list(j.procs):
                _kill(p)
            for t in list(j.temps):
                try:
                    os.unlink(t)
                except OSError:
                    pass

    def _save_partials(self) -> None:
        try:
            config.PARTIALS_FILE.parent.mkdir(parents=True, exist_ok=True)
            config.PARTIALS_FILE.write_text(json.dumps(sorted(self.partials)))
        except OSError:
            pass

    def _track(self, job: Job, temp: str) -> None:
        job.temps.add(temp)
        self.partials.add(temp)
        self._save_partials()

    def _untrack(self, job: Job, temp: str, delete: bool) -> None:
        if delete:
            try:
                os.unlink(temp)
            except OSError:
                pass
        job.temps.discard(temp)
        self.partials.discard(temp)
        self._save_partials()

    # ------------------------------------------------------------ public API

    def submit(self, job: Job) -> None:
        self.jobs[job.id] = job
        if job.status == "queued":
            job.task = asyncio.create_task(self._run(job))

    def list(self) -> list[dict]:
        return [j.public() for j in sorted(self.jobs.values(), key=lambda j: j.created_at, reverse=True)]

    def get(self, job_id: str) -> Job:
        j = self.jobs.get(job_id)
        if not j:
            raise ApiError(404, "not_found", "No such job.")
        return j

    async def cancel(self, job_id: str) -> Job:
        j = self.get(job_id)
        if not j.active:
            return j
        if j.task and not j.task.done():
            for p in list(j.procs):
                _kill(p)
            j.task.cancel()
            await asyncio.wait([j.task], timeout=10)
        if j.active:
            j.status = "cancelled"
            j.finished_at = time.time()
        return j

    def clear(self) -> None:
        for k in [k for k, j in self.jobs.items() if not j.active]:
            del self.jobs[k]

    # ------------------------------------------------------------ runner

    async def _run(self, job: Job) -> None:
        plan = job.plan
        assert plan is not None
        try:
            async with self.sems[plan.queue]:
                if job.status != "queued":
                    return
                job.status = "running"
                job.stage = plan.stage
                if plan.kind == "compress":
                    await self._compress(job)
                elif plan.kind == "webp":
                    await self._webp(job)
                else:
                    await self._simple(job)
                job.progress = 100.0
                job.status = "done"
        except asyncio.CancelledError:
            job.status = "cancelled"
        except JobError as e:
            job.status = "error"
            job.error = str(e)
        except ApiError as e:
            job.status = "error"
            job.error = e.message
        except Exception as e:  # pragma: no cover - unexpected
            log.exception("job %s failed", job.id)
            job.status = "error"
            job.error = f"Internal error: {e}"
        finally:
            for p in list(job.procs):
                _kill(p)
            for t in list(job.temps):
                self._untrack(job, t, delete=True)
            release_output(job.reserved)
            shutil.rmtree(config.TEMP_DIR / job.id, ignore_errors=True)
            job.stage = None
            job.speed = None
            job.eta = None
            job.finished_at = time.time()
            if plan.notes:
                job.note = " ".join(dict.fromkeys(plan.notes))

    def _input(self, job: Job) -> list[str]:
        p = job.plan
        a: list[str] = []
        if p.start > 0:
            a += ["-ss", f"{p.start:.3f}"]
        a += ["-i", osutil.ff_path(job.input)]
        if p.trimmed and p.clip:
            a += ["-t", f"{p.clip:.3f}"]
        return a

    def _reserve(self, job: Job, ext: str | None = None) -> tuple[str, str]:
        p = job.plan
        final = reserve_output(p.out_dir, p.stem, ext or p.ext)
        job.reserved = final
        temp = part_path(final)
        self._track(job, temp)
        return final, temp

    def _finish(self, job: Job, temp: str, final: str) -> None:
        if not os.path.isfile(temp) or os.path.getsize(temp) == 0:
            raise JobError("ffmpeg produced no output.")
        out = commit_output(temp, final)
        self._untrack(job, temp, delete=False)
        job.output = out
        job.output_size = os.path.getsize(out)

    async def _exec(self, job: Job, argv: list[str], *, lo: float = 0, hi: float = 100,
                    stage: str | None = None, duration: float | None = None,
                    extra_eta: float = 0.0, progress: bool = True, cwd: str | None = None) -> None:
        if stage:
            job.stage = stage
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, cwd=cwd, **osutil.popen_kwargs(),
        )
        job.procs.add(proc)
        tail: deque[str] = deque(maxlen=40)

        async def read_err() -> None:
            async for line in proc.stderr:
                tail.append(line.decode("utf-8", "replace"))

        err_task = asyncio.create_task(read_err())
        try:
            t, speed = 0.0, None
            async for raw in proc.stdout:
                if not progress:
                    continue
                k, _, v = raw.decode("utf-8", "replace").strip().partition("=")
                v = v.strip()
                if k == "out_time_us":
                    try:
                        t = max(0.0, int(v) / 1e6)
                    except ValueError:
                        pass
                elif k == "speed":
                    try:
                        speed = float(v.rstrip("x"))
                    except ValueError:
                        speed = None
                elif k == "progress":
                    if duration:
                        frac = min(1.0, t / duration)
                        job.progress = max(job.progress, lo + (hi - lo) * frac)
                        if job.stage == "Building palette" and t > 0:
                            job.stage = "Encoding"
                    job.speed = speed if speed and speed > 0 else None
                    if job.speed and duration:
                        job.eta = max(0.0, duration - t) / job.speed + extra_eta / job.speed
            rc = await proc.wait()
            await err_task
        finally:
            if proc.returncode is None:
                _kill(proc)
                try:
                    await asyncio.wait_for(asyncio.shield(proc.wait()), 5)
                except (asyncio.TimeoutError, asyncio.CancelledError):
                    pass
            err_task.cancel()
            job.procs.discard(proc)
        if rc != 0:
            raise JobError(summarize_stderr(list(tail)))
        job.progress = max(job.progress, hi)

    # ------------------------------------------------------------ op runners

    async def _simple(self, job: Job) -> None:
        p = job.plan
        final, temp = self._reserve(job)
        argv = _base() + self._input(job) + p.args + [osutil.ff_path(temp)]
        await self._exec(job, argv, duration=p.clip, stage=p.stage)
        self._finish(job, temp, final)

    async def _compress(self, job: Job) -> None:
        p = job.plan
        c = p.compress
        D = p.clip
        work = config.TEMP_DIR / job.id
        work.mkdir(parents=True, exist_ok=True)
        # Relative to cwd=work: an absolute Windows path ("C:\\…") would break
        # -x265-params, whose values are ':'-separated.
        stats = "pass"
        cwd = str(work)
        final, temp = self._reserve(job)
        inp = self._input(job)
        v = c["v_kbps"]

        async def encode(v_kbps: float, retry: bool) -> None:
            label = " (retry)" if retry else ""
            if c["two_pass"]:
                if not retry:
                    a1 = (_base() + inp + c["vmap"] + c["vf"] + compress_video_args(c, v_kbps, 1, stats)
                          + ["-an", "-f", "null", "-"])
                    await self._exec(job, a1, lo=0, hi=35, stage="Pass 1 of 2", duration=D, extra_eta=D * 2,
                                     cwd=cwd)
                a2 = (_base() + inp + c["vmap"] + c["vf"] + compress_video_args(c, v_kbps, 2, stats)
                      + c["audio"] + c["tail"] + [osutil.ff_path(temp)])
                await self._exec(job, a2, lo=35, hi=100, stage="Pass 2 of 2" + label, duration=D, cwd=cwd)
            else:
                a = (_base() + inp + c["vmap"] + c["vf"] + compress_video_args(c, v_kbps, None, stats)
                     + c["audio"] + c["tail"] + [osutil.ff_path(temp)])
                await self._exec(job, a, stage="Encoding" + label, duration=D, cwd=cwd)

        await encode(v, False)
        target = c["target_bytes"]
        size = os.path.getsize(temp)
        if size > target:
            over_kbps = (size - target) * 8 / D / 1000
            v2 = max(20.0, (v - over_kbps) * 0.97)
            os.unlink(temp)
            job.progress = 35.0 if c["two_pass"] else 0.0
            await encode(v2, True)
            size = os.path.getsize(temp)
            mb = size / (1024 * 1024)
            if size > target:
                p.notes.append(f"Still over target after a retry: {mb:.1f} MB.")
            else:
                p.notes.append(f"Retried at a lower bitrate: {mb:.1f} MB.")
        self._finish(job, temp, final)

    async def _webp(self, job: Job) -> None:
        p = job.plan
        w = p.webp
        if w["engine"] == "ffmpeg":
            # One step with ffmpeg's libwebp_anim encoder.
            final, temp = self._reserve(job)
            argv = (_base() + self._input(job) + p.args
                    + ["-c:v", "libwebp_anim", "-lossless", "0", "-quality", str(w["q"]),
                       "-compression_level", "4", "-loop", str(w["loop"]), "-f", "webp", osutil.ff_path(temp)])
            await self._exec(job, argv, stage="Encoding WebP", duration=p.clip)
            self._finish(job, temp, final)
            return
        # Pillow: frames → PNG, then a child Python process (killable on cancel) encodes them.
        frames_dir = config.TEMP_DIR / job.id / "frames"
        frames_dir.mkdir(parents=True, exist_ok=True)
        argv = (_base() + self._input(job) + p.args
                + ["-f", "image2", osutil.ff_path(str(frames_dir / "f_%05d.png"))])
        await self._exec(job, argv, lo=0, hi=50, stage="Extracting frames", duration=p.clip)
        if not glob.glob(str(frames_dir / "f_*.png")):
            raise JobError("No frames in the selected range.")
        final, temp = self._reserve(job)
        delay = str(max(10, round(1000 / w["fps"])))
        cmd = [sys.executable, "-m", "server.mediaconv.webpenc", str(frames_dir), temp,
               delay, str(w["q"]), str(w["loop"])]
        job.speed = job.eta = None
        await self._exec(job, cmd, lo=50, hi=100, stage="Encoding WebP", progress=False, cwd=str(TOOL_ROOT))
        self._finish(job, temp, final)
