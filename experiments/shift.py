"""Temporary: in the 30 s case the second pan scene differs from main. By how many frames, and which one is right? Removed before review."""
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "benchmarks")
from compare_versions import NEARLY_LOSSLESS, cases, frame_ssim, make_assets, preset, render  # noqa: E402

from clipforge import compiler  # noqa: E402
from clipforge.timeline.models import Timeline  # noqa: E402

name = sys.argv[1]
doc = preset(cases()[name], **NEARLY_LOSSLESS) | {"subtitles": None}
for s in doc["scenes"]:
    s["callouts"] = []
work = Path("bench-results/shift")
work.mkdir(parents=True, exist_ok=True)
folder = make_assets({name: doc}, work)[name]
(work / "t.json").write_text(json.dumps(doc))
tl = Timeline.model_validate(doc)
lengths, overlaps = compiler._frames(tl)
starts = [0]
for n, o in zip(lengths, overlaps):
    starts.append(starts[-1] + n - o)
print("RESULT scenes (first frame, length):", [(s.id, a, n) for s, a, n in zip(tl.scenes, starts, lengths)], "parts", compiler.split(tl, 15))
for label, source in (("main", "before/src"), ("branch", "src")):
    render(work / "t.json", work / f"{label}.mp4", Path(source).resolve(), folder)
values = frame_ssim(work / "branch.mp4", work / "main.mp4")
print("RESULT per frame:", " ".join(f"{i}:{values[i]:.3f}" for i in range(0, len(values), 10)))


def ssim(a, first_a, b, first_b, n=60):
    cut = "trim=start_frame={0}:end_frame={1},setpts=PTS-STARTPTS"
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", str(work / a), "-i", str(work / b), "-lavfi",
                        f"[0:v]{cut.format(first_a, first_a + n)}[a];[1:v]{cut.format(first_b, first_b + n)}[b];[a][b]ssim", "-an", "-f", "null", "-"],
                       capture_output=True, text=True)
    return float(re.findall(r"SSIM .*All:([\d.]+)", r.stderr)[-1])


half = len(tl.scenes) // 2
for k, s in enumerate(tl.scenes[:half]):
    first, second = starts[k] + 25, starts[k + half] + 25
    for label in ("main", "branch"):
        print(f"RESULT {s.id}: {label}, second showing against the first, shifted by -2..2 frames:",
              [ssim(f"{label}.mp4", second + d, f"{label}.mp4", first) for d in (-2, -1, 0, 1, 2)], flush=True)
    print(f"RESULT {s.id}: branch against main, second showing:", [ssim("branch.mp4", second + d, "main.mp4", second) for d in (-2, -1, 0, 1, 2)], flush=True)
