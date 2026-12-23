"""Reference worker loop: claim -> per-attempt temp dir -> render with heartbeat/cancel -> atomic publish."""
from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import time
from typing import Awaitable, Callable

from clipforge.queue.sqlite_queue import SQLiteQueue

# render(job_payload, work_dir, emit) -> path of the finished file inside work_dir
RenderFn = Callable[[dict, str, Callable[[dict], Awaitable[None]]], Awaitable[str]]


class JobCancelled(Exception):
    pass


async def run_one(q: SQLiteQueue, render: RenderFn, tmp_root: str, out_root: str) -> bool:
    job = await q.claim()
    if job is None:
        return False
    work = os.path.join(tmp_root, f"{job.id}.a{job.attempts}")  # one dir per attempt: never reuse half-written state
    os.makedirs(work, exist_ok=False)
    seq_state = {"last_emit": 0.0}

    async def emit(ev: dict) -> None:
        # throttle progress to <= 4/s; state changes always go through
        now = time.monotonic()
        if ev.get("type") == "progress" and now - seq_state["last_emit"] < 0.25:
            return
        seq_state["last_emit"] = now
        await q.append_event(job.id, {"ts": time.time(), "attempt": job.attempts, **ev})

    render_task = asyncio.create_task(render(job.payload, work, emit))

    async def heartbeat_loop():
        while True:
            await asyncio.sleep(q.lease_seconds / 3)
            if not await q.heartbeat(job.id):  # cancel requested or lease lost
                render_task.cancel()  # CancelledError reaches run_ffmpeg -> process group killed
                return

    hb = asyncio.create_task(heartbeat_loop())
    await emit({"type": "state", "state": "running"})
    try:
        produced = await render_task
        key = job.idempotency_key
        final = os.path.join(out_root, f"{key}.mp4")  # content-addressed: a duplicate run writes the same name
        partial = final + f".partial-{job.id}"
        shutil.move(produced, partial)  # same filesystem as out_root -> cheap
        os.replace(partial, final)  # atomic publish
        await q.finish(job.id, "succeeded", result={"output": final})
        await emit({"type": "state", "state": "succeeded", "output": final})
    except asyncio.CancelledError:
        info = await q.get(job.id)
        if info and info["cancel_requested"]:
            await q.finish(job.id, "cancelled", error="cancelled by user")
            await emit({"type": "state", "state": "cancelled"})
        else:
            raise  # worker shutdown: leave the lease to expire -> job is retried elsewhere
    except Exception as e:  # noqa: BLE001
        retryable = not isinstance(e, ValueError)  # e.g. validation errors are permanent
        await q.finish(job.id, "failed", error=str(e)[-4000:], retry_in=10.0 if retryable else None)
        await emit({"type": "state", "state": "retrying" if retryable else "failed", "error": str(e)[-500:]})
    finally:
        hb.cancel()
        with contextlib.suppress(BaseException):
            await hb
        shutil.rmtree(work, ignore_errors=True)
    return True


def janitor(tmp_root: str, out_root: str, older_than_s: float = 6 * 3600) -> int:
    """Run at worker start: remove attempt dirs and .partial files left by a killed worker."""
    cutoff, n = time.time() - older_than_s, 0
    for root, pattern in ((tmp_root, None), (out_root, ".partial-")):
        if not os.path.isdir(root):
            continue
        for name in os.listdir(root):
            p = os.path.join(root, name)
            if (pattern is None or pattern in name) and os.path.getmtime(p) < cutoff:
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
        while not stop.is_set():
            if not await run_one(q, render, tmp_root, out_root):
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(stop.wait(), idle_sleep)

    await asyncio.gather(*[slot() for _ in range(concurrency)])
