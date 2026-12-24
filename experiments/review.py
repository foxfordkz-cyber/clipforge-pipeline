"""Questions of a reviewer to the renderer in parts, answered next to main (in before/)."""
import asyncio
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = {"main": ROOT / "before/src", "branch": ROOT / "src"}
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "benchmarks")]
from ffmpeg_tools import Frame, ffmpeg, probe, sound  # noqa: E402

work = Path("/tmp/review")
work.mkdir(exist_ok=True)


def say(*a):
    print("RESULT", *a, flush=True)


def doc(scenes, **rest):
    return {"project": {"id": "t", "title": "t"}, "canvas": {"width": 720, "height": 1280, "background_color": "#DC8C1E"},
            "scenes": scenes, "export_preset": {"preset": "ultrafast", "crf": 1, "level": "5.1"}} | rest


def render(label, d, name="t"):
    (work / f"{name}.json").write_text(json.dumps(d))
    out = work / f"{name}-{label}.mp4"
    out.unlink(missing_ok=True)
    start = time.perf_counter()
    p = subprocess.Popen([sys.executable, "-m", "clipforge.cli", "render", str(work / f"{name}.json"), "-o", str(out)],
                         env=os.environ | {"PYTHONPATH": str(SRC[label])}, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    err = p.stderr.read()
    _, status, used = os.wait4(p.pid, 0)
    code = os.waitstatus_to_exitcode(status)
    p.returncode = code
    if code:
        say(label, name, "exit", code, err.strip()[-300:].replace("\n", " | "))
        return None, 0, 0
    return out, time.perf_counter() - start, used.ru_maxrss / 1024


def pictures():
    half = "color=0x3C3CB4:s=360x640[l];color=0xC83232:s=360x640[r];[l][r]hstack"
    ffmpeg("-f", "lavfi", "-i", half + ",format=rgb24", "-frames:v", "1", work / "rgb.png")
    ffmpeg("-f", "lavfi", "-i", half + ",format=yuvj420p", "-frames:v", "1", "-q:v", "2", work / "photo.jpg")
    ffmpeg("-f", "lavfi", "-i", half + ",format=yuvj444p", "-frames:v", "1", "-q:v", "2", work / "photo444.jpg")
    ffmpeg("-f", "lavfi", "-i", half + ",format=gray", "-frames:v", "1", work / "gray.png")
    ffmpeg("-f", "lavfi", "-i", half + ",format=rgb48be", "-frames:v", "1", work / "deep.png")
    # the middle is transparent, and the hidden colour there is green
    ffmpeg("-f", "lavfi", "-i", half + ",format=rgba,geq=r='if(between(X,240,480),0,r(X,Y))':g='if(between(X,240,480),255,g(X,Y))':"
           "b='if(between(X,240,480),0,b(X,Y))':a='if(between(X,240,480),0,255)'", "-frames:v", "1", work / "clear.png")
    ffmpeg("-f", "lavfi", "-i", half + ",scale=333:517,format=rgb24", "-frames:v", "1", work / "odd.png")
    look = {"grade": {"brightness": 0.08, "contrast": 1.2, "saturation": 1.3, "gamma": 0.9}}
    names = ["rgb.png", "photo.jpg", "photo444.jpg", "gray.png", "deep.png", "clear.png", "odd.png"]
    for name in names:
        scenes = [{"id": f"s{i}", "type": "image", "src": name, "duration": 0.4, "fit": fit, "motion": move, "fx": fx}
                  for i, (fit, move, fx) in enumerate((f, m, g) for f in ("cover", "contain", "blur_pad")
                                                      for m in (None, {"zoom_start": 1, "zoom_end": 1, "supersample": 2})
                                                      for g in (None, look))]
        files = {label: render(label, doc(scenes), name.replace(".", "-"))[0] for label in SRC}
        if None in files.values():
            continue
        for i, s in enumerate(scenes):
            a, b = (Frame(files[label], 0.4 * i + 0.2) for label in ("main", "branch"))
            worst, where = 0, None
            for y in range(20, 1280, 40):
                for x in range(20, 720, 40):
                    d = max(abs(p - q) for p, q in zip(a.at(x / 719, y / 1279), b.at(x / 719, y / 1279)))
                    if d > worst:
                        worst, where = d, (x, y, a.at(x / 719, y / 1279), b.at(x / 719, y / 1279))
            if worst > 6:
                say(name, s["fit"], "moving" if s["motion"] else "still", "graded" if s["fx"] else "plain", "largest difference", worst, where)
        say(name, "compared")


def loudness():
    sound(work / "voice.wav", "0.5*sin(2*PI*300*t)*lt(mod(t,4),2.6)*(0.4+0.6*lt(mod(t,9),5))", 45)
    sound(work / "bed.wav", "0.15*sin(2*PI*110*t)", 7)
    for seconds, two in ((12, True), (47, True), (47, False)):
        d = doc([{"id": f"s{i}", "type": "color", "duration": seconds / 4} for i in range(4)],
                audio_tracks=[{"id": "vo", "role": "voiceover", "src": "voice.wav", "start": 0.7},
                              {"id": "bed", "role": "music", "src": "bed.wav", "loop": True, "fade_out": 1, "ducking": {"under": ["vo"]}}],
                export_preset={"preset": "ultrafast", "loudness": {"two_pass": two}})
        for label in SRC:
            out, *_ = render(label, d, "loud")
            text = ffmpeg("-i", out, "-map", "0:a", "-af", "ebur128=peak=true", "-f", "null", "-")
            info = probe(out)
            say(seconds, "s", "two passes" if two else "one pass", label, "I", re.findall(r"I:\s+(-?[\d.]+) LUFS", text)[-1], "LRA",
                re.findall(r"LRA:\s+(-?[\d.]+) LU", text)[-1], "peak", re.findall(r"Peak:\s+(-?[\d.]+) dBFS", text)[-1],
                "sound", info["audio"]["duration"], "picture", info["video"]["duration"], "frames", info["video"]["nb_read_frames"])


WORKER = """
import asyncio, logging, sys
from clipforge.queue.sqlite_queue import SQLiteQueue
from clipforge.render import render_job
from clipforge.worker.loop import worker_main
logging.basicConfig()
asyncio.run(worker_main(SQLiteQueue(sys.argv[1], lease_seconds=6), render_job, sys.argv[2], sys.argv[3]))
"""


def start_worker(base):
    return subprocess.Popen([sys.executable, "-c", WORKER, str(base / "q.db"), str(base / "tmp"), str(base / "out")],
                            env=os.environ | {"PYTHONPATH": str(SRC["branch"])})


def long_job(base, scenes):
    from clipforge.queue.sqlite_queue import SQLiteQueue
    for d in ("tmp", "out", "assets"):
        (base / d).mkdir(parents=True)
    q = SQLiteQueue(str(base / "q.db"))
    return q, asyncio.run(q.enqueue("key", {"timeline": doc(scenes), "asset_root": str(base / "assets")}))


def tree(base):
    return sorted(str(p.relative_to(base)) for d in ("tmp", "out") for p in (base / d).rglob("*") if p.is_file())


def wait_for(what, seconds=120):
    end = time.time() + seconds
    while time.time() < end:
        if x := what():
            return x
        time.sleep(0.05)
    raise SystemExit("waited too long")


def killed():
    from clipforge.worker.loop import janitor
    base = work / "killed"
    q, job = long_job(base, [{"id": f"s{i}", "type": "color", "duration": 15, "fx": {"grain": 5}} for i in range(4)])
    first = start_worker(base)
    wait_for(lambda: [p for p in tree(base) if p.endswith("part1.mp4")])
    os.kill(first.pid, signal.SIGKILL)
    first.wait()
    say("killed in the second part, files:", tree(base))
    time.sleep(1)
    left = subprocess.run(["pgrep", "-fc", "part[0-9].mp4"], capture_output=True, text=True).stdout.strip()
    say("FFmpeg processes one second later:", left)
    second = start_worker(base)
    state = wait_for(lambda: (g := asyncio.run(q.get(job.id)))["state"] in ("succeeded", "failed") and g)
    say("second worker:", state["state"], "attempts", state["attempts"], "files:", tree(base))
    say("frames", probe(base / "out/key.mp4")["video"]["nb_read_frames"], "of 1800; FFmpeg left:",
        subprocess.run(["pgrep", "-c", "ffmpeg"], capture_output=True, text=True).stdout.strip())
    second.send_signal(signal.SIGINT)
    second.wait()
    say("janitor after the time limit removes", janitor(str(base / "tmp"), str(base / "out"), older_than_s=-1), "files:", tree(base))


def failed():
    base = work / "failed"
    q, job = long_job(base, [{"id": f"s{i}", "type": "image", "src": f"{i}.png", "duration": 15, "motion": None} for i in range(3)])
    for i in range(3):
        ffmpeg("-f", "lavfi", "-i", "testsrc2=s=360x640", "-frames:v", "1", base / f"assets/{i}.png")
    worker = start_worker(base)
    wait_for(lambda: [p for p in tree(base) if p.endswith("part0.mp4")])
    (base / "assets/2.png").unlink()
    state = wait_for(lambda: (g := asyncio.run(q.get(job.id)))["error"] and g)
    say("a file vanished during the render:", state["state"], "attempts", state["attempts"], state["error"][-160:].replace("\n", " | "))
    time.sleep(0.5)
    say("files:", tree(base), os.listdir(base / "tmp"))
    worker.send_signal(signal.SIGINT)
    worker.wait()


def many():
    ffmpeg("-f", "lavfi", "-i", "testsrc2=s=1080x1920", "-frames:v", "1", work / "p.png")
    scenes = [{"id": f"p{i}", "type": "image", "src": "p.png", "duration": 0.5, "motion": {"supersample": 4}} for i in range(24)]
    d = doc(scenes + [{"id": "end", "type": "color", "duration": 48}], canvas={"width": 720, "height": 1280})
    from clipforge import compiler
    from clipforge.timeline.models import Timeline
    parts = compiler.split(Timeline.model_validate(d), 15)
    say("24 pictures of 0.5 s and a colour of 48 s. Parts:", parts, "pictures in each:", [min(24, -(-b // 15)) - a // 15 if a < 360 else 0 for a, b in parts])
    for label in SRC:
        _, seconds, mib = render(label, d, "many")
        say(label, f"{seconds:.1f} s, {mib:.0f} MiB")


def short():
    """A clip whose picture ends before its sound, trimmed behind the end of the picture, in the middle of a long video."""
    ffmpeg("-f", "lavfi", "-i", "color=red:s=640x360:r=25:d=0.4", "-f", "lavfi", "-i", "sine=d=9", "-c:v", "libx264", "-c:a", "aac", work / "sound.mp4")
    scenes = [{"id": "a", "type": "color", "duration": 12, "color": "#32A050"},
              {"id": "b", "type": "video", "src": "sound.mp4", "trim_in": 3, "duration": 4, "loop_if_short": False},
              {"id": "c", "type": "color", "duration": 24, "color": "#3C3CB4"}]
    for label in SRC:
        out, *_ = render(label, doc(scenes), "short")
        if out:
            info = probe(out)
            say(label, "exit 0, frames", info["video"]["nb_read_frames"], "of 1200, picture", info["video"]["duration"], "sound", info["audio"]["duration"])


globals()[sys.argv[1]]()
