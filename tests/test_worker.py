import asyncio
import errno
import os
import sqlite3
import time
from pathlib import Path

import pytest
from conftest import needs_ffmpeg
from test_runner import ffmpeg_running

from clipforge.ffmpeg.runner import run_ffmpeg
from clipforge.queue.sqlite_queue import SQLiteQueue
from clipforge.worker.loop import janitor, run_one, worker_main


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
    assert not ffmpeg_running("r=30:d=60")


async def until(condition, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not await condition():
            await asyncio.sleep(0.01)


def expire_first_attempt(q):
    q._tx(lambda con: con.execute("UPDATE jobs SET lease_expires=0 WHERE state='running' AND attempts=1"))


async def quick_render(payload, work, emit):
    path = os.path.join(work, "out.mp4")
    with open(path, "wb") as f:
        f.write(b"new video")
    return path


@pytest.mark.parametrize("fault", ["disk full", "claim fails", "finish fails"])
def test_a_fault_of_the_disk_or_the_database_does_not_end_the_worker(tmp_path, dirs, monkeypatch, fault):
    faults = []

    def failing(real, error, times=1, when=lambda *args: True):
        def wrapper(*args, **kwargs):
            if len(faults) < times and when(*args):
                faults.append(error)
                raise error
            return real(*args, **kwargs)
        return wrapper

    if fault == "disk full":
        full = OSError(errno.ENOSPC, "No space left on device")
        monkeypatch.setattr(os, "makedirs", failing(os.makedirs, full, when=lambda path, *_: path.endswith(".a1")))
    else:
        name, locked = "_" + fault.split()[0], sqlite3.OperationalError("database is locked")
        # finish: "succeeded" cannot be written, and then "failed" cannot be written either
        monkeypatch.setattr(SQLiteQueue, name, failing(getattr(SQLiteQueue, name), locked, times=2))

    async def run():
        q = SQLiteQueue(str(tmp_path / "q.db"))
        first, second = await q.enqueue("first", {}), await q.enqueue("second", {})
        stop = asyncio.Event()
        worker = asyncio.create_task(worker_main(q, quick_render, *dirs, idle_sleep=0.02, stop=stop))

        async def second_is_done():
            assert not worker.done(), f"the worker ended: {worker.exception()!r}"
            return (await q.get(second.id))["state"] == "succeeded"

        await until(second_is_done)
        stop.set()
        await worker
        assert faults
        if fault == "disk full":
            job = await q.get(first.id)
            assert job["state"] == "queued" and "No space left" in job["error"], "it is tried again later"

    asyncio.run(run())


BAD_ON_THIS_SYSTEM = ["..\\other\\video", "c:video", "video:stream"] if os.name == "nt" else ["ә" * 101]


@pytest.mark.parametrize("key", ["../other/video", "{tmp}/other/video", "sub/video", "k\n", "k" * 201, *BAD_ON_THIS_SYSTEM])
def test_a_key_that_is_not_a_file_name_is_refused_before_the_render(tmp_path, dirs, key):
    rendered = []

    async def render(payload, work, emit):
        rendered.append(work)
        return await quick_render(payload, work, emit)

    async def run():
        for d in (*dirs, tmp_path / "other"):
            os.makedirs(d)
        (tmp_path / "other" / "video.mp4").write_text("someone else's")
        q = SQLiteQueue(str(tmp_path / "q.db"))
        j = await q.enqueue(key.format(tmp=tmp_path), {})
        await run_one(q, render, *dirs)
        job = await q.get(j.id)
        assert (tmp_path / "other" / "video.mp4").read_text() == "someone else's"
        assert (job["state"], job["attempts"], rendered) == ("failed", 1, [])
        assert "file name" in job["error"]

    asyncio.run(run())


def test_a_key_may_have_spaces_and_kazakh_letters(tmp_path, dirs):
    async def run():
        for d in dirs:
            os.makedirs(d)
        q = SQLiteQueue(str(tmp_path / "q.db"))
        j = await q.enqueue("менің бейнем 1..2", {})
        await run_one(q, quick_render, *dirs)
        assert (await q.get(j.id))["state"] == "succeeded"

    asyncio.run(run())
    assert os.listdir(dirs[1]) == ["менің бейнем 1..2.mp4"]


def test_janitor_removes_only_what_a_killed_worker_left(tmp_path, dirs):
    tmp, out = map(Path, dirs)
    job = "0123456789abcdef" * 2
    ours = [tmp / f"{job}.a1" / "out.mp4", out / f"key.mp4.partial-{job}.a1"]
    others = [tmp / "photos" / "1.jpg", tmp / "notes.txt", tmp / f"{job}.a1.txt", out / "key.mp4", out / "my.partial-cut" / "1.mp4"]
    recent = tmp / f"{job}.a2" / "out.mp4"
    for path in (*ours, *others, recent):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
    old = time.time() - 7 * 3600
    for path in (*tmp.iterdir(), *out.iterdir()):
        if path != recent.parent:
            os.utime(path, (old, old))
    assert janitor(*dirs) == 2
    assert [p.name for p in ours if p.exists()] == []
    assert [p.name for p in (*others, recent) if not p.exists()] == []


def test_janitor_leaves_a_file_that_it_cannot_remove(tmp_path, dirs, monkeypatch):
    """Another worker may be removing it at the same moment, or on Windows another program has it open."""
    partial = Path(dirs[1]) / f"key.mp4.partial-{'0' * 32}"
    partial.parent.mkdir()
    partial.touch()
    os.utime(partial, (0, 0))

    def refuse(path):
        raise PermissionError(errno.EACCES, "Permission denied", path)

    monkeypatch.setattr(os, "remove", refuse)
    assert janitor(*dirs) == 0


@pytest.mark.parametrize("write", ["_heartbeat", "_append_event"])
def test_a_locked_database_during_a_render_costs_neither_the_lease_nor_the_render(tmp_path, dirs, monkeypatch, write):
    calls = []
    real = getattr(SQLiteQueue, write)

    def locked_once(*args):
        calls.append(write)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        return real(*args)

    async def run():
        db = str(tmp_path / "q.db")
        q, other = SQLiteQueue(db, lease_seconds=1.5), SQLiteQueue(db)
        job = await q.enqueue("k", {})
        monkeypatch.setattr(SQLiteQueue, write, locked_once)
        taken = []

        async def render(payload, work, emit):
            await emit({"type": "progress", "fraction": 0.1})
            for _ in range(10):  # twice as long as the lease
                await asyncio.sleep(0.3)
                taken.append(await other.claim())
            return await quick_render(payload, work, emit)

        for d in dirs:
            os.makedirs(d)
        await run_one(q, render, *dirs)
        assert calls
        assert not any(taken), "another worker got the job while it was still being rendered"
        assert (await q.get(job.id))["state"] == "succeeded"
        assert states(await q.events_after(job.id)) == ["queued", "running", "succeeded"]

    asyncio.run(run())


@pytest.mark.parametrize(("max_attempts", "last"), [(1, "failed"), (2, "retrying")])
def test_failed_render_reports_whether_it_will_be_retried(tmp_path, max_attempts, last):
    async def render(payload, work, emit):
        raise RuntimeError("ffmpeg failed")

    async def run():
        q = SQLiteQueue(str(tmp_path / "q.db"))
        j = await q.enqueue("k", {}, max_attempts=max_attempts)
        await run_one(q, render, str(tmp_path), str(tmp_path))
        events = await q.events_after(j.id)
        assert states(events)[-1] == last
        assert "ffmpeg failed" in events[-1][1]["error"]

    asyncio.run(run())


def test_worker_keeps_running_after_another_worker_takes_over_its_job(tmp_path, dirs):
    async def render(payload, work, emit):
        if payload.get("hang"):
            await asyncio.Event().wait()
        path = os.path.join(work, "out.mp4")
        open(path, "w").close()
        return path

    async def run():
        db = str(tmp_path / "q.db")
        q, other = SQLiteQueue(db, lease_seconds=0.3), SQLiteQueue(db)
        stop = asyncio.Event()
        worker = asyncio.create_task(worker_main(q, render, *dirs, idle_sleep=0.02, stop=stop))
        taken = await q.enqueue("taken", {"hang": True})

        async def running():
            return (await q.get(taken.id))["state"] == "running"

        async def other_worker_claims_it():
            expire_first_attempt(q)
            return await other.claim()

        await until(running)
        await until(other_worker_claims_it)

        later = await q.enqueue("later", {})

        async def later_is_done():
            assert not worker.done(), "losing one lease stopped the whole worker"
            return (await q.get(later.id))["state"] == "succeeded"

        await until(later_is_done)
        stop.set()
        await worker
        assert (await q.get(taken.id))["state"] == "running", "it now belongs to the other worker"

    asyncio.run(run())


def test_slot_stops_rendering_when_another_slot_of_the_same_worker_takes_over(tmp_path, dirs):
    started, cancelled = [], []
    release = asyncio.Event()

    async def render(payload, work, emit):
        attempt = work[-1]
        started.append(attempt)
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.append(attempt)
            raise
        path = os.path.join(work, "out.mp4")
        open(path, "w").close()
        return path

    async def run():
        # Not shorter: a heartbeat later than the lease costs the second attempt too, and there is no third one
        q = SQLiteQueue(str(tmp_path / "q.db"), lease_seconds=3)
        stop = asyncio.Event()
        worker = asyncio.create_task(worker_main(q, render, *dirs, concurrency=2, idle_sleep=0.02, stop=stop))
        j = await q.enqueue("k", {}, max_attempts=2)

        async def second_attempt_started():
            if started:
                expire_first_attempt(q)  # repeated, because the first slot's heartbeat may renew it
            return "2" in started

        await until(second_attempt_started)
        await asyncio.sleep(3.5)  # several heartbeats of the first slot, and longer than the lease of the second
        release.set()

        async def done():
            return (await q.get(j.id))["state"] == "succeeded"

        await until(done)
        stop.set()
        await worker
        assert started == ["1", "2"] and cancelled == ["1"], "the job was rendered twice at the same time"

    asyncio.run(run())


def test_shutdown_is_not_swallowed_while_a_cancelled_render_is_being_killed(tmp_path, dirs):
    async def run():
        killing = asyncio.Event()

        async def render(payload, work, emit):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                killing.set()
                await asyncio.sleep(5)  # like run_ffmpeg waiting out its kill grace
                raise

        q = SQLiteQueue(str(tmp_path / "q.db"), lease_seconds=0.3)
        worker = asyncio.create_task(worker_main(q, render, *dirs, idle_sleep=0.02))
        j = await q.enqueue("k", {})

        async def running():
            return (await q.get(j.id))["state"] == "running"

        await until(running)
        await q.cancel(j.id)
        await asyncio.wait_for(killing.wait(), 5)
        worker.cancel()
        done, _ = await asyncio.wait({worker}, timeout=2)
        assert done and worker.cancelled()

    asyncio.run(run())
