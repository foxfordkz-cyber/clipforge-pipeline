"""Is the lease of 0.3 s why test_slot_stops_rendering_... fails on a loaded machine?  python experiments/lease.py ROUNDS"""
import collections
import multiprocessing
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "test_slot_stops_rendering_when_another_slot_of_the_same_worker_takes_over"


def burn():
    while True:
        pass


def variant(lease: float, pause: float) -> Path:
    text = (ROOT / "tests/test_worker.py").read_text(encoding="utf-8")
    start = text.index(f"def {NAME}")
    end = text.index("\ndef test_", start + 10)
    body = text[start:end]
    for old, new in (("lease_seconds=0.3", f"lease_seconds={lease}"), ("asyncio.sleep(0.5)", f"asyncio.sleep({pause})"),
                     ("        await until(done)\n", "        try:\n            await until(done)\n        except TimeoutError:\n"
                      "            job = await q.get(j.id)\n            print('STATE', job['state'], job['attempts'], job['error'], started, cancelled)\n            raise\n")):
        assert body.count(old) == 1, old
        body = body.replace(old, new)
    path = ROOT / f"tests/test_tmp_lease_{str(lease).replace('.', '_')}.py"
    path.write_text(text[:text.index("@pytest.fixture")] + text[text.index("@pytest.fixture"):text.index("def states")]
                    + text[text.index("async def until"):text.index("async def quick_render")] + body, encoding="utf-8")
    return path


if __name__ == "__main__":
    files = {0.3: variant(0.3, 0.5), 3: variant(3, 1.5)}
    for load in (0, 4, 12):
        busy = [multiprocessing.Process(target=burn, daemon=True) for _ in range(load * os.cpu_count())]
        for p in busy:
            p.start()
        seen = {lease: collections.Counter() for lease in files}
        for _ in range(int(sys.argv[1])):
            for lease, path in files.items():
                r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider", str(path)], capture_output=True, text=True)
                state = re.search(r"^STATE .*", r.stdout, re.M)
                error = re.findall(r"^E  +(.*)", r.stdout, re.M)
                seen[lease]["passed" if r.returncode == 0 else state[0] if state else "other: " + (error[-1] if error else r.stdout[-200:])[:160]] += 1
        for p in busy:
            p.terminate()
        for lease, what in seen.items():
            print("RESULT", sys.platform, f"{load} busy processes per core, lease {lease} s:", dict(what), flush=True)
