"""Compare two versions of clipforge on this machine: time, memory, and whether the viewer sees the same video. Linux only.

    git worktree add ../before main
    python benchmarks/compare_versions.py ../before                       # every case, 5 times each
    python benchmarks/compare_versions.py ../before --cases demo --runs 1    # a quick look

"Before" is the clipforge in the other folder, "after" the one in this folder. They take turns, so a slow minute of the
machine hits both. Writes compare.json (every single run) and compare.md to bench-results/.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import subprocess
import sys
from array import array
from pathlib import Path
from statistics import mean, median

from render_benchmark import DEMO, environment, headline, one_scene, output, preset, render, spread, timelines

from clipforge.timeline.models import Timeline

ROOT = Path(__file__).resolve().parent.parent
NEARLY_LOSSLESS = {"preset": "ultrafast", "crf": 1, "max_bitrate_kbps": None, "level": "5.1"}


def cases() -> dict[str, dict]:
    """The cases of the benchmark, and what else a picture scene can be."""
    docs = timelines()
    demo = docs["demo"]
    grade = {"grade": {"brightness": 0.03, "contrast": 1.15, "saturation": 1.3, "gamma": 0.95}}
    return docs | {
        "picture, graded": one_scene(demo, "title", fx=grade),
        "picture, contain": one_scene(demo, "title", fit="contain", src="assets/zoom.jpg"),
        "picture, blur_pad": one_scene(demo, "title", fit="blur_pad", src="assets/zoom.jpg"),
        "picture, not moving": one_scene(demo, "title", motion=None),
    } | {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in sorted((ROOT / "templates").glob("*.json"))}


def make_assets(docs: dict[str, dict], root: Path) -> dict[str, Path]:
    """Generated pictures, clips and sounds for the chosen cases. Returns the asset folder of each case."""
    import runpy
    runpy.run_path(str(DEMO / "make_demo.py"))["make_assets"]()
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(DEMO / "assets/zoom.mp4"), "-frames:v", "1",
                    str(DEMO / "assets/zoom.jpg")], check=True)
    sys.path.insert(0, str(ROOT / "tests"))
    from test_templates_render import make_media
    folders = {}
    for name, doc in docs.items():
        folders[name] = DEMO
        if (ROOT / "templates" / f"{name}.json").exists():
            folders[name] = root / name
            make_media(Timeline.model_validate(doc), folders[name])
    return folders


def without_grain(doc: dict) -> dict:
    """Film grain is random, so two renders with it never look alike to SSIM."""
    doc = copy.deepcopy(doc)
    for scene in doc["scenes"]:
        (scene.get("fx") or {}).pop("grain", None)
    return doc


def frame_ssim(video: Path, reference: Path, skip: int = 0, skip_reference: int = 0) -> list[float]:
    """One value per frame. 1 means identical. `skip` frames at the start of a file are left out."""
    graph = ";".join(f"[{i}:v]trim=start_frame={n},setpts=PTS-STARTPTS[v{i}]" for i, n in enumerate((skip, skip_reference)))
    report = output("ffmpeg", "-v", "error", "-nostdin", "-i", str(video), "-i", str(reference),
                    "-lavfi", f"{graph};[v0][v1]ssim=stats_file=-:shortest=1", "-an", "-f", "null", "-")
    return [float(x) for x in re.findall(r"All:([\d.]+)", report)]


def lined_up(same_time: list[float], one_later: list[float], one_earlier: list[float]) -> tuple[int, float]:
    """How many frames of the old video are shown one frame later or earlier in the new one, and the worst frame then.

    one_later[i] compares frame i of the old video with frame i + 1 of the new one, one_earlier[i] frame i + 1 of the
    old with frame i of the new.
    """
    best = [max(v, *one_later[i:i + 1], *one_earlier[max(0, i - 1):i]) for i, v in enumerate(same_time)]
    return sum(b - v > 0.05 for b, v in zip(best, same_time)), min(best)


def frame_times(video: Path) -> list[float]:
    times = output("ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(video))
    return sorted(float(t.strip(",")) for t in times.split())


def lowest_buffer(video: Path, kbps: int, fps: int) -> float:
    """How full the buffer of a player gets at worst, from 1 to below 0, when the file arrives at exactly `kbps`.

    x264 plans with this model (VBV): the buffer holds two seconds and starts at 90 %. Below 0 the video would stall.
    """
    sizes = output("ffprobe", "-v", "error", "-select_streams", "v", "-show_entries", "packet=size", "-of", "csv=p=0", str(video))
    size = 2 * kbps * 1000
    level = lowest = 0.9 * size
    for packet in sizes.split():
        level -= int(packet.strip(",")) * 8
        lowest = min(lowest, level)
        level = min(size, level + kbps * 1000 / fps)
    return round(lowest / size, 3)


def sound(video: Path) -> array:
    return array("h", subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(video), "-map", "0:a", "-f", "s16le", "-"],
                                     check=True, capture_output=True).stdout)


def sound_difference(x: array, y: array) -> int:
    """The largest difference between two samples at the same time, of 32768. -1 when the lengths differ."""
    if len(x) != len(y):
        return -1
    return 0 if x == y else max(abs(p - q) for p, q in zip(x, y))


def largest(differences: list[int]) -> int | None:
    return None if not differences else -1 if -1 in differences else max(differences)


def same_picture(doc: dict, assets: Path, work: Path, before: Path) -> dict:
    """Render both versions nearly lossless, so that the encoder hides nothing, and compare them frame by frame."""
    timeline = work / "lossless.json"
    timeline.write_text(json.dumps(preset(without_grain(doc), **NEARLY_LOSSLESS)), encoding="utf-8")
    old, new = work / "lossless-before.mp4", work / "lossless-after.mp4"
    render(timeline, old, before, assets)
    render(timeline, new, ROOT / "src", assets)
    values, tl = frame_ssim(new, old), Timeline.model_validate(doc)
    frames, fps = round(tl.total_duration() * tl.canvas.fps), tl.canvas.fps
    times = frame_times(new)
    moved, worst = 0, min(values)
    if worst < 0.9:
        moved, worst = lined_up(values, frame_ssim(new, old, skip=1), frame_ssim(new, old, skip_reference=1))
    result = {"ssim": round(mean(values), 5), "worst_frame": round(min(values), 5), "worst_at_s": round(values.index(min(values)) / fps, 2),
              "moved_frames": moved, "worst_frame_lined_up": round(worst, 5), "frames": len(values), "frames_wanted": frames,
              "frames_on_time": len(times) == frames and all(abs(t - i / fps) < 0.001 for i, t in enumerate(times))}
    for video in (old, new):
        video.unlink()
    return result


def markdown(results: dict) -> str:
    n = len(next(iter(results["cases"].values()))["before"])
    lines = [f"{headline(results['environment'])} Before: `{results['before'][:7]}`. Median of {n} runs, with the lowest and the highest in brackets.", "",
             "| Case | Before, s | After, s | Time | Memory before, MiB | Memory after, MiB | File before, MB | File after, MB |",
             "|---|---|---|---|---|---|---|---|"]
    for name, case in results["cases"].items():
        old, new = case["before"], case["after"]
        change = median(r["wall_s"] for r in new) / median(r["wall_s"] for r in old) - 1
        lines.append(" | ".join([f"| {name}", *(spread([r["wall_s"] for r in runs], 1) for runs in (old, new)), f"{change:+.0%}",
                                 *(spread([r["peak_mib"] for r in runs], 0) for runs in (old, new)),
                                 *(f"{median(r['bytes'] for r in runs) / 1e6:.2f}" for runs in (old, new))]) + " |")
    lines += ["", "| Case | SSIM, all frames | Worst frame | Shown one frame earlier or later than before | Worst frame when these are lined up | "
              "Frames | Every frame on time |", "|---|---|---|---|---|---|---|"]
    for name, case in results["cases"].items():
        q = case["picture"]
        lines.append(f"| {name} | {q['ssim']:.4f} | {q['worst_frame']:.4f} at {q['worst_at_s']} s | "
                     f"{q['moved_frames']} | {q['worst_frame_lined_up']:.4f} | {q['frames']} of {q['frames_wanted']} | "
                     f"{'yes' if q['frames_on_time'] else 'NO'} |")
    lines += ["", "| Largest difference between two sound samples, of 32768 | Before, against its first run | After, against the first run of before |", "|---|---|---|"]
    lines += [f"| {name} | " + " | ".join({None: "only one run", -1: "OTHER LENGTH"}.get(d, str(d)) for d in case["sound"].values()) + " |"
              for name, case in results["cases"].items()]
    limited = {name: case for name, case in results["cases"].items() if "lowest_buffer" in case["before"][0]}
    if limited:
        lines += ["", "| Bitrate limit: lowest level of the player's buffer (below 0 it stalls) | Before | After |", "|---|---|---|"]
        lines += [f"| {name} | " + " | ".join(f"{min(r['lowest_buffer'] for r in case[label]):.2f}" for label in ("before", "after")) + " |"
                  for name, case in limited.items()]
    return "\n".join(lines) + "\n"


def main() -> None:
    docs = cases()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("before", type=Path, help="a checkout of the version to compare with")
    ap.add_argument("-o", "--output", type=Path, default=Path("bench-results"), metavar="DIR")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--cases", nargs="+", choices=docs, default=list(docs), metavar="CASE", help=", ".join(docs))
    args = ap.parse_args()
    if sys.platform != "linux":
        sys.exit("this comparison reads /proc and Linux memory counters")
    before = (args.before / "src").resolve()
    if not (before / "clipforge").is_dir():
        sys.exit(f"{args.before} is not a checkout of clipforge")

    work = args.output / "work"
    work.mkdir(parents=True, exist_ok=True)
    chosen = {name: docs[name] for name in args.cases}
    folders = make_assets(chosen, work)
    results = {name: {"before": [], "after": []} for name in chosen}
    files, first_sound = {}, {}
    differences = {name: {"before": [], "after": []} for name in chosen}
    for i, (name, doc) in enumerate(chosen.items()):
        files[name] = work / f"case{i}.json"
        files[name].write_text(json.dumps(doc), encoding="utf-8")
    render(files[args.cases[0]], work / "out.mp4", before, folders[args.cases[0]])  # not counted: fills the disk cache
    for number in range(args.runs):
        for name, case in results.items():
            versions = [("before", before), ("after", ROOT / "src")]
            for label, source in versions[::-1] if number % 2 else versions:
                case[label].append(render(files[name], work / "out.mp4", source, folders[name]))
                heard = sound(work / "out.mp4")
                if name in first_sound:
                    differences[name][label].append(sound_difference(heard, first_sound[name]))
                else:
                    first_sound[name] = heard
                if limit := chosen[name]["export_preset"].get("max_bitrate_kbps"):
                    case[label][-1]["lowest_buffer"] = lowest_buffer(work / "out.mp4", limit, chosen[name]["canvas"].get("fps", 30))
                print(f"{number + 1}/{args.runs} {name}, {label}: {case[label][-1]}", flush=True)
    for name, doc in chosen.items():
        results[name]["sound"] = {label: largest(found) for label, found in differences[name].items()}
        results[name]["picture"] = same_picture(doc, folders[name], work, before)
        print(f"{name}: {results[name]['picture']}", flush=True)

    report = {"environment": environment(), "before": output("git", "-C", str(args.before), "rev-parse", "HEAD"), "cases": results}
    (args.output / "compare.json").write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (args.output / "compare.md").write_text(markdown(report), encoding="utf-8")
    print(markdown(report))
    if wrong := [n for n, c in results.items() if not c["picture"]["frames_on_time"] or c["picture"]["frames"] != c["picture"]["frames_wanted"]
                 or c["sound"]["after"] == -1]:
        sys.exit(f"wrong number or time of frames, or another length of the sound: {', '.join(wrong)}")


if __name__ == "__main__":
    main()
