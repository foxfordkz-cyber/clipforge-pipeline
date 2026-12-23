"""FFmpeg subprocess with progress parsing, wall-clock timeout, stall watchdog and a kill that leaves nothing behind."""
from __future__ import annotations

import asyncio
import collections
import os
import signal
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional


class FFmpegError(RuntimeError):
    def __init__(self, msg: str, returncode: int | None, stderr_tail: str):
        super().__init__(f"{msg} (rc={returncode})\n{stderr_tail}")
        self.returncode, self.stderr_tail = returncode, stderr_tail


class FFmpegTimeout(FFmpegError):
    pass


@dataclass
class Progress:
    out_time_s: float = 0.0
    frame: int = 0
    speed: Optional[float] = None
    done: bool = False
    raw: dict = field(default_factory=dict)
    stderr_tail: str = ""


async def _kill_group(proc: asyncio.subprocess.Process, grace: float) -> None:
    """SIGTERM the whole process group, then SIGKILL after `grace` seconds. Windows: end the process tree at once."""
    if proc.returncode is not None:
        return
    if os.name == "nt":
        # `ffmpeg` can be a small launcher that starts the real one (Chocolatey installs it so), and
        # proc.kill() would end only the launcher.
        taskkill = await asyncio.create_subprocess_exec(
            "taskkill", "/F", "/T", "/PID", str(proc.pid),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await taskkill.wait()
        if proc.returncode is None and taskkill.returncode != 0:
            proc.kill()
        await proc.wait()
        return
    try:
        pgid = os.getpgid(proc.pid)
    except ProcessLookupError:
        return
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5.0)):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(proc.wait(), wait)
            return
        except asyncio.TimeoutError:
            continue


async def run_ffmpeg(
    args: list[str],
    *,
    total_seconds: float,
    on_progress: Callable[[Progress, float], Awaitable[None]] | None = None,
    timeout_s: float,
    stall_timeout_s: float = 60.0,
    kill_grace_s: float = 5.0,
    cwd: str | None = None,
    stderr_lines: int = 200,
) -> Progress:
    """Run `ffmpeg <args>`; args must not contain -progress/-nostats/-nostdin (added here)."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-progress", "pipe:1", *args]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
        start_new_session=True,  # own process group -> killpg reaches every child
    )
    tail: collections.deque[str] = collections.deque(maxlen=stderr_lines)
    prog = Progress()
    last_advance = time.monotonic()

    async def read_stderr():
        assert proc.stderr
        async for line in proc.stderr:
            tail.append(line.decode("utf-8", "replace").rstrip())

    async def read_progress():
        nonlocal last_advance
        assert proc.stdout
        block: dict[str, str] = {}
        async for raw in proc.stdout:
            k, _, v = raw.decode("utf-8", "replace").strip().partition("=")
            block[k] = v
            if k != "progress":
                continue
            t_us = block.get("out_time_us") or block.get("out_time_ms")  # both are microseconds
            t = int(t_us) / 1e6 if t_us and t_us.lstrip("-").isdigit() else prog.out_time_s
            if t > prog.out_time_s or v == "end":
                last_advance = time.monotonic()
            prog.out_time_s = max(prog.out_time_s, t)
            prog.frame = int(block.get("frame", prog.frame) or 0)
            sp = block.get("speed", "").rstrip("x")
            prog.speed = float(sp) if sp.replace(".", "", 1).isdigit() else prog.speed
            prog.done, prog.raw = v == "end", dict(block)
            if on_progress:
                await on_progress(prog, min(1.0, prog.out_time_s / total_seconds) if total_seconds else 0.0)
            block = {}

    async def watchdog():
        start = time.monotonic()
        while True:
            await asyncio.sleep(1.0)
            now = time.monotonic()
            if now - start > timeout_s:
                raise FFmpegTimeout(f"ffmpeg exceeded {timeout_s:.0f}s wall clock", None, "\n".join(tail))
            if now - last_advance > stall_timeout_s:
                raise FFmpegTimeout(f"ffmpeg made no progress for {stall_timeout_s:.0f}s", None, "\n".join(tail))

    readers = asyncio.gather(read_stderr(), read_progress())
    dog = asyncio.create_task(watchdog())
    waiter = asyncio.create_task(proc.wait())
    try:
        done, _ = await asyncio.wait({dog, waiter}, return_when=asyncio.FIRST_COMPLETED)
        if dog in done:
            dog.result()  # re-raises FFmpegTimeout
        await readers
    except BaseException:  # timeout, CancelledError (job cancelled / worker shutdown), anything
        await _kill_group(proc, kill_grace_s)
        raise
    finally:
        dog.cancel()
        if not readers.done():
            readers.cancel()
    if proc.returncode != 0:
        raise FFmpegError("ffmpeg failed", proc.returncode, "\n".join(tail))
    prog.stderr_tail = "\n".join(tail)
    return prog


def render_timeout(total_seconds: float, fps: int, factor_30: float = 6.0, base_s: float = 120.0,
                   cap_s: float = 3 * 3600) -> float:
    """Wall-clock budget: base + factor x content length (x2 at 60 fps). Calibrate factor from BENCHMARK_PLAN p99."""
    factor = factor_30 * (2 if fps >= 60 else 1)
    return min(cap_s, base_s + factor * total_seconds)
