"""Temporary: how often does FFmpeg crash on a template, with main (in before/) and with this branch? Removed before review."""
import collections
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "benchmarks")
from compare_versions import cases, make_assets  # noqa: E402

name, rounds = sys.argv[1], int(sys.argv[2])
doc = cases()[name]
work = Path("/tmp/crash")
folder = make_assets({name: doc}, work)[name]
(work / "t.json").write_text(json.dumps(doc))
print(re.search(r"model name.*", Path("/proc/cpuinfo").read_text())[0], flush=True)
count = collections.Counter()
for i in range(rounds):
    for label, source in (("main", "before/src"), ("branch", "src")):
        r = subprocess.run([sys.executable, "-m", "clipforge.cli", "render", str(work / "t.json"), "-o", "/tmp/crash/o.mp4", "--assets", str(folder)],
                           env=os.environ | {"PYTHONPATH": source}, capture_output=True, text=True)
        found = re.search(r"rc=(-?\d+)", r.stderr)
        result = "ok" if r.returncode == 0 else f"FFmpeg exit code {found[1] if found else '?'}"
        count[label, result] += 1
        print("CRASHTEST", name, i, label, result, flush=True)
        if r.returncode == 0 and i == 0:
            print("COLOURS", label, subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
                  "stream=color_range,color_space,color_primaries,color_transfer", "-of", "compact", "/tmp/crash/o.mp4"], capture_output=True, text=True).stdout.strip())
print("CRASHTEST total", dict(count))
