"""Temporary: which planes differ after the still picture is converted once, and what brings them back? Removed before review.

    python experiments/colour.py title|cells|sound
"""
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "benchmarks")
from compare_versions import make_assets, render, sound_difference  # noqa: E402
from render_benchmark import DEMO, one_scene, timelines  # noqa: E402

demo = timelines()["demo"]
make_assets({}, Path("/tmp"))
work = Path("/tmp/colour")
work.mkdir(exist_ok=True)
print(re.search(r"model name.*", Path("/proc/cpuinfo").read_text())[0], flush=True)
FF = ["ffmpeg", "-v", "error", "-nostdin", "-y"]
TAIL = "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"


def compare(a, b, what):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", a, "-i", b, "-lavfi", what, "-f", "null", "-"], capture_output=True, text=True)
    line = [x for x in r.stderr.splitlines() if "Parsed_" in x and ("SSIM" in x or "PSNR" in x)][-1]
    return re.sub(r" \([\d.inf]+\)", "", line.split("] ")[1])


def moving(image, motion):
    """The same move with the conversion after zoompan (as on main, without effects) and before it."""
    z0, z1, x0, x1 = motion
    p = "(on/59)"
    move = (f"zoompan=z='{z0}+({z1 - z0})*{p}':x='max(0,min(iw-iw/zoom,({x0}+({x1 - x0})*{p})*iw-iw/zoom/2))'"
            f":y='max(0,min(ih-ih/zoom,0.5*ih-ih/zoom/2))':d=61:s=1080x1920:fps=30,setsar=1,trim=end_frame=60")
    up = "scale=4320:7680:force_original_aspect_ratio=increase:flags=lanczos"
    crop = "crop=4320:7680,setsar=1"
    chains = {"main (444)": f"{up},{crop},format=yuv444p,{move},{TAIL}"}
    chains["main (gbrp)"] = f"{up},{crop},format=gbrp,{move},{TAIL}"
    for pos in ("", ":out_h_chr_pos=0", ":out_h_chr_pos=-128", ":out_h_chr_pos=-256", ":out_h_chr_pos=-384", ":out_h_chr_pos=128", ":out_h_chr_pos=256"):
        chains[f"still{pos}"] = f"{up}:out_color_matrix=bt709:out_range=tv{pos},{crop},format=yuv420p,{move}"
    chains["still, two steps"] = f"{up},{crop},format=yuv444p,{TAIL},{move}"
    chains["still 444 bt709"] = f"{up}:out_color_matrix=bt709:out_range=tv,{crop},format=yuv444p,{move},format=yuv420p"
    for i, (name, chain) in enumerate(chains.items()):
        out = str(work / f"{i}.mkv")
        subprocess.run([*FF, "-i", image, "-filter_complex", f"[0:v]{chain}[v]", "-map", "[v]", "-c:v", "ffv1", out], check=True)
        if i:
            print(f"{name:34} {compare(out, str(work / '0.mkv'), 'ssim')} | {compare(out, str(work / '0.mkv'), 'psnr')}", flush=True)


what = sys.argv[1]
if what == "title":
    for motion in ((1.0, 1.3, 0.5, 0.5), (1.4, 1.4, 0.36, 0.64)):
        print("motion", motion)
        moving(str(DEMO / "assets/fractal.png"), motion)
elif what == "cells":
    subprocess.run([*FF, "-f", "lavfi", "-i", "testsrc2=s=1080x1920", "-frames:v", "1", "/tmp/colour/test.png"], check=True)
    moving(str(DEMO / "assets/cells.png"), (1.4, 1.4, 0.36, 0.64))
    print("testsrc2")
    moving("/tmp/colour/test.png", (1.0, 1.3, 0.5, 0.5))
else:
    for name, doc in (("demo", demo), ("colour", one_scene(demo, "end"))):
        (work / "t.json").write_text(json.dumps(doc))
        for i in range(4):
            render(work / "t.json", work / f"s{i}.mp4", Path("before/src").resolve() if i < 3 else None)
        print(name, "main against main:", sound_difference(work / "s0.mp4", work / "s1.mp4"), sound_difference(work / "s0.mp4", work / "s2.mp4"),
              " branch against main:", sound_difference(work / "s3.mp4", work / "s0.mp4"), flush=True)
        def pcm(i):
            r = subprocess.run([*FF, "-i", str(work / f"s{i}.mp4"), "-map", "0:a", "-ac", "1", "-ar", "48000", "-f", "s16le", "-"], capture_output=True, check=True)
            return memoryview(r.stdout).cast("h")
        a = pcm(0)
        for i in (1, 2, 3):
            b = pcm(i)
            steps = [max(abs(x - y) for x, y in zip(a[s:s + 4800:7], b[s:s + 4800:7])) for s in range(0, len(a) - 4800, 4800)]
            print("  largest difference per 0.1 s, run 0 against", i, steps[:130], flush=True)
