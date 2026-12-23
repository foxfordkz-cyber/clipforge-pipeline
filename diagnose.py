"""Temporary: before (bench/src, the compiler of main) against after (src). Removed before review."""
import json
import os
import subprocess
import sys
from pathlib import Path
from statistics import median

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE / "bench" / "benchmarks"), str(HERE / "tests")]
os.environ["PYTHONPATH"] = str(HERE / "bench" / "src")
import render_benchmark as rb  # noqa: E402
from test_templates_render import make_media  # noqa: E402

from clipforge.timeline.models import Timeline  # noqa: E402

VERSIONS = {"before": HERE / "bench" / "src", "after": HERE / "src"}
rb.runpy.run_path(str(rb.DEMO / "make_demo.py"))["make_assets"]()
work = HERE / "ab"
work.mkdir()
folklore = json.loads((HERE / "templates" / "dark_folklore_story.json").read_text(encoding="utf-8"))
make_media(Timeline.model_validate(folklore), work / "media")
docs = {name: (rb.timelines()[name], rb.DEMO) for name in ("demo", "30 s", "picture", "clip", "colour")}
docs["dark_folklore_story"] = (folklore, work / "media")


def render(version, name, doc, out):
    rb.DEMO = docs[name][1]
    os.environ["PYTHONPATH"] = str(VERSIONS[version])
    path = work / "timeline.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return rb.render(path, out)


print(rb.environment() if rb.DEMO.exists() else "", flush=True)
for version, src in VERSIONS.items():  # each version must really run its own code
    os.environ["PYTHONPATH"] = str(src)
    print(version, rb.output(sys.executable, "-c", "import clipforge.compiler as c; print(c.__file__)"))
runs = {(n, v): [] for n in docs for v in VERSIONS}
render("before", "demo", docs["demo"][0], work / "warm.mp4")
for number in range(5):
    for name, (doc, _) in docs.items():
        for version in list(VERSIONS)[::1 if number % 2 else -1]:  # take turns at going first
            out = work / f"{name}-{version}.mp4"
            runs[name, version].append(render(version, name, doc, out))
            assert rb.frame_count(out) == round(Timeline.model_validate(doc).total_duration() * 30)
            print(number, name, version, runs[name, version][-1], flush=True)
for name in docs:
    a, b = (runs[name, v] for v in VERSIONS)
    wa, wb = (median(r["wall_s"] for r in x) for x in (a, b))
    print(f"| {name} | {rb.spread([r['wall_s'] for r in a], 1)} | {rb.spread([r['wall_s'] for r in b], 1)} | {(wb / wa - 1) * 100:+.1f} % | "
          f"{rb.spread([r['peak_mib'] for r in a], 0)} | {rb.spread([r['peak_mib'] for r in b], 0)} | "
          f"{median(r['bytes'] for r in a) / 1e6:.2f} | {median(r['bytes'] for r in b) / 1e6:.2f} |")

# the same picture? nearly lossless renders, compared as RGB, the way a player shows them
for name, times in (("picture", (1, 9)), ("dark_folklore_story", (3, 18)), ("clip", (2,)), ("colour", (2,))):
    doc = rb.preset(docs[name][0], preset="ultrafast", crf=1, max_bitrate_kbps=None, level="5.1")
    for version in VERSIONS:
        render(version, name, doc, work / f"{version}.mp4")
    pair = ["-i", str(work / "before.mp4"), "-i", str(work / "after.mp4")]
    for metric in ("ssim", "psnr"):
        r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", *pair, "-lavfi", f"[0:v]format=gbrp[a];[1:v]format=gbrp[b];[a][b]{metric}",
                            "-an", "-f", "null", "-"], capture_output=True, text=True).stderr
        print(name, [line for line in r.splitlines() if metric.upper() in line][-1][30:])
    for t in times:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(t), *pair[:2], "-ss", str(t), *pair[2:], "-frames:v", "1", "-lavfi",
                        "[0:v]format=gbrp,split[a][a2];[1:v]format=gbrp,split[b][b2];[a2][b2]blend=all_mode=difference,"
                        "lutrgb=r=val*8:g=val*8:b=val*8[d];[a][b][d]hstack=3,scale=1620:-1", str(work / f"{name}-{t}.png")], check=True)
