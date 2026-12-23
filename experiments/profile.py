"""Temporary: where do the time and the memory of a render go? Removed before review.

    python experiments/profile.py time | stages | memory | formats
"""
import copy
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from statistics import median

from clipforge.compiler import compile_render
from clipforge.render import find_media
from clipforge.timeline.models import Timeline

sys.path.insert(0, "benchmarks")
from render_benchmark import timelines  # noqa: E402

DEMO = Path("examples/demo").resolve()
CASES = timelines()
DEMO_DOC = CASES["demo"]
SECONDS = 5
FIT = "crop=4320:7680,setsar=1"
LANCZOS = "force_original_aspect_ratio=increase:flags=lanczos"
TAIL = "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"


def scenes(ids, seconds=SECONDS, **changes):
    by = {s["id"]: s for s in DEMO_DOC["scenes"]}
    return DEMO_DOC | {"scenes": [copy.deepcopy(by[i]) | {"id": f"{i}{n}", "duration": seconds, "callouts": []} | changes
                                  for n, i in enumerate(ids)], "transitions": [], "subtitles": None, "audio_tracks": []}


def edit(*pairs):
    def change(graph):
        for old, new in pairs:
            assert old in graph, (old, graph)
            graph = graph.replace(old, new)
        return graph
    return change


# the still picture becomes yuv420p BT.709 once, before zoompan
STILL = edit((LANCZOS, f"{LANCZOS}:out_color_matrix=bt709:out_range=tv"), (FIT, f"{FIT},format=yuv420p"))
STILL_444 = edit((FIT, f"{FIT},format=yuv444p"))


def command(doc, change=None, filters_only=False, out="/tmp/out.mp4", log="error"):
    tl = Timeline.model_validate(doc)
    args = compile_render(tl, find_media(tl, DEMO)[0], out)
    if change:
        i = args.index("-filter_complex") + 1
        args[i] = change(args[i])
    if filters_only:
        args = [*args[:args.index("-map_metadata")], "-c:v", "wrapped_avframe", "-c:a", "pcm_s16le", "-f", "null", "-"]
    return ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-v", log, *args]


