"""Command line: `clipforge validate PATH...` and `clipforge schema PATH`."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from clipforge.timeline.models import Timeline, json_schema


def _files(paths: list[Path]) -> list[Path]:
    """A directory stands for its *.json files, because Windows shells do not expand wildcards."""
    out: list[Path] = []
    for p in paths:
        out += sorted(p.glob("*.json")) if p.is_dir() else [p]
    return out


def validate(paths: list[Path]) -> int:
    files = _files(paths)
    if not files:
        print("error: no .json files found", file=sys.stderr)
        return 1
    failed = 0
    for path in files:
        try:
            tl = Timeline.model_validate_json(path.read_bytes())
        except OSError as e:
            failed += 1
            print(f"error  {path}: {e.strerror}")
        except ValidationError as e:
            failed += 1
            print(f"error  {path}")
            for err in e.errors():
                where = ".".join(map(str, err["loc"])) or "timeline"
                print(f"         {where}: {err['msg']}")
        else:
            total, fps = tl.total_duration(), tl.canvas.fps
            print(f"ok     {path}: {len(tl.scenes)} scenes, {total:.3f} s, {round(total * fps)} frames at {fps} fps")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="clipforge")
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("validate", help="check timeline files and print their computed length")
    p.add_argument("paths", nargs="+", type=Path, help="timeline .json files, or directories of them")
    p = sub.add_parser("schema", help="write the JSON Schema generated from the models")
    p.add_argument("path", type=Path)
    args = ap.parse_args(argv)
    if args.command == "validate":
        return validate(args.paths)
    text = json.dumps(json_schema(), indent=2, ensure_ascii=False) + "\n"
    args.path.write_text(text, encoding="utf-8", newline="\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
