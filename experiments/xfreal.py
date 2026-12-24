"""Temporary: real xfade chains of small colour scenes against the model in xf.py. Removed before review."""
import random
import subprocess
import sys

sys.path.insert(0, "experiments")
from xf import chain, first_shown, wanted  # noqa: E402

COLOURS = ["0xC83232", "0x32A050", "0x283CB4"]
RGB = [(200, 50, 50), (50, 160, 80), (40, 60, 180)]


def num(x):
    return f"{x:.6f}".rstrip("0").rstrip(".")


def real(L, O, tb):
    g = [f"color=c={COLOURS[k % 3]}:s=64x64:r=30:d={num((n + 1) / 30)},fps=30,trim=end_frame={n},settb={tb},setpts=PTS-STARTPTS,format=gbrp[s{k}]" for k, n in enumerate(L)]
    last, length = "s0", L[0]
    for k, o in enumerate(O):
        g.append(f"[{last}][s{k + 1}]xfade=transition=fade:duration={num(o / 30)}:offset={num((length - o) / 30)}[x{k}]")
        last, length = f"x{k}", length + L[k + 1] - o
    raw = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-filter_complex", ";".join(g) + f";[{last}]crop=2:2,format=rgb24[v]", "-map", "[v]",
                          "-fps_mode", "passthrough", "-f", "rawvideo", "-"], check=True, capture_output=True).stdout
    shown = [tuple(raw[i:i + 3]) for i in range(0, len(raw), 12)]
    w, off = wanted(L, O), []
    for k in range(1, len(L)):  # the first frame that is no longer the old colour alone is number 1 of the transition
        old, i = RGB[(k - 1) % 3], w[k] - 3
        while i < len(shown) and max(abs(a - b) for a, b in zip(shown[i], old)) <= 4:
            i += 1
        off.append(i - w[k] - 1)
    return off, len(shown)


cases = [("30 s case", [142, 124, 124, 106, 142, 124, 124, 107], [15, 12, 12, 15, 15, 12, 12])]
for seed in (0, 3, 4, 7):
    rng = random.Random(seed)
    L = [rng.randint(16, 25) for _ in range(24)]
    cases.append((f"seed {seed}", L, [rng.randint(4, 7) for _ in range(23)]))
for name, L, O in cases:
    model = chain(L, O, 30)
    print("RESULT", name, "model  ", [a - b for a, b in zip(first_shown(model, len(L)), wanted(L, O))][1:], len(model))
    for tb in ("AVTB", "1/30"):
        print("RESULT", name, f"{tb:7}", *real(L, O, tb), "wanted", sum(L) - sum(O), flush=True)
