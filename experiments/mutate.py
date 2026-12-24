"""Temporary: the new tests must fail when the thing they guard is taken away. Removed before review."""
import subprocess
import sys
from pathlib import Path

for file, old, new, test in (
    ("src/clipforge/compiler.py", 'f"settb=1/{fps}", "setpts', '"settb=AVTB", "setpts', "exactly_its_frames and False"),
    ("src/clipforge/compiler.py", "_move(k, s.motion, length, first, frames, w, h, fps) if", "_zoompan(s.motion, length, first, frames, w, h, fps) if", "every_step"),
    ("src/clipforge/render.py", "buffer = compiler.buffer_after(", "_ = compiler.buffer_after(", "bitrate_limit"),
):
    path = Path(file)
    text = path.read_text()
    assert text.count(old) == 1
    path.write_text(text.replace(old, new))
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/test_parts.py", "-k", test], capture_output=True, text=True)
    path.write_text(text)
    print("RESULT without the fix:", test, "exit code", r.returncode, [x for x in r.stdout.splitlines() if x.startswith("E  ")][:2], flush=True)
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "tests/test_parts.py", "-k", test], capture_output=True, text=True)
    print("RESULT with the fix:", test, "exit code", r.returncode, flush=True)
