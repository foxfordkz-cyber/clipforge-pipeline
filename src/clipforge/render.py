"""Render a timeline: check the assets, then run FFmpeg (sound measurement, then the video)."""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Awaitable, Callable

from clipforge import captions, compiler
from clipforge.compiler import Media, MediaMap, RenderError
from clipforge.ffmpeg.runner import render_timeout, run_ffmpeg
from clipforge.timeline.models import Timeline

Emit = Callable[[dict], Awaitable[None]]

# A longer video is rendered in parts of about this length, one after another, which bounds the memory (compiler.split).
# BENCHMARK_PLAN.md compares lengths.
PART_SECONDS = 15.0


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
    if any(media[compiler.sound_of(a.src)] for a in tl.audio_tracks):
        loudness = compiler.loudnorm(tl)
        if tl.export_preset.loudness.two_pass:
            await emit({"type": "stage", "stage": "loudness_measure"})
            done = await ffmpeg(compiler.compile_measure(tl, media))
            measured = parse_loudness(done.stderr_tail)
            silent = float(measured["input_i"]) < -70  # also true for "-inf"
            loudness = "" if silent else compiler.loudnorm(tl, measured)

    await emit({"type": "stage", "stage": "render"})
    parts, done_s = compiler.split(tl, part_seconds), 0.0

    async def progress(p, _):
        out_time = min(total, done_s + p.out_time_s)
        await emit({"type": "progress", "stage": "render", "fraction": round(out_time / total, 4),
                    "out_time_s": out_time, "total_s": total, "speed": p.speed})

    if len(parts) == 1:
        await ffmpeg(compiler.compile_render(tl, media, "out.mp4", loudness=loudness, captions=bool(subtitles)), progress)
        await asyncio.to_thread(_check_frames, work / "out.mp4", *parts[0])
        return work / "out.mp4"

    names, buffer = [f"part{i}.mp4" for i in range(len(parts))], compiler.BUFFER_START
    for (start, end), name in zip(parts, names):
        await ffmpeg(compiler.compile_part(tl, media, (start, end), name, captions=bool(subtitles), buffer=buffer), progress)
        await asyncio.to_thread(_check_frames, work / name, start, end)
        if tl.export_preset.max_bitrate_kbps:
            buffer = compiler.buffer_after(tl, await asyncio.to_thread(_frame_sizes, work / name), buffer)
        done_s = end / tl.canvas.fps
    (work / "parts.txt").write_text("".join(f"file {name}\n" for name in names), encoding="utf-8", newline="\n")
    await ffmpeg(compiler.compile_join(tl, media, "parts.txt", "out.mp4", loudness=loudness))
    await asyncio.to_thread(_check_frames, work / "out.mp4", 0, parts[-1][1])
    return work / "out.mp4"


def _check_frames(video: Path, start: int, end: int) -> None:
    """FFmpeg also ends without an error when a scene gave it too few pictures. Everything after it would be early.

    The file is asked, because FFmpeg 6.1 reports 0 frames for a run that copies them.
    """
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=nb_frames", "-of", "json",
                          str(video)], capture_output=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                         timeout=60).stdout
    streams = json.loads(out or "{}").get("streams")  # none when not a single frame was written
    written = int(streams[0].get("nb_frames", 0)) if streams else 0
    if written != end - start:
        raise RenderError(f"FFmpeg wrote {written} of {end - start} frames, from frame {start} on. "
                          "A clip there may have fewer pictures than its file says: check its length and trim_in")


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
            media[compiler.sound_of(a.src)] = _probe(_locate(root, a.src), "audio")
        except RenderError as e:
            if a.required:
                raise
            media[compiler.sound_of(a.src)] = None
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
         "-show_entries", "stream=codec_type,duration:format=duration", "-of", "json", str(path)],
        capture_output=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, timeout=60)
    if r.returncode != 0:
        raise RenderError(f"{path.name} cannot be read as {kind}: {r.stderr.strip()[-300:]}")
    info = json.loads(r.stdout)
    if not info.get("streams"):
        raise RenderError(f"{path.name} has no {kind} stream")
    # The file is as long as its longest stream, so ask the stream first. Some formats (.mkv) say it only for the file.
    duration = info["streams"][0].get("duration") or info.get("format", {}).get("duration")
    return Media(path, float(duration) if duration else None)


def _frame_sizes(video: Path) -> list[int]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=size", "-of", "json",
                          str(video)], check=True, capture_output=True, encoding="utf-8", stdin=subprocess.DEVNULL,
                         timeout=60).stdout
    return [int(packet["size"]) for packet in json.loads(out)["packets"]]


def font_warnings(families: set[str]) -> list[str]:
    """libass quietly uses another font when one is missing, so say it here."""
    if not families:
        return []
    if not shutil.which("fc-list"):
        return [f"cannot check that these fonts are installed: {', '.join(sorted(families))}"]
    out = subprocess.run(["fc-list", ":", "family"], capture_output=True, encoding="utf-8", timeout=60).stdout
    installed = {name.strip().lower() for line in out.splitlines() for name in line.split(",")}
    return [f"font '{f}' is not installed, another one is used" for f in sorted(families) if f.lower() not in installed]
