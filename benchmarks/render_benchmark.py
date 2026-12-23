"""Measure `clipforge render` with generated media: time, memory and file size. Linux only.

    python benchmarks/render_benchmark.py                          # every case, 5 times each
    python benchmarks/render_benchmark.py --cases demo --runs 1    # a quick look

Writes results.json (every single run) and results.md (medians) to bench-results/.
BENCHMARK_PLAN.md explains the numbers.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import runpy
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from statistics import median

from clipforge.compiler import compile_measure
from clipforge.render import find_media
from clipforge.timeline.models import Timeline

DEMO = Path(__file__).resolve().parent.parent / "examples" / "demo"
MIB = 2**20


# --------------------------------------------------------------------------- what is rendered


def stretched(demo: dict, seconds: int, cycles: int) -> dict:
    """The demo's scenes, transitions, captions and sound repeated `cycles` times, exactly `seconds` long."""
    doc = copy.deepcopy(demo)
    doc["project"] = {"id": f"bench-{seconds}s", "title": f"benchmark, {seconds} s"}
    fps, kinds = demo["canvas"]["fps"], {t["from_scene"]: t for t in demo["transitions"]}
    joint = {"type": "fade", "duration": 0.5}  # from the last scene of a cycle to the first one of the next
    doc["scenes"] = [s | {"id": f"{s['id']}-{c}"} for c in range(cycles) for s in demo["scenes"]]
    names = [s["id"] for s in doc["scenes"]]
    doc["transitions"] = [kinds.get(name.rsplit("-", 1)[0], joint) | {"from_scene": name, "to_scene": after}
                          for name, after in pairwise(names)]

    # Whole frames, so the length is exact. The last scene takes the rounding.
    wanted = seconds * fps + sum(round(t["duration"] * fps) for t in doc["transitions"])
    plain = [s["duration"] for s in doc["scenes"]]
    frames = [round(d * wanted / sum(plain)) for d in plain]
    frames[-1] += wanted - sum(frames)
    for scene, n in zip(doc["scenes"], frames, strict=True):
        scene["duration"] = n / fps

    def later(item: dict, shift: float) -> dict:
        return item | {"start": round(item["start"] + shift, 3), "end": round(item["end"] + shift, 3)}

    doc["subtitles"]["segments"] = [
        later(s, shift) | {"words": [later(w, shift) for w in s["words"]]}
        for c in range(cycles) for shift in [c * seconds / cycles] for s in demo["subtitles"]["segments"]]
    for track in doc["audio_tracks"]:
        track["loop"] = True
    return doc


def one_scene(demo: dict, scene_id: str, **changes) -> dict:
    """10 seconds of one of the demo's scenes, without captions, to see what this kind of scene costs."""
    scene = next(s for s in demo["scenes"] if s["id"] == scene_id)
    return demo | {"scenes": [scene | {"duration": 10, "callouts": []} | changes], "transitions": [], "subtitles": None}


def preset(doc: dict, **changes) -> dict:
    return doc | {"export_preset": doc["export_preset"] | changes}


def timelines() -> dict[str, dict]:
    demo = json.loads((DEMO / "timeline.json").read_text(encoding="utf-8"))
    half_minute = stretched(demo, 30, 2)
    return {
        "demo": demo,
        "15 s": stretched(demo, 15, 1),
        "30 s": half_minute,
        "60 s": stretched(demo, 60, 4),
        "30 s, veryfast": preset(half_minute, preset="veryfast"),
        "picture": one_scene(demo, "title"),
        "picture, supersample 2": one_scene(demo, "title", motion=demo["scenes"][0]["motion"] | {"supersample": 2}),
        "clip": one_scene(demo, "clip"),
        "colour": one_scene(demo, "end"),
    }


# --------------------------------------------------------------------------- one run


