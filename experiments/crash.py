"""Temporary: how often does FFmpeg crash on a template, with main (in before/) and with this branch, and where? Removed before review."""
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
folder = make_assets({name: doc}, work)[name].resolve()
(work / "t.json").write_text(json.dumps(doc))
cores = Path("/tmp/cores")
count = collections.Counter()
for i in range(rounds):
    for label, source in (("main", "before/src"), ("branch", "src")):
        r = subprocess.run([sys.executable, "-m", "clipforge.cli", "render", str(work / "t.json"), "-o", "/tmp/crash/o.mp4", "--assets", str(folder)],
                           env=os.environ | {"PYTHONPATH": source}, capture_output=True, text=True)
        found = re.search(r"rc=(-?\d+)", r.stderr)
        result = "ok" if r.returncode == 0 else f"exit code {found[1] if found else '?'}"
        count[f"{label} {result}"] += 1
        for core in cores.glob("*"):
            bt = subprocess.run(["gdb", "-batch", "-ex", "bt 12", "-ex", "p $_siginfo._sifields._sigfault", "/usr/bin/ffmpeg", str(core)], capture_output=True, text=True,
                                env=os.environ | {"DEBUGINFOD_URLS": "https://debuginfod.ubuntu.com"}).stdout
            print(f"RESULT {label} crashed:", *["\nRESULT   " + x[:230] for x in bt.splitlines() if re.match(r"#|\$1|Program", x)], flush=True)
            core.unlink()
print("RESULT total", re.search(r"model name\s*: (.*)", Path("/proc/cpuinfo").read_text())[1], dict(count))
