"""Temporary: does it pay to split a short video with many files? Removed before review.  python experiments/files.py ROUNDS CASE"""
import json
import re
import shutil
import sys
from pathlib import Path
from statistics import median

sys.path.insert(0, "benchmarks")
from compare_versions import OldVersion, cases, make_assets, render  # noqa: E402

rounds, name = int(sys.argv[1]), sys.argv[2]
work = Path("/tmp/files")
doc = cases()[name]
folder = make_assets({name: doc}, work)[name]
(work / "t.json").write_text(json.dumps(doc))


def variant(label, files, seconds):
    folder = work / label.replace(" ", "")
    shutil.copytree("src", folder)
    for file, old, new in (("compiler.py", "PART_FILES = 5", f"PART_FILES = {files}"), ("render.py", "PART_SECONDS = 15.0", f"PART_SECONDS = {seconds}")):
        path = folder / "clipforge" / file
        text = path.read_text()
        assert text.count(old) == 1
        path.write_text(text.replace(old, new))
    return folder


sources = {"one run": variant("one run", 999, 1e9), "by length": variant("by length", 999, 15.0), "at most 4 files": variant("four", 4, 15.0), "at most 5 files": Path("src").resolve()}
old, results = OldVersion(Path("before/src").resolve()), {}
for i in range(rounds):
    results.setdefault("main", []).append(old.render(work / "t.json", work / "o.mp4", folder))
    for label, source in list(sources.items())[::-1 if i % 2 else 1]:
        results.setdefault(label, []).append(render(work / "t.json", work / "o.mp4", source, folder))
print("RESULT", re.search(r"model name\s*: (.*)", Path("/proc/cpuinfo").read_text())[1])
for label, runs in results.items():
    wall = [x["wall_s"] for x in runs]
    print(f"RESULT {name:24} {label:16} {median(wall):6.1f} s ({min(wall):.1f}-{max(wall):.1f}) {median(x['peak_mib'] for x in runs):5.0f} MiB {median(x['bytes'] for x in runs) / 1e6:.2f} MB")