def ffmpeg_memory(root: int) -> int:
    """KiB of resident memory of all FFmpeg processes below `root`, added up."""
    parents, sizes = {}, {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            pid, name, rest = re.fullmatch(r"(\d+) \((.*)\) (.*)", stat.read_text().strip(), re.DOTALL).groups()
        except OSError:  # ended in the meantime
            continue
        parents[int(pid)] = int(rest.split()[1])
        if name == "ffmpeg":
            sizes[int(pid)] = int(rest.split()[21]) * os.sysconf("SC_PAGE_SIZE") // 1024

    def below(pid: int) -> bool:
        while pid > 1 and pid != root:
            pid = parents.get(pid, 0)
        return pid == root

    return sum(size for pid, size in sizes.items() if below(pid))


def render(timeline: Path, out: Path, source: Path | None = None, assets: Path = DEMO) -> dict:
    """Run the command as a user would, with the clipforge in `source` or the installed one.

    FFmpeg can run as several processes at once, so their memory is added up ten times a second. wait4() knows the
    exact peak, but only of the largest single process; it is used when it is higher than all samples.
    """
    command = [sys.executable, "-m", "clipforge.cli", "render", str(timeline), "-o", str(out), "--assets", str(assets)]
    env = os.environ | ({"PYTHONPATH": str(source)} if source else {})
    start = time.perf_counter()
    process = subprocess.Popen(command, stdout=subprocess.DEVNULL, env=env)
    peak, ended = 0, threading.Event()

    def watch() -> None:
        nonlocal peak
        while not ended.wait(0.1):
            peak = max(peak, ffmpeg_memory(process.pid))

    watcher = threading.Thread(target=watch)
    watcher.start()
    _, status, used = os.wait4(process.pid, 0)
    wall = time.perf_counter() - start
    ended.set()
    watcher.join()
    process.returncode = os.waitstatus_to_exitcode(status)
    if process.returncode:
        sys.exit(f"{timeline.name}: clipforge render failed")
    return {"wall_s": round(wall, 3), "cpu_s": round(used.ru_utime + used.ru_stime, 2),
            "peak_mib": round(max(peak, used.ru_maxrss) / 1024, 1), "bytes": out.stat().st_size}


def loudness_pass(tl: Timeline) -> float:
    """Seconds that the first FFmpeg run takes, which only measures the sound. render() includes it."""
    command = ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", *compile_measure(tl, find_media(tl, DEMO)[0])]
    start = time.perf_counter()
    subprocess.run(command, check=True, capture_output=True)
    return round(time.perf_counter() - start, 3)


def frame_count(video: Path) -> int:
    return int(output("ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "stream=nb_frames",
                      "-of", "csv=p=0", str(video)))


def ssim(video: Path, reference: Path) -> float:
    report = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(video), "-i", str(reference), "-lavfi", "ssim",
                             "-an", "-f", "null", "-"], check=True, capture_output=True, text=True).stderr
    return float(re.findall(r"SSIM .*All:([\d.]+)", report)[-1])


def output(*command: str) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


# --------------------------------------------------------------------------- results


def environment() -> dict:
    cpu = re.search(r"model name\s*: (.+)", Path("/proc/cpuinfo").read_text())
    memory = re.search(r"MemTotal:\s*(\d+)", Path("/proc/meminfo").read_text())
    env = os.environ
    return {
        "date": datetime.now(UTC).strftime("%Y-%m-%d"),
        "commit": output("git", "-C", str(DEMO), "describe", "--always", "--dirty", "--abbrev=40", "--exclude=*"),
        "runner": f"GitHub-hosted {env['ImageOS']}, image {env['ImageVersion']}" if "ImageOS" in env else "own machine",
        "cpu": cpu[1] if cpu else "unknown",
        "cpus": os.cpu_count(),
        "memory_gib": round(int(memory[1]) / MIB, 1) if memory else None,
        "ffmpeg": output("ffmpeg", "-version").split()[2],
        "run": f"{env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}"
               if "GITHUB_RUN_ID" in env else None,
    }


def spread(values: list[float], digits: int) -> str:
    """Median, then the lowest and the highest value."""
    return f"{median(values):.{digits}f} ({min(values):.{digits}f}–{max(values):.{digits}f})"


def headline(env: dict) -> str:
    return (f"{env['date']}, commit `{env['commit'][:7]}`, {env['runner']}, {env['cpus']} × {env['cpu']}, "
            f"{env['memory_gib']} GiB RAM, FFmpeg {env['ffmpeg']}" + (f", [run]({env['run']})" if env["run"] else "") + ".")


