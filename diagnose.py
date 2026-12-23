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


def run(name, doc, change=lambda args: args, show=False, keep=None):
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
    if keep:
        out.rename(keep)
    out.unlink(missing_ok=True)
    return wall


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



def null(change=lambda args: args):
    """Filters only: no x264."""
    def f(args):
        args = change(args)
        return [*args[:args.index("-map_metadata")], "-c:v", "wrapped_avframe", "-c:a", "pcm_s16le", "-t", "6", "-f", "null", "-"]
    return f


def crf1(change=lambda args: args):
    def f(args):
        args = drop("-bufsize")(drop("-maxrate")(change(args)))
        args[args.index("-crf") + 1] = "1"
        args[args.index("-preset") + 1] = "ultrafast"
        args[args.index("-level:v") + 1] = "5.1"
        return args
    return f


def decoded_md5(path, stream):
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-map", f"0:{stream}", "-f", "md5", "-"], capture_output=True, text=True)
    return r.stdout.strip()


def compare(a, b, what):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", a, "-i", b, "-lavfi", what, "-an", "-f", "null", "-"],
                       capture_output=True, text=True)
    return [line for line in r.stderr.splitlines() if "Parsed_" in line and ("SSIM" in line or "PSNR" in line)][-1][30:]


print(re.search(r"model name.*", Path("/proc/cpuinfo").read_text())[0])
title, clip, pan, end = (scenes([i], 6) for i in ("title", "clip", "pan", "end"))
no_vignette = title | {"scenes": [{k: v for k, v in title["scenes"][0].items() if k != "fx"}]}
BG = "scale=1080:1920:force_original_aspect_ratio=increase:flags=bilinear,crop=1080:1920,gblur=sigma=40,eq=brightness=-0.08"
SMALL = ("scale=270:480:force_original_aspect_ratio=increase:flags=bilinear,crop=270:480,gblur=sigma=10,eq=brightness=-0.08,"
         "scale=1080:1920:flags=bicubic")
CROP = "crop=w='min(iw,ih*9/16)':h='min(ih,iw*16/9)',scale=1080:1920:flags=bilinear,gblur=sigma=40,eq=brightness=-0.08"
TAIL = "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"
early = edit("vignette=angle=0.7,", f"{TAIL},vignette=angle=0.7,")
for _ in range(3):
    print("-- filters only")
    run("picture", title, null())
    run("picture, supersample 2", title | {"scenes": [title["scenes"][0] | {"motion": demo["scenes"][0]["motion"] | {"supersample": 2}}]}, null())
    run("picture without vignette", no_vignette, null())
    run("picture, vignette on yuv420p", title, null(early))
    run("pan", pan, null())
    run("clip", clip, null())
    run("clip, crop before scale", clip, null(edit(BG, CROP)))
    run("clip, blur at a quarter of the size", clip, null(edit(BG, SMALL)))
    run("clip, cover", clip | {"scenes": [clip["scenes"][0] | {"fit": "cover"}]}, null())
    run("colour", end, null())
    print("-- with x264")
    run("picture", title)
    run("picture without vignette", no_vignette)
    run("picture, vignette on yuv420p", title, early)
    run("clip", clip)
    run("clip, blur at a quarter of the size", clip, edit(BG, SMALL))
print("-- same picture?")
run("clip", clip, crf1(), keep="/tmp/a.mp4")
run("clip, small blur", clip, crf1(edit(BG, SMALL)), keep="/tmp/b.mp4")
print(compare("/tmp/a.mp4", "/tmp/b.mp4", "ssim"), "|", compare("/tmp/a.mp4", "/tmp/b.mp4", "psnr"))
run("picture", title, crf1(), keep="/tmp/a.mp4")
run("picture, early", title, crf1(early), keep="/tmp/b.mp4")
print(compare("/tmp/a.mp4", "/tmp/b.mp4", "ssim"), "|", compare("/tmp/a.mp4", "/tmp/b.mp4", "psnr"))
run("picture again", title, crf1(), keep="/tmp/b.mp4")
print(compare("/tmp/a.mp4", "/tmp/b.mp4", "ssim"), "|", compare("/tmp/a.mp4", "/tmp/b.mp4", "psnr"))
print("-- what differs between two runs")
for name, doc in (("demo", demo | {"subtitles": None}), ("picture", title), ("clip", clip), ("pan", pan), ("colour", end)):
    for _ in range(2):
        run(name, doc, crf1(), keep="/tmp/c.mp4")
        print("    video", decoded_md5("/tmp/c.mp4", "v"), " audio", decoded_md5("/tmp/c.mp4", "a"))
