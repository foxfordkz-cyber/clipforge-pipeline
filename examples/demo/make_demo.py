"""Make the pictures and the sound for the example with FFmpeg's own generators, then render it.

    python examples/demo/make_demo.py            # writes demo.mp4
"""
import argparse
import subprocess
import sys
from pathlib import Path

from clipforge.cli import main as clipforge

HERE = Path(__file__).parent
BELL = "if(lt(mod(t,8),2),659.25,if(lt(mod(t,8),4),783.99,if(lt(mod(t,8),6),880,587.33)))"
PAD = "+".join(f"0.05*sin(2*PI*{f}*t)*(1+0.3*sin(2*PI*{wobble}*t))"
               for f, wobble in ((110, 0.13), (164.81, 0.17), (220, 0.11), (261.63, 0.19)))
SOURCES = {
    "fractal.png": ["-f", "lavfi", "-i", "mandelbrot=s=1620x2880:start_scale=0.012:maxiter=2000", "-frames:v", "1"],
    "cells.png": ["-f", "lavfi", "-i", "cellauto=s=54x96:rule=30:random_seed=7,format=gray,format=rgb24,"
                  "lutrgb=r='16+val*0.10':g='24+val*0.38':b='48+val*0.42',scale=1080:1920:flags=neighbor",
                  "-frames:v", "1"],
    "zoom.mp4": ["-f", "lavfi", "-i", "mandelbrot=s=1280x720:r=30:start_scale=2.5:end_scale=0.02:end_pts=150",
                 "-t", "4", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p"],
    "pad.wav": ["-f", "lavfi", "-i", f"aevalsrc='{PAD}|{PAD}':s=48000:d=8"],
    "bell.wav": ["-f", "lavfi", "-i", f"aevalsrc='0.3*sin(2*PI*({BELL})*mod(t,2))*exp(-3*mod(t,2))':s=48000:d=16"],
}


def make_assets() -> None:
    assets = HERE / "assets"
    assets.mkdir(exist_ok=True)
    for name, command in SOURCES.items():
        if not (assets / name).exists():
            print(f"making {name}")
            try:
                subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", *command, str(assets / name)], check=True)
            except FileNotFoundError:
                sys.exit("ffmpeg was not found. Install FFmpeg 6.1 or newer and put it on PATH")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-o", "--output", default="demo.mp4")
    args = ap.parse_args()
    make_assets()
    command = ["render", str(HERE / "timeline.json"), "-o", args.output]
    print("clipforge", *command)
    return clipforge(command)


if __name__ == "__main__":
    sys.exit(main())
