"""Why does the second attempt lose a lease of 0.3 s: a fault of the heartbeat, or a machine that is too slow for 0.3 s?

Records when every lease of the second attempt was written. A control, a process without any clipforge code, does the
same work at the same time: sleep 0.1 s in asyncio, then write one row to SQLite in a thread.
"""
import asyncio
import collections
import json
import multiprocessing
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from lease import ROOT, burn, variant  # noqa: E402

SPY = '''
import json, time
from clipforge.queue.sqlite_queue import SQLiteQueue as _Q
_log = []
def _spy(name):
    old = getattr(_Q, name)
    def new(self, *a):
        start = time.time(); r = old(self, *a)
        _log.append((name, id(self), start, time.time(), getattr(r, "attempts", r) if name == "_claim" else r)); return r
    setattr(_Q, name, new)
_spy("_claim"); _spy("_heartbeat")
import atexit
def _report():
    second = [e for e in _log if e[0] == "_claim" and e[4] == 2]
    if second:
        own = [e for e in _log if e[1] == second[0][1] and e[2] >= second[0][2] and (e[0] == "_heartbeat" or e is second[0])]
        print("GAPS", json.dumps([round(b[3] - a[2], 3) for a, b in zip(own, own[1:])]), flush=True)
atexit.register(_report)
'''


def control(path, stop, out):
    async def run():
        gaps, before = [], time.time()
        con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE t (x REAL)")
        while not stop.is_set():
            await asyncio.sleep(0.1)
            start = time.time()
            await asyncio.to_thread(con.execute, "INSERT INTO t VALUES (?)", (start,))
            gaps.append(time.time() - before)
            before = start
        out.put(gaps)
    asyncio.run(run())


if __name__ == "__main__":
    files = {0.3: variant(0.3, 0.5), 3: variant(3, 1.5)}
    for path in files.values():
        path.write_text(SPY + path.read_text(encoding="utf-8"), encoding="utf-8")
    for load in (0, 4, 12):
        busy = [multiprocessing.Process(target=burn, daemon=True) for _ in range(load * os.cpu_count())]
        stop, out = multiprocessing.Event(), multiprocessing.Queue()
        db = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / f"control{load}.db"
        watcher = multiprocessing.Process(target=control, args=(str(db), stop, out))
        for p in [*busy, watcher]:
            p.start()
        rows = collections.defaultdict(list)
        for _ in range(int(sys.argv[1])):
            for lease, path in files.items():
                r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-x", "-s", "-p", "no:cacheprovider", str(path)], capture_output=True, text=True, cwd=ROOT)
                state = re.search(r"^\W*STATE (.*)", r.stdout, re.M)
                gaps = re.search(r"GAPS (\[.*\])", r.stdout)
                worst = max(json.loads(gaps[1]), default=0) if gaps else None
                line = [x for x in re.findall(r"^(?:E  +|>  +|tests.*Error).*", r.stdout, re.M)][-3:]
                rows[lease].append(("passed" if r.returncode == 0 else state[1] if state else f"other {line}", worst))
        stop.set()
        gaps = out.get(timeout=60)
        for p in [*busy, watcher]:
            p.terminate()
        print("RESULT", f"load {load}: control without clipforge: {len(gaps)} writes, {sum(g > 0.3 for g in gaps)} later than 0.3 s, {sum(g > 3 for g in gaps)} later than 3 s, worst {max(gaps):.2f} s", flush=True)
        for lease, seen in rows.items():
            for what in sorted({w for w, _ in seen}):
                g = sorted(x for w, x in seen if w == what and x is not None)
                print("RESULT", f"load {load}, lease {lease} s: {sum(w == what for w, _ in seen)} x {what[:330]}; longest time between two renewals, per run: {g}", flush=True)
