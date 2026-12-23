"""Real FFmpeg processes: progress, both timeouts, cancellation and error reporting."""
import asyncio
import os
import subprocess

import pytest
from conftest import needs_ffmpeg, posix_only

from clipforge.ffmpeg.runner import FFmpegError, FFmpegTimeout, run_ffmpeg

pytestmark = needs_ffmpeg


def ffmpeg_running(marker: str) -> bool:
    if os.name == "nt":
        listing = ["powershell", "-NoProfile", "-Command",
                   "(Get-CimInstance Win32_Process -Filter \"Name='ffmpeg.exe'\").CommandLine"]
        return marker in subprocess.run(listing, capture_output=True, text=True, check=True).stdout
    return bool(subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True).stdout.strip())


def test_progress_reaches_the_end():
    fractions = []

    async def on_progress(p, fraction):
        fractions.append(fraction)

    p = asyncio.run(run_ffmpeg(["-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=4", "-f", "null", "-"],
                               total_seconds=4, on_progress=on_progress, timeout_s=60))
    assert p.done and fractions[-1] >= 0.99


def test_wall_clock_timeout_kills_ffmpeg():
    with pytest.raises(FFmpegTimeout, match="wall clock"):
        asyncio.run(run_ffmpeg(["-re", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=30", "-f", "null", "-"],
                               total_seconds=600, timeout_s=3, kill_grace_s=2))
    assert not ffmpeg_running("testsrc2=s=320x240")


@posix_only  # Windows has no FIFO files
def test_stall_watchdog_kills_ffmpeg_when_the_input_never_delivers(tmp_path):
    fifo = str(tmp_path / "never.fifo")
    os.mkfifo(fifo)
    with open(fifo, "w+b", buffering=0):  # keeps the FIFO open but never writes
        with pytest.raises(FFmpegTimeout, match="no progress"):
            asyncio.run(run_ffmpeg(["-f", "s16le", "-ar", "48000", "-ac", "1", "-i", fifo, "-f", "null", "-"],
                                   total_seconds=10, timeout_s=60, stall_timeout_s=3, kill_grace_s=2))
        assert not ffmpeg_running("never.fifo")


def test_cancelling_the_task_kills_ffmpeg():
    async def run():
        task = asyncio.create_task(run_ffmpeg(
            ["-re", "-f", "lavfi", "-i", "testsrc2=s=320x200:r=30", "-f", "null", "-"],
            total_seconds=600, timeout_s=600))
        await asyncio.sleep(1.5)
        assert ffmpeg_running("testsrc2=s=320x200")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert not ffmpeg_running("testsrc2=s=320x200")


def test_failure_carries_the_stderr_tail():
    with pytest.raises(FFmpegError) as e:
        asyncio.run(run_ffmpeg(["-i", "/nonexistent.mp4", "-f", "null", "-"], total_seconds=1, timeout_s=30))
    assert not isinstance(e.value, FFmpegTimeout)
    assert e.value.returncode != 0 and "nonexistent" in e.value.stderr_tail
