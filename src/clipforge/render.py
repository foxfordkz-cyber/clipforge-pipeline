"""Render a timeline: check the assets, then run FFmpeg (sound measurement, then the video)."""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Awaitable, Callable, Coroutine

from clipforge import captions, compiler
from clipforge.compiler import Media, MediaMap, RenderError
from clipforge.ffmpeg.runner import render_timeout, run_ffmpeg
from clipforge.timeline.models import Timeline

Emit = Callable[[dict], Awaitable[None]]

PART_SECONDS = float(os.environ.get("CF_PART", 10))
PROCESSES = int(os.environ.get("CF_PROC", 2))
PART_THREADS = int(os.environ.get("CF_THREADS", 0))


async def render_timeline(tl: Timeline, asset_root: Path, work: Path, emit: Emit,
                          timeout_s: float | None = None, part_seconds: float = PART_SECONDS) -> Path:
    """Render into `work` and return the finished file. Raises RenderError or FFmpegError.

    `timeout_s` is the time limit for all FFmpeg runs together.
    """
    compiler.check_supported(tl)
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise RenderError(f"{tool} was not found. Install FFmpeg 6.1 or newer and put it on PATH")
    media, warnings = await asyncio.to_thread(find_media, tl, asset_root)
    compiler.compile_render(tl, media, "out.mp4")  # refuses now what it would refuse after the loudness pass
    warnings += await asyncio.to_thread(font_warnings, captions.fonts(tl))
    for message in warnings:
        await emit({"type": "warning", "message": message})

    subtitles = captions.build_ass(tl)
    if subtitles:
        (work / compiler.CAPTIONS_FILE).write_text(subtitles, encoding="utf-8", newline="\n")

    total = tl.total_duration()
    deadline = time.monotonic() + (render_timeout(total, tl.canvas.fps) if timeout_s is None else timeout_s)

    async def ffmpeg(args: list[str], on_progress=None):
        return await run_ffmpeg(args, on_progress=on_progress, total_seconds=total, cwd=str(work),
                                timeout_s=max(0.0, deadline - time.monotonic()))

    loudness = ""
    if any(media[a.src] for a in tl.audio_tracks):
        loudness = compiler.loudnorm(tl)
        if tl.export_preset.loudness.two_pass:
            await emit({"type": "stage", "stage": "loudness_measure"})
            done = await ffmpeg(compiler.compile_measure(tl, media))
            measured = parse_loudness(done.stderr_tail)
            silent = float(measured["input_i"]) < -70  # also true for "-inf"
            loudness = "" if silent else compiler.loudnorm(tl, measured)

    await emit({"type": "stage", "stage": "render"})
    parts = compiler.split(tl, part_seconds)
    done_s, speeds = [0.0] * len(parts), [0.0] * len(parts)

    def progress(i: int):
        async def report(p, _):
            done_s[i], speeds[i] = p.out_time_s, 0.0 if p.done else p.speed or 0.0
            out_time = min(total, sum(done_s))
            await emit({"type": "progress", "stage": "render", "fraction": round(out_time / total, 4),
                        "out_time_s": out_time, "total_s": total, "speed": sum(speeds) or p.speed})
        return report

    if len(parts) == 1:
        await ffmpeg(compiler.compile_render(tl, media, "out.mp4", loudness=loudness, captions=bool(subtitles)), progress(0))
        return work / "out.mp4"

    names = [f"part{i}.mp4" for i in range(len(parts))]
    (work / "parts.txt").write_text("".join(f"file {name}\n" for name in names), encoding="utf-8", newline="\n")
    await _together(PROCESSES, [
        ffmpeg(compiler.compile_sound(tl, media, "sound.mp4", loudness=loudness)),
        *[ffmpeg(compiler.compile_part(tl, media, part, name, captions=bool(subtitles), threads=PART_THREADS), progress(i))
          for i, (part, name) in enumerate(zip(parts, names))]])
    await ffmpeg(compiler.compile_join(tl, "parts.txt", "sound.mp4", "out.mp4"))
    return work / "out.mp4"


async def _together(limit: int, jobs: list[Coroutine]) -> None:
    """Run at most `limit` jobs at a time. When one fails or this is cancelled, stop the others and wait for their end."""
    gate = asyncio.Semaphore(limit)

    async def one(job: Coroutine) -> None:
        try:
            async with gate:
                await job
        finally:
            job.close()  # a job that never got its turn

    tasks = [asyncio.create_task(one(job)) for job in jobs]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.cancelling():  # a second cancel would interrupt run_ffmpeg while it waits for FFmpeg to end
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def render_job(payload: dict, work: str, emit: Emit) -> str:
    """The render function for the worker loop. Payload: {"timeline": {...}, "asset_root": "..."}."""
    tl = Timeline.model_validate(payload["timeline"])
    return str(await render_timeline(tl, Path(payload["asset_root"]), Path(work), emit))


def parse_loudness(stderr: str) -> dict[str, str]:
    """The JSON block that loudnorm prints when it ends."""
    return json.loads(stderr[stderr.rindex("{"):stderr.rindex("}") + 1])


# --------------------------------------------------------------------------- checks before rendering


def find_media(tl: Timeline, asset_root: Path) -> tuple[MediaMap, list[str]]:
    """Resolve and probe every file the timeline names. Returns the files and warnings."""
    root = asset_root.resolve()
    media: MediaMap = {}
    warnings = []
    for s in tl.scenes:
        if s.type == "image":
            media[s.src] = Media(_locate(root, s.src))
        elif s.type == "video":
            media[s.src] = m = _probe(_locate(root, s.src), "video")
            if m.duration is not None and s.trim_in >= m.duration:
                raise RenderError(f"scene '{s.id}': trim_in is past the end of {s.src} ({m.duration:g} s)")
    for a in tl.audio_tracks:
        try:
            media[a.src] = _probe(_locate(root, a.src), "audio")
        except RenderError as e:
            if a.required:
                raise
            media[a.src] = None
            warnings.append(f"audio track '{a.id}' replaced by silence: {e}")
    return media, warnings


def _locate(root: Path, src: str) -> Path:
    path = (root / src).resolve()
    if not path.is_relative_to(root):  # the validator rejects '..', but not a symbolic link
        raise RenderError(f"{src} leads outside the asset folder")
    if not path.is_file():
        raise RenderError(f"{src} not found in {root}")
    return path


def _probe(path: Path, kind: str) -> Media:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-format_whitelist", compiler.MEDIA_FORMATS, "-select_streams", f"{kind[0]}:0",
         "-show_entries", "stream=codec_type:format=duration", "-of", "json", str(path)],
        capture_output=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=60)
    if r.returncode != 0:
        raise RenderError(f"{path.name} cannot be read as {kind}: {r.stderr.strip()[-300:]}")
    info = json.loads(r.stdout)
    if not info.get("streams"):
        raise RenderError(f"{path.name} has no {kind} stream")
    duration = info.get("format", {}).get("duration")
    return Media(path, float(duration) if duration else None)


def font_warnings(families: set[str]) -> list[str]:
    """libass quietly uses another font when one is missing, so say it here."""
    if not families:
        return []
    if not shutil.which("fc-list"):
        return [f"cannot check that these fonts are installed: {', '.join(sorted(families))}"]
    out = subprocess.run(["fc-list", ":", "family"], capture_output=True, encoding="utf-8", timeout=60).stdout
    installed = {name.strip().lower() for line in out.splitlines() for name in line.split(",")}
    return [f"font '{f}' is not installed, another one is used" for f in sorted(families) if f.lower() not in installed]
