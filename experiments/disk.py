"""PR 4: a full disk at any point of a render in parts, and the sound of a render in parts sample by sample next to main."""
import asyncio
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = {"main": ROOT / "before/src", "branch": ROOT / "src"}
sys.path[:0] = [str(ROOT / "tests")]
from ffmpeg_tools import ffmpeg, probe, sound  # noqa: E402

work = Path("/tmp/disk")
work.mkdir(exist_ok=True)


def say(*a):
    print("RESULT", *a, flush=True)


def doc(scenes, **rest):
    return {"project": {"id": "t", "title": "t"}, "canvas": {"width": 720, "height": 1280}, "scenes": scenes,
            "export_preset": {"preset": "ultrafast", "crf": 23}} | rest


JOB = """
import asyncio, json, sys
from clipforge.queue.sqlite_queue import SQLiteQueue
from clipforge.render import render_job
from clipforge.worker.loop import run_one
base, tmp = sys.argv[1], sys.argv[2]
async def go():
    q = SQLiteQueue(base + "/q.db")
    job = await q.enqueue("key", {"timeline": json.load(open(base + "/t.json")), "asset_root": base + "/assets"})
    await run_one(q, render_job, tmp, base + "/out")
    g = await q.get(job.id)
    print(json.dumps({"state": g["state"], "error": (g["error"] or "")[-4000:]}))
asyncio.run(go())
"""


def job(label, name, d, tmp):
    base = work / name
    subprocess.run(["rm", "-rf", str(base)], check=True)
    for f in ("out", "assets"):
        (base / f).mkdir(parents=True)
    (base / "t.json").write_text(json.dumps(d))
    r = subprocess.run([sys.executable, "-c", JOB, str(base), str(tmp)], env=os.environ | {"PYTHONPATH": str(SRC[label])},
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.splitlines()[-1]), base / "out"


def disk():
    scenes = [{"id": f"s{i}", "type": "color", "duration": 15, "fx": {"grain": 6}} for i in range(4)]
    free = work / "free"
    free.mkdir(exist_ok=True)
    state, out = job("branch", "size", doc(scenes), free)
    size = (out / "key.mp4").stat().st_size
    say("no limit:", state["state"], f"{size / 1e6:.1f} MB")
    small = Path("/tmp/small")
    small.mkdir(exist_ok=True)
    for share in (0.1, 0.24, 0.26, 0.6, 0.9, 1.0, 1.1, 1.5, 1.9, 1.98, 1.995, 1.999, 2.001, 2.005, 2.05):
        subprocess.run(["sudo", "mount", "-t", "tmpfs", "-o", f"size={int(size * share / 4096) * 4096},mode=1777", "tmpfs", str(small)], check=True)
        try:
            state, out = job("branch", "full", doc(scenes), small)
            files, left = os.listdir(out), os.listdir(small)
            frames = probe(out / "key.mp4")["video"]["nb_read_frames"] if files else "-"
            seconds = probe(out / "key.mp4")["audio"]["duration"] if files else "-"
            bad = files and (frames != "1800" or abs(float(seconds) - 60) > 0.03)
            say("WRONG" if bad else "ok", f"room for {share} x the video:", state["state"], "published", files, "frames", frames, "sound", seconds,
                "left in the work folder", left, "| no space named:", "No space left" in state["error"])
        finally:
            subprocess.run(["sudo", "umount", str(small)], check=True)


def samples(video):
    return subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-i", str(video), "-map", "0:a", "-f", "s16le", "-"], check=True, capture_output=True).stdout


def joins():
    """Without ducking, whose compressor gives another result in every run, the sound must be the same to the last bit."""
    from array import array
    (work / "s").mkdir(exist_ok=True)
    sound(work / "s/voice.wav", "0.4*sin(2*PI*(200+40*t)*t)*(0.5+0.5*lt(mod(t,7),4))", 50)
    sound(work / "s/bed.wav", "0.1*sin(2*PI*110*t)", 7)
    scenes = [{"id": f"s{i}", "type": "color", "duration": 5} for i in range(10)]
    for two in (True, False):
        got = {}
        for label in SRC:
            d = doc(scenes, audio_tracks=[{"id": "vo", "role": "voiceover", "src": "voice.wav", "start": 0.7, "fade_out": 1},
                                          {"id": "bed", "role": "music", "src": "bed.wav", "loop": True}],
                    export_preset={"preset": "ultrafast", "loudness": {"two_pass": two}})
            (work / "s/t.json").write_text(json.dumps(d))
            out = work / f"s/{label}.mp4"
            subprocess.run([sys.executable, "-m", "clipforge.cli", "render", str(work / "s/t.json"), "-o", str(out)], check=True,
                           env=os.environ | {"PYTHONPATH": str(SRC[label])}, stdout=subprocess.DEVNULL)
            got[label] = array("h", samples(out))
        a, b = got["main"], got["branch"]
        say("two passes" if two else "one pass", "samples", len(a), len(b), "largest difference of 32768:", max(abs(x - y) for x, y in zip(a, b)))


disk()
joins()