def run(cmd, watch=None):
    start = time.perf_counter()
    p = subprocess.Popen(cmd)
    if watch is not None:
        while Path(f"/proc/{p.pid}/status").exists():
            m = re.search(r"VmRSS:\s+(\d+)", Path(f"/proc/{p.pid}/status").read_text())
            if not m:
                break
            watch.append((round(time.perf_counter() - start, 1), int(m[1]) // 1024))
            time.sleep(0.25)
    _, status, u = os.wait4(p.pid, 0)
    p.returncode = os.waitstatus_to_exitcode(status)
    assert p.returncode == 0, cmd
    return time.perf_counter() - start, u.ru_utime + u.ru_stime, u.ru_maxrss / 1024


def table(commands, runs=3):
    results = {name: [] for name in commands}
    for _ in range(runs):
        for name, cmd in commands.items():
            results[name].append(run(cmd))
    for name, r in results.items():
        wall = [x[0] for x in r]
        print(f"{name:52} wall {median(wall):6.2f} ({min(wall):.2f}-{max(wall):.2f})  cpu {median(x[1] for x in r):6.1f}"
              f"  peak {median(x[2] for x in r):5.0f} MiB", flush=True)


def time_part():
    """Every variant with the filters alone, then with x264."""
    title, pan = scenes(["title"]), scenes(["pan"])
    variants = {"title (vignette)": (title, None), "title, still 420": (title, STILL),
                "pan (no effects)": (pan, None), "pan, still 444": (pan, STILL_444), "pan, still 420": (pan, STILL),
                "clip": (scenes(["clip"]), None), "colour": (scenes(["end"]), None)}
    for only in (False,):
        print("-- with x264")
        table({n: command(d, c, only, f"/tmp/{i}.mp4") for i, (n, (d, c)) in enumerate(variants.items())})
    print("-- x264 alone, from raw frames")
    raw = {}
    for name, scene in (("title", title), ("pan", pan), ("clip", scenes(["clip"]))):
        cmd = command(scene, out=f"/tmp/{name}.yuv")
        i = cmd.index("-map_metadata")
        subprocess.run([*cmd[:cmd.index("[aout]") - 1], "-f", "rawvideo", f"/tmp/{name}.yuv",
                        "-map", "[aout]", "-f", "null", "-"], check=True)
        encode = cmd[i + 4:cmd.index("-c:a")]
        raw[f"x264 {name}"] = ["ffmpeg", "-v", "error", "-nostdin", "-y", "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", "1080x1920",
                               "-r", "30", "-i", f"/tmp/{name}.yuv", *encode, "-f", "mp4", "/tmp/raw.mp4"]
    table(raw)


def stages():
    """One filter more at a time, without an encoder. The difference between two lines is the cost of that filter."""
    image = str(DEMO / "assets/fractal.png")
    graph = compile_render(tl := Timeline.model_validate(scenes(["title"])), find_media(tl, DEMO)[0], "x")
    graph = graph[graph.index("-filter_complex") + 1].split(";\n")[0]
    zoompan = re.search(r"zoompan=.*?fps=30", graph)[0]
    vignette = "vignette=angle=0.7"
    up = f"scale=4320:7680:{LANCZOS}"
    up709 = f"{up}:out_color_matrix=bt709:out_range=tv"

    def cmd(chain):
        return ["ffmpeg", "-v", "error", "-nostdin", "-i", image, "-filter_complex", f"[0:v]{chain}[v]", "-map", "[v]",
                "-c:v", "wrapped_avframe", "-f", "null", "-"]
    chains = {
        "444: upscale": f"{up},{FIT},format=yuv444p",
        "444: + zoompan": f"{up},{FIT},format=yuv444p,{zoompan}",
        "444: + vignette": f"{up},{FIT},format=yuv444p,{zoompan},{vignette}",
        "444: + to yuv420p bt709 (as now)": f"{up},{FIT},format=yuv444p,{zoompan},{vignette},{TAIL}",
        "420: upscale": f"{up709},{FIT},format=yuv420p",
        "420: + zoompan": f"{up709},{FIT},format=yuv420p,{zoompan}",
        "420: + vignette": f"{up709},{FIT},format=yuv420p,{zoompan},{vignette}",
        "420: + to yuv420p bt709": f"{up709},{FIT},format=yuv420p,{zoompan},{vignette},{TAIL}",
        "gbrp: + zoompan": f"{up},{FIT},format=gbrp,{zoompan}",
        "rgb24: + zoompan": f"{up},{FIT},format=rgb24,{zoompan}",
        "gbrp: + zoompan + to yuv420p bt709": f"{up},{FIT},format=gbrp,{zoompan},{TAIL}",
    }
    table({n: cmd(c) for n, c in chains.items()})


def memory():
    """Resident memory over time, and what one more scene costs."""
    for name, change in (("30 s", None), ("30 s", STILL_444)):
        samples = []
        wall, cpu, peak = run(command(CASES[name] | {"subtitles": None}, None if change is None else STILL, True), samples)
        print(f"{name}{' still 420' if change else ''}, filters only: {wall:.1f} s, peak {peak:.0f} MiB;",
              " ".join(f"{t:.0f}s:{m}" for t, m in samples[::max(1, len(samples) // 24)]), flush=True)
    for kind in ("title", "clip", "end"):
        for n in (1, 4, 8):
            line = [f"{n} x {kind:5}"]
            for label, change in (("now", None), ("still 420", STILL if kind == "title" else None)):
                if label == "now" or change:
                    wall, cpu, peak = run(command(scenes([kind] * n, 1), change, True))
                    line.append(f"{label}: {peak:.0f} MiB, {wall:.1f} s")
            print("  ".join(line), flush=True)


def formats():
    """Which pixel format FFmpeg picks between the filters."""
    for name, scene in (("title", "title"), ("pan", "pan")):
        for label, change in (("now", None), ("still 420", STILL)):
            r = subprocess.run(command(scenes([scene], 0.2), change, True, log="verbose"), capture_output=True, text=True)
            print(f"-- {name}, {label}")
            print("\n".join(line[:200] for line in r.stderr.splitlines() if "Parsed_scale" in line and "->" in line), flush=True)
            r = subprocess.run(command(scenes([scene], 0.2), change, True, log="debug"), capture_output=True, text=True)
            print("\n".join(line[:200] for line in r.stderr.splitlines() if re.search(r"picking|zoompan.*fmt", line)), flush=True)


print(re.search(r"model name.*", Path("/proc/cpuinfo").read_text())[0], os.cpu_count())
print(subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout.splitlines()[0])
{"time": time_part, "stages": stages, "memory": memory, "formats": formats}[sys.argv[1]]()
