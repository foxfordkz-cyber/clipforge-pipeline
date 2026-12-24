"""Temporary: does main make the same video twice, and where does this branch differ from it? Removed before review.

    python experiments/where.py CASE
"""
import json
import sys
from itertools import groupby
from pathlib import Path

sys.path.insert(0, "benchmarks")
from compare_versions import NEARLY_LOSSLESS, cases, frame_ssim, make_assets, preset, render, sound, sound_difference, without_grain  # noqa: E402

name = sys.argv[1]
doc = cases()[name]
if "plain" in sys.argv:  # no vignette: its dither is random
    for scene in doc["scenes"]:
        scene["fx"] = None
work = Path("/tmp/where")
folder = make_assets({name: doc}, work)[name]
work.mkdir(exist_ok=True)
(work / "t.json").write_text(json.dumps(preset(without_grain(doc), **NEARLY_LOSSLESS)))
out = {}
for label, source in (("main", "before/src"), ("main again", "before/src"), ("main 3", "before/src"), ("branch", "src")):
    out[label] = work / f"{label.replace(' ', '')}.mp4"
    print(label, render(work / "t.json", out[label], Path(source).resolve(), folder), flush=True)
fps = doc["canvas"].get("fps", 30)
for label in ("main again", "main 3", "branch"):
    values = frame_ssim(out[label], out["main"])
    bad = [list(g) for low, g in groupby(enumerate(values), lambda v: v[1] < 0.9) if low]
    heard = sound_difference(sound(out[label]), sound(out["main"]))
    print(f"RESULT {name}: {label} against main: mean {sum(values) / len(values):.5f}, worst {min(values):.5f}, sound {heard},"
          f" below 0.9: {[(round(g[0][0] / fps, 2), round(g[-1][0] / fps, 2), round(min(v for _, v in g), 3)) for g in bad]}", flush=True)
