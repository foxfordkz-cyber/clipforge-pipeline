"""Worker loop: claim -> per-attempt temp dir -> render with heartbeat/cancel -> atomic publish."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import sqlite3
import time
from typing import Awaitable, Callable

from clipforge.queue.sqlite_queue import SQLiteQueue

# render(job_payload, work_dir, emit) -> path of the finished file inside work_dir
RenderFn = Callable[[dict, str, Callable[[dict], Awaitable[None]]], Awaitable[str]]

log = logging.getLogger(__name__)


def output_path(out_root: str, key: str) -> str:
    """The key names the published file. It comes from whoever submits the job, so it must not lead to another folder."""
    windows = os.name == "nt"
    # File systems allow 255 bytes, on Windows 255 characters. The partial file below has a longer name.
    size = len(key) if windows else len(key.encode())
    if re.search(r"[/\\:\x00-\x1f]" if windows else r"[/\x00-\x1f]", key) or size > 200:
        raise ValueError(f"the job key {key[:80]!r} cannot be used as a file name")
    return os.path.join(out_root, f"{key}.mp4")


async def run_one(q: SQLiteQueue, render: RenderFn, tmp_root: str, out_root: str) -> bool:
    job = await q.claim()
    if job is None:
        return False
    work = os.path.join(tmp_root, f"{job.id}.a{job.attempts}")  # one dir per attempt: never reuse half-written state
    seq_state = {"last_emit": 0.0}

    async def emit(ev: dict) -> None:
        # throttle progress to <= 4/s; the queue itself records state changes
        now = time.monotonic()
        if ev.get("type") == "progress" and now - seq_state["last_emit"] < 0.25:
            return
        seq_state["last_emit"] = now
        try:
            await q.append_event(job.id, {"attempt": job.attempts, **ev})
        except sqlite3.Error as e:  # events only inform, so a lost one must not cost the render
            log.warning("job %s: event not written: %s", job.id, e)

    async def attempt() -> str:
        output_path(out_root, job.idempotency_key)  # refuses a bad key now, not after the render
        os.makedirs(work, exist_ok=False)  # in here, so that a full disk is an error of this attempt
        return await render(job.payload, work, emit)

    render_task = asyncio.create_task(attempt())

    async def heartbeat_loop():
        pause = q.lease_seconds / 3
        while True:
            await asyncio.sleep(pause)
            try:
                keep = await q.heartbeat(job.id)
            except sqlite3.Error as e:  # try again soon: without a heartbeat another worker gets the job
                log.warning("job %s: heartbeat not written: %s", job.id, e)
                pause = q.lease_seconds / 30
                continue
            if not keep:  # cancel requested or lease lost
                render_task.cancel()  # CancelledError reaches run_ffmpeg -> process group killed
                return
            pause = q.lease_seconds / 3

    hb = asyncio.create_task(heartbeat_loop())
    try:
        produced = await render_task
        final = output_path(out_root, job.idempotency_key)  # content-addressed: a duplicate run writes the same name
        partial = final + f".partial-{job.id}"
        shutil.move(produced, partial)  # same filesystem as out_root -> cheap
        os.replace(partial, final)  # atomic publish
        await q.finish(job.id, "succeeded", result={"output": final})
    except asyncio.CancelledError:
        if asyncio.current_task().cancelling():
            raise  # worker shutdown: leave the lease to expire -> job is retried elsewhere
        # Only the render was stopped, by heartbeat_loop: the user cancelled the job, or another worker
        # took it over, in which case finish() changes nothing.
        await q.finish(job.id, "cancelled", error="cancelled by user")
    except Exception as e:  # noqa: BLE001
        retryable = not isinstance(e, ValueError)  # e.g. validation errors are permanent
        await q.finish(job.id, "failed", error=str(e)[-4000:], retry_in=10.0 if retryable else None)
    finally:
        hb.cancel()
        with contextlib.suppress(BaseException):
            await hb
        shutil.rmtree(work, ignore_errors=True)
    return True


def janitor(tmp_root: str, out_root: str, older_than_s: float = 6 * 3600) -> int:
    """Run at worker start: remove attempt dirs and .partial files left by a killed worker.

    Only names that run_one makes: both folders may be shared, tmp_root could be /tmp.
    """
    cutoff, n = time.time() - older_than_s, 0
    for root, ours in ((tmp_root, r"[0-9a-f]{32}\.a\d+"), (out_root, r".*\.mp4\.partial-[0-9a-f]{32}")):
        if not os.path.isdir(root):
            continue
        for name in os.listdir(root):
            p = os.path.join(root, name)
            with contextlib.suppress(OSError):  # gone already, or in use: the next start tries again
                if re.fullmatch(ours, name) and os.path.getmtime(p) < cutoff:
                    shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)
                    n += 1
    return n


async def worker_main(q: SQLiteQueue, render: RenderFn, tmp_root: str, out_root: str, concurrency: int = 1,
                      idle_sleep: float = 0.5, stop: asyncio.Event | None = None) -> None:
    os.makedirs(tmp_root, exist_ok=True)
    os.makedirs(out_root, exist_ok=True)
    janitor(tmp_root, out_root)
    stop = stop or asyncio.Event()

    async def slot():
        own = SQLiteQueue(q.path, q.lease_seconds)  # its own lease owner
        errors = 0
        while not stop.is_set():
            try:
                worked = await run_one(own, render, tmp_root, out_root)
                errors = 0
            except Exception:  # noqa: BLE001 - ending here would also stop the renders of the other slots
                # A job that was claimed keeps its lease until that runs out. Then it is tried again.
                log.exception("the queue or the disk failed, the worker goes on")
                worked, errors = False, errors + 1
            if not worked:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(stop.wait(), max(idle_sleep, min(30.0, idle_sleep * 2 ** min(errors, 10))))

    await asyncio.gather(*[slot() for _ in range(concurrency)])
