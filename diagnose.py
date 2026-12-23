"""Temporary: where does the memory of a picture scene go, and why do two runs differ? Removed before review."""
import copy
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

from clipforge.compiler import compile_render
from clipforge.render import find_media
from clipforge.timeline.models import Timeline

DEMO = Path("examples/demo").resolve()
demo = json.loads((DEMO / "timeline.json").read_text(encoding="utf-8"))
LANCZOS = "force_original_aspect_ratio=increase:flags=lanczos,crop=4320:7680"


def scenes(ids, seconds):
    by = {s["id"]: s for s in demo["scenes"]}
    return demo | {"scenes": [copy.deepcopy(by[i]) | {"id": f"{i}{n}", "duration": seconds, "callouts": []}
                              for n, i in enumerate(ids)], "transitions": [], "subtitles": None}


def run(name, doc, change=lambda args: args, show=False):
    tl = Timeline.model_validate(doc)
    args = change(compile_render(tl, find_media(tl, DEMO)[0], "/tmp/out.mp4"))
    with open("/tmp/log", "w+") as log:
        t = time.perf_counter()
        p = subprocess.Popen(["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-v", "verbose", *args], stderr=log)
        _, status, u = os.wait4(p.pid, 0)
        wall = time.perf_counter() - t
        log.seek(0)
        text = log.read()
    p.returncode = os.waitstatus_to_exitcode(status)
    out = Path("/tmp/out.mp4")
    digest = hashlib.md5(out.read_bytes()).hexdigest()[:8] if out.exists() else "-"
    print(f"{name:42} rc={p.returncode} wall={wall:6.2f} cpu={u.ru_utime + u.ru_stime:6.1f} rss={u.ru_maxrss / 1024:7.0f} MiB "
          f"size={out.stat().st_size if out.exists() else 0} md5={digest}", flush=True)
    if show or p.returncode:
        for line in text.splitlines():
            if re.search(r"fmt:|auto_|picking|rror|w:\d+ h:\d+", line):
                print("     ", line[:230])
    out.unlink(missing_ok=True)


def edit(old, new):
    def change(args):
        i = args.index("-filter_complex") + 1
        assert old in args[i], (old, args[i])
        return [*args[:i], args[i].replace(old, new), *args[i + 1:]]
    return change


def before(flag, *extra):
    return lambda args: [*extra, *args]


def drop(flag):
    return lambda args: [a for n, a in enumerate(args) if a != flag and args[n - 1] != flag]


one = scenes(["title"], 6)
run("picture", one, show=True)
for fmt in ("yuv444p", "yuv420p", "gbrp"):
    run(f"picture, {fmt} after the crop", one, edit(LANCZOS, f"{LANCZOS},format={fmt}"), show=fmt != "gbrp")
run("picture, format=yuv444p before the upscale", one, edit("[0:v]scale", "[0:v]format=yuv444p,scale"), show=True)
run("picture, one filter thread", one, before("", "-filter_complex_threads", "1"))
run("picture, supersample 2", scenes(["title"], 6) | {"scenes": [scenes(["title"], 6)["scenes"][0]
    | {"motion": demo["scenes"][0]["motion"] | {"supersample": 2}}]})
run("clip", scenes(["clip"], 6), show=True)
run("colour", scenes(["end"], 6))
for n in (4, 8):
    run(f"{n} pictures of 2 s", scenes(["title"] * n, 2))
    run(f"{n} pictures of 2 s, yuv444p", scenes(["title"] * n, 2), edit(LANCZOS, f"{LANCZOS},format=yuv444p"))
    run(f"{n} pictures of 2 s, one filter thread", scenes(["title"] * n, 2), before("", "-filter_complex_threads", "1"))
    run(f"{n} clips of 2 s", scenes(["clip"] * n, 2))
    run(f"{n} colours of 2 s", scenes(["end"] * n, 2))
print("\nsame input twice")
for name, change in [("demo", lambda a: a), ("demo without a bitrate limit", lambda a: drop("-bufsize")(drop("-maxrate")(a))),
                     ("demo, x264 with one thread", lambda a: [*a[:-3], "-threads", "1", *a[-3:]])]:
    for _ in range(3):
        run(name, demo | {"subtitles": None}, change)
