"""Command line: `clipforge validate`, `clipforge render` and `clipforge schema`."""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from pydantic import ValidationError

from clipforge.compiler import RenderError
from clipforge.ffmpeg.runner import FFmpegError
from clipforge.publish import publish
from clipforge.render import render_timeline
from clipforge.timeline.models import Timeline, json_schema


def _files(paths: list[Path]) -> list[Path]:
    """A directory stands for its *.json files, because Windows shells do not expand wildcards."""
    out: list[Path] = []
    for p in paths:
        out += sorted(p.glob("*.json")) if p.is_dir() else [p]
    return out


def _load(path: Path) -> Timeline | None:
    try:
        return Timeline.model_validate_json(path.read_bytes())
    except OSError as e:
        print(f"error  {path}: {e.strerror}")
    except ValidationError as e:
        print(f"error  {path}")
        for err in e.errors():
            where = ".".join(map(str, err["loc"])) or "timeline"
            print(f"         {where}: {err['msg']}")
    return None


def validate(paths: list[Path]) -> int:
    files = _files(paths)
    if not files:
        print("error: no .json files found", file=sys.stderr)
        return 1
    failed = 0
    for path in files:
        tl = _load(path)
        if tl is None:
            failed += 1
        else:
            total, fps = tl.total_duration(), tl.canvas.fps
            print(f"ok     {path}: {len(tl.scenes)} scenes, {total:.3f} s, {round(total * fps)} frames at {fps} fps")
    return 1 if failed else 0


def render(path: Path, output: Path, assets: Path | None) -> int:
    tl = _load(path)
    if tl is None:
        return 1
    if not output.absolute().parent.is_dir():
        print(f"error: folder {output.absolute().parent} does not exist", file=sys.stderr)
        return 1

    async def show(event: dict) -> None:
        if event["type"] == "warning":
            print(f"warning: {event['message']}", file=sys.stderr)
        elif event["type"] == "progress" and sys.stderr.isatty():
            print(f"\r{event['fraction']:4.0%}", end="", file=sys.stderr, flush=True)

    with tempfile.TemporaryDirectory(prefix="clipforge-") as work:
        try:
            # No time limit: a person can stop this with Ctrl+C. The stall watchdog still applies.
            done = asyncio.run(render_timeline(tl, assets or path.absolute().parent, Path(work), show, math.inf))
            if output.is_dir():
                output /= done.name
            publish(done, output, str(os.getpid()))
        except (RenderError, FFmpegError, OSError, subprocess.SubprocessError) as e:
            print(f"\nerror: {e}", file=sys.stderr)
            return 1
        except KeyboardInterrupt:
            print("\nstopped", file=sys.stderr)
            return 130
    total, fps = tl.total_duration(), tl.canvas.fps
    print(f"{output}: {tl.canvas.width}x{tl.canvas.height}, {total:.3f} s at {fps} fps")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="clipforge")
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("validate", help="check timeline files and print their computed length")
    p.add_argument("paths", nargs="+", type=Path, help="timeline .json files, or directories of them")
    p = sub.add_parser("render", help="render a timeline to an MP4 file (needs FFmpeg)")
    p.add_argument("timeline", type=Path)
    p.add_argument("-o", "--output", type=Path, required=True)
    p.add_argument("--assets", type=Path, metavar="DIR",
                   help="folder that asset paths are relative to (default: the folder of the timeline)")
    p = sub.add_parser("schema", help="write the JSON Schema generated from the models")
    p.add_argument("path", type=Path)
    args = ap.parse_args(argv)
    if args.command == "validate":
        return validate(args.paths)
    if args.command == "render":
        return render(args.timeline, args.output, args.assets)
    text = json.dumps(json_schema(), indent=2, ensure_ascii=False) + "\n"
    args.path.write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
