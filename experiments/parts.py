"""Temporary: one FFmpeg run against several parts at a time, and main (in base/). Removed before review.

    python experiments/parts.py ROUNDS CASE...
"""
import json
import os
import re
import sys
from pathlib import Path
from statistics import median

sys.path.insert(0, "benchmarks")
from render_benchmark import render, timelines  # noqa: E402

BASE = Path("base/src").resolve()
VARIANTS = {
    "main": (BASE, {}),
    "one run": (None, {"CF_PART": "99999"}),
    "1 at a time, 10 s": (None, {"CF_PROC": "1", "CF_PART": "10"}),
    "2 at a time, 10 s": (None, {"CF_PART": "10"}),
    "2 at a time, 5 s": (None, {"CF_PART": "5"}),
    "2 at a time, 5 s, 3 threads": (None, {"CF_PART": "5", "CF_THREADS": "3"}),
    "3 at a time, 5 s, 2 threads": (None, {"CF_PART": "5", "CF_THREADS": "2", "CF_PROC": "3"}),
}
print(re.search(r"model name.*", Path("/proc/cpuinfo").read_text())[0], os.cpu_count())
rounds, names = int(sys.argv[1]), sys.argv[2:]
docs, results = timelines(), {}
for r in range(rounds):
    for name in names:
        path = Path(f"/tmp/{name.replace(' ', '')}.json")
        path.write_text(json.dumps(docs[name]))
        for label, (source, env) in VARIANTS.items():
            os.environ.update({"CF_PART": "10", "CF_PROC": "2", "CF_THREADS": "0"} | env)
            results.setdefault((name, label), []).append(render(path, Path("/tmp/out.mp4"), source))
for (name, label), runs in results.items():
    wall = [x["wall_s"] for x in runs]
    print(f"{name:8} {label:30} {median(wall):6.1f} s ({min(wall):.1f}-{max(wall):.1f})  "
          f"{median(x['cpu_s'] / x['wall_s'] for x in runs):.1f} cores  {median(x['peak_mib'] for x in runs):5.0f} MiB  "
          f"{median(x['bytes'] for x in runs) / 1e6:.2f} MB", flush=True)
