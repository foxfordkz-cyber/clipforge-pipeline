"""The last step: the finished file gets its final name, or nothing changes."""
import asyncio
import errno
import os
import shutil
from pathlib import Path

import pytest
from test_worker import quick_render

from clipforge import cli
from clipforge.queue.sqlite_queue import SQLiteQueue
from clipforge.worker.loop import run_one


@pytest.fixture
def disk_full_while_copying(monkeypatch):
    """shutil.move copies when it cannot rename: to another disk, and on Windows onto a file that exists."""
    copies = []

    def move(source, target):
        copies.append(Path(target))
        Path(target).write_bytes(Path(source).read_bytes()[:4])
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(shutil, "move", move)
    return copies


@pytest.fixture
def command(tmp_path, monkeypatch):
    async def render_timeline(tl, assets, work, emit, timeout_s):
        return Path(await quick_render({}, str(work), emit))

    monkeypatch.setattr(cli, "render_timeline", render_timeline)
    (tmp_path / "t.json").write_text('{"project": {"id": "t", "title": "t"}, "scenes": [{"id": "a", "type": "color", "duration": 1}]}')
    (tmp_path / "videos").mkdir()
    return lambda output: cli.main(["render", str(tmp_path / "t.json"), "-o", str(output)])


def test_command_line_keeps_the_old_video_when_the_new_one_cannot_be_written(tmp_path, command, disk_full_while_copying, capsys):
    out = tmp_path / "videos" / "out.mp4"
    out.write_bytes(b"old video")
    assert command(out) == 1
    assert "No space left" in capsys.readouterr().err
    assert os.listdir(out.parent) == ["out.mp4"] and out.read_bytes() == b"old video"


def test_command_line_replaces_a_video_and_accepts_a_folder(tmp_path, command):
    videos = tmp_path / "videos"
    (videos / "a.mp4").write_bytes(b"old video")
    assert command(videos / "a.mp4") == 0
    assert command(videos) == 0
    assert {p.name: p.read_bytes() for p in videos.iterdir()} == {"a.mp4": b"new video", "out.mp4": b"new video"}


def test_worker_leaves_no_half_copy_and_shares_none_between_attempts(tmp_path, disk_full_while_copying):
    tmp, out = tmp_path / "tmp", tmp_path / "out"
    tmp.mkdir()
    out.mkdir()

    async def run():
        q = SQLiteQueue(str(tmp_path / "q.db"))
        j = await q.enqueue("k", {}, max_attempts=2)
        for _ in range(2):
            q._tx(lambda con: con.execute("UPDATE jobs SET run_after=0"))  # do not wait 10 s for the second attempt
            assert await run_one(q, quick_render, str(tmp), str(out))
            assert os.listdir(out) == [] and os.listdir(tmp) == []
        job = await q.get(j.id)
        assert job["state"] == "failed" and "No space left" in job["error"]

    asyncio.run(run())
    first, second = disk_full_while_copying
    assert first != second, "an attempt that lost its lease could write into the file of the next one"