def markdown(results: dict) -> str:
    cases = results["cases"]
    lines = [
        f"{headline(results['environment'])} Median of {len(next(iter(cases.values()))['runs'])} runs, with the lowest and the highest in brackets.",
        "",
        "| Case | Video, s | Scenes | Render time, s | Speed | Loudness pass, s | CPU cores used | Peak memory, MiB | File, MB |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name, case in cases.items():
        runs = case["runs"]
        wall = [r["wall_s"] for r in runs]
        lines.append(" | ".join([
            f"| {name}", f"{case['seconds']:g}", str(case["scenes"]), spread(wall, 1),
            f"{case['seconds'] / median(wall):.2f}×", spread(case["loudness_pass_s"], 2),
            f"{median([r['cpu_s'] / r['wall_s'] for r in runs]):.1f}", spread([r["peak_mib"] for r in runs], 0),
            f"{median([r['bytes'] for r in runs]) / 1e6:.2f} |"]))
    if results["ssim"]:
        lines += ["", "| x264 preset, same 30 s video | Render time, s | File, MB | SSIM against a near-lossless render (1 = identical) |", "|---|---|---|---|"]
        for name, value in results["ssim"].items():
            runs = cases[name]["runs"]
            lines.append(f"| `{cases[name]['preset']}` | {spread([r['wall_s'] for r in runs], 1)} | "
                         f"{median([r['bytes'] for r in runs]) / 1e6:.2f} | {value:.4f} |")
    return "\n".join(lines) + "\n"


def main() -> None:
    docs = timelines()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--output", type=Path, default=Path("bench-results"), metavar="DIR")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--cases", nargs="+", choices=docs, default=list(docs), metavar="CASE", help=", ".join(docs))
    args = ap.parse_args()
    if sys.platform != "linux":
        sys.exit("this benchmark reads /proc and Linux memory counters")

    runpy.run_path(str(DEMO / "make_demo.py"))["make_assets"]()
    work = args.output / "work"
    work.mkdir(parents=True, exist_ok=True)
    env, files, parsed = environment(), {}, {}
    cases: dict[str, dict] = {}
    for i, name in enumerate(args.cases):
        tl = parsed[name] = Timeline.model_validate(docs[name])
        files[name] = work / f"case{i}.json"
        files[name].write_text(json.dumps(docs[name]), encoding="utf-8")
        cases[name] = {"seconds": round(tl.total_duration(), 3), "scenes": len(tl.scenes),
                       "preset": tl.export_preset.preset, "runs": [], "loudness_pass_s": []}

    print("warm-up, not counted")
    render(files[args.cases[0]], work / "warmup.mp4")
    for number in range(1, args.runs + 1):  # case after case, so a slow minute of the machine does not hit one case only
        for name, case in cases.items():
            out, tl = files[name].with_suffix(".mp4"), parsed[name]
            run = render(files[name], out)
            if frame_count(out) != round(tl.total_duration() * tl.canvas.fps):
                sys.exit(f"{name}: wrong number of frames, so its time means nothing")
            case["runs"].append(run)
            case["loudness_pass_s"].append(loudness_pass(tl))
            print(f"{number}/{args.runs} {name}: {run}", flush=True)

    quality = {}
    if {"30 s", "30 s, veryfast"} <= cases.keys():
        reference = work / "reference.json"
        reference.write_text(json.dumps(preset(docs["30 s"], preset="ultrafast", crf=1, max_bitrate_kbps=None, level="5.1")),
                             encoding="utf-8")
        render(reference, reference.with_suffix(".mp4"))
        quality = {name: ssim(files[name].with_suffix(".mp4"), reference.with_suffix(".mp4"))
                   for name in ("30 s", "30 s, veryfast")}

    results = {"environment": env, "cases": cases, "ssim": quality}
    (args.output / "results.json").write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (args.output / "results.md").write_text(markdown(results), encoding="utf-8")
    print(markdown(results))


if __name__ == "__main__":
    main()
