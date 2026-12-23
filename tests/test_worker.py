import asyncio
import os
import subprocess

import pytest
from conftest import needs_ffmpeg

from clipforge.ffmpeg.runner import run_ffmpeg
from clipforge.queue.sqlite_queue import SQLiteQueue
from clipforge.worker.loop import worker_main


@pytest.fixture
def dirs(tmp_path):
    return str(tmp_path / "tmp"), str(tmp_path / "out")


def states(events):
    return [e["state"] for _, e in events if e["type"] == "state"]


@needs_ffmpeg
def test_one_render_is_published_and_another_is_cancelled(tmp_path, dirs):
    tmp, out = dirs

    async def render(payload, work, emit):
        path, d = os.path.join(work, "out.mp4"), payload["seconds"]

        async def progress(p, fraction):
            await emit({"type": "progress", "fraction": round(fraction, 4), "out_time_s": p.out_time_s})

        await run_ffmpeg(["-y", *(["-re"] if payload.get("realtime") else []),
                          "-f", "lavfi", "-i", f"testsrc2=s=1080x1920:r=30:d={d}",
                          "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", path],
                         total_seconds=d, on_progress=progress, timeout_s=120)
        return path

    async def run():
        q = SQLiteQueue(str(tmp_path / "q.db"), lease_seconds=3)
        stop = asyncio.Event()
        worker = asyncio.create_task(worker_main(q, render, tmp, out, concurrency=2, stop=stop))
        ok = await q.enqueue("ok-key", {"seconds": 3})
        dup = await q.enqueue("ok-key", {"seconds": 3})
        assert dup.id == ok.id and not dup.created
        slow = await q.enqueue("slow-key", {"seconds": 60, "realtime": True})
        await asyncio.sleep(3)
        await q.cancel(slow.id)
        for _ in range(60):
            a, b = await q.get(ok.id), await q.get(slow.id)
            if a["state"] == "succeeded" and b["state"] == "cancelled":
                break
            await asyncio.sleep(0.5)
        stop.set()
        await worker
        assert a["state"] == "succeeded" and os.path.exists(a["result"]["output"])
        assert b["state"] == "cancelled"
        assert states(await q.events_after(ok.id))[-1] == "succeeded"
        assert states(await q.events_after(slow.id))[-2:] == ["running", "cancelled"]
        assert any(e["type"] == "progress" for _, e in await q.events_after(ok.id))

    asyncio.run(run())
    assert os.listdir(tmp) == []
    assert os.listdir(out) == ["ok-key.mp4"]
    assert not subprocess.run(["pgrep", "-f", "r=30:d=60"], capture_output=True).stdout
