"""Temporary: a still picture as yuv420p, as yuv444p, or as separate planes in front of zoompan. Removed before review.

    python experiments/planes.py title|slow|pan [ROUNDS] [FRAMES]

Filters only: time without an encoder, then one lossless render of each variant, compared with main and with a finer
reference (upscaled 8 times, not 4) frame by frame.
"""
import re
import subprocess
import sys
import time
from pathlib import Path
from statistics import median

NAME = sys.argv[1]
ROUNDS, FRAMES = int(sys.argv[2]) if len(sys.argv) > 2 else 3, int(sys.argv[3]) if len(sys.argv) > 3 else 90
ASSETS = Path("examples/demo/assets").resolve()
WORK = Path("bench-results/planes").resolve()
WORK.mkdir(parents=True, exist_ok=True)
FF = ["ffmpeg", "-v", "error", "-nostdin", "-y"]
TAIL = "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"
FIT = "crop=4320:7680,setsar=1"
VIGNETTE = "vignette=angle=0.7"
CASES = {"title": ("fractal.png", (1.0, 1.3, 0.5, 0.5), VIGNETTE), "slow": ("fractal.png", (1.0, 1.03, 0.5, 0.5), ""),
         "pan": ("cells.png", (1.4, 1.4, 0.36, 0.64), "")}


def up(n=4, more=""):
    return f"scale={1080 * n}:{1920 * n}:force_original_aspect_ratio=increase:flags=lanczos{more}"


def move(motion, size="1080x1920", add=""):
    z0, z1, x0, x1 = motion
    p = f"(on/{FRAMES - 1})"
    return (f"zoompan=z='{z0}+({z1 - z0})*{p}':x='{add}max(0,min(iw-iw/zoom,({x0}+({x1 - x0})*{p})*iw-iw/zoom/2))'"
            f":y='{add}max(0,min(ih-ih/zoom,0.5*ih-ih/zoom/2))':d={FRAMES + 1}:s={size}:fps=30,setsar=1")


def variants(motion, fx):
    """Filter graphs from [0:v] to [v]."""
    to709 = ":out_color_matrix=bt709:out_range=tv"

    def chain(*parts):
        return "[0:v]" + ",".join(x for x in parts if x) + f",trim=end_frame={FRAMES}[v]"

    def planes(more="", add=""):
        return (f"[0:v]{up(4, to709 + more)},{FIT},format=yuv420p,extractplanes=y+u+v[y][u][v0];[y]{move(motion)}[ym];"
                f"[u]{move(motion, '540x960', add)}[um];[v0]{move(motion, '540x960', add)}[vm];"
                "[ym][um][vm]mergeplanes=format=yuv420p:map1s=1:map2s=2,setparams=range=tv:colorspace=bt709"
                + (f",{fx}" if fx else "") + f",trim=end_frame={FRAMES}[v]")
    before = "format=yuv444p" if fx else "format=gbrp"
    return {
        "main": chain(up(), FIT, before, move(motion), fx, TAIL),
        "yuv420p": chain(up(4, to709), FIT, "format=yuv420p", move(motion), fx),
        "yuv444p": chain(up(4, to709), FIT, "format=yuv444p", move(motion), "format=yuv420p", fx),
        "planes": planes(),
        "planes, +0.5": planes("", "0.5+"),
        "planes, +0.25": planes("", "0.25+"),
        "finer": chain(up(8), "crop=8640:15360,setsar=1", before, move(motion), fx, TAIL),
    }


def run(image, graph, out):
    start = time.perf_counter()
    subprocess.run([*FF, "-i", str(ASSETS / image), "-filter_complex", graph, "-map", "[v]", *out], check=True)
    return time.perf_counter() - start


def compare(a, b):
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-i", a, "-i", b, "-lavfi", "ssim", "-f", "null", "-"],
                       capture_output=True, text=True)
    line = [x for x in r.stderr.splitlines() if "Parsed_" in x and "SSIM" in x][-1]
    return re.sub(r" \([\d.inf]+\)", "", line.split("] ")[1])


if __name__ == "__main__":
    import runpy
    runpy.run_path("examples/demo/make_demo.py")["make_assets"]()
    print(re.search(r"model name.*", Path("/proc/cpuinfo").read_text())[0])
    image, motion, fx = CASES[NAME]
    graphs = variants(motion, fx)
    timed = [label for label in graphs if label != "finer"]
    times = {label: [] for label in timed}
    for _ in range(ROUNDS):
        for label in timed:
            times[label].append(run(image, graphs[label], ["-c:v", "wrapped_avframe", "-f", "null", "-"]))
    out = {label: str(WORK / f"{NAME}-{i}.mp4") for i, label in enumerate(graphs)}
    for label, graph in graphs.items():
        run(image, graph, ["-c:v", "libx264", "-qp", "0", "-preset", "ultrafast", out[label]])
    for label in timed:
        print(f"RESULT {NAME:6} {label:13} {median(times[label]):6.2f} s ({min(times[label]):.2f}-{max(times[label]):.2f})"
              f"  to main {compare(out[label], out['main'])} | to finer {compare(out[label], out['finer'])}", flush=True)
