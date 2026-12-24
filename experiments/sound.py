"""Temporary: which filter makes the sound of main differ from one render to the next? Removed before review."""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "benchmarks")
from render_benchmark import DEMO, timelines  # noqa: E402
import runpy  # noqa: E402

from clipforge import compiler  # noqa: E402
from clipforge.render import find_media  # noqa: E402
from clipforge.timeline.models import Timeline  # noqa: E402

runpy.run_path(str(DEMO / "make_demo.py"))["make_assets"]()
tl = Timeline.model_validate(timelines()["demo"])
inputs, chains = compiler._sound(tl, find_media(tl, DEMO)[0], compiler.loudnorm(tl), 0)
print("\n".join(chains))
variants = {"all": chains, "no loudnorm": [re.sub(r"loudnorm=[^,\[]*,", "", c) for c in chains],
            "no compressor": [re.sub(r"sidechaincompress=[^\[]*", "amix=inputs=2:normalize=0", c) for c in chains]}
for name, graph in variants.items():
    seen = {}
    for i in range(12):
        pcm = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", *inputs, "-filter_complex", ";".join(graph), "-map", "[aout]",
                              "-f", "s16le", "-"], capture_output=True, check=True).stdout
        seen.setdefault(hashlib.sha256(pcm).hexdigest()[:8], []).append(i)
    print("RESULT", name, len(seen), "different results of 12:", json.dumps(seen), flush=True)
