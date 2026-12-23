# clipforge-pipeline — Benchmark Plan

Status: plan. The harness (Appendix A) was written for an earlier compiler and has not been ported to `clipforge.compiler`, so it cannot run yet · Companion docs: `TIMELINE_SPEC.md`, `WORKER_ARCHITECTURE.md`

This plan defines a reproducible benchmark for rendering 1080×1920 vertical timelines of 15 s, 30 s and 60 s
inside Docker, measuring **render time, peak RAM, CPU usage and output bitrate**. The harness in Appendix A
was run once while drafting, with a draft compiler that was not kept. That run is recorded in §8 and cannot be
reproduced from this repository. The image and the Docker commands in §5 do not exist yet.

---

## 1. Questions the benchmark answers

| Question | Metric used | Consumer |
|---|---|---|
| How many renders per hour does one worker container deliver? | `total_wall_s`, `realtime_factor` | Capacity planning, `replicas` in Compose |
| How much memory must a worker container get? | `peak_rss_mb` (per run), `cgroup_memory_peak_mb` (container) | `mem_limit` in Compose |
| How many cores does one render actually use? | `avg_cores`, `cpu_util_pct` | `cpus` limit, worker concurrency (WORKER_ARCHITECTURE §3) |
| What wall-clock timeout is safe? | p99 of `total_wall_s / T_s` | `render_timeout()` factor (WORKER_ARCHITECTURE §9) |
| Did a code, FFmpeg or x264 change make renders slower, bigger or louder? | All metrics vs a stored baseline | CI regression gate (§7) |
| Is the output still correct while we optimise? | `frames`, `duration_s`, `lufs_i`, `true_peak_dbtp` | Guard rails: a faster but wrong render fails |

---

## 2. Metrics and how each is measured

All timing uses `time.perf_counter()` in the harness process. Every FFmpeg pass is started with
`subprocess.Popen` and reaped with `os.wait4(pid, 0)`, which returns the **resource usage of that one
child**: CPU time and peak resident set size are therefore per pass, never mixed with the harness itself
or with other runs.

| Field | Definition | Source |
|---|---|---|
| `pass1_wall_s` | Loudness measurement pass (audio-only graph, `loudnorm print_format=json`) | perf_counter around the process |
| `pass2_wall_s` | Full render pass (video graph + normalised audio + encode) | perf_counter |
| `compile_s` | Timeline → filtergraph + `.ass` generation, both builds | perf_counter |
| `total_wall_s` | Wall time from the first compile to the end of pass 2 | perf_counter |
| `realtime_factor` | `T_s / total_wall_s` (1.0 = renders as fast as it plays; higher is faster) | derived |
| `cpu_s` | `ru_utime + ru_stime` summed over both passes | `wait4` rusage |
| `avg_cores` | `cpu_s / total_wall_s` | derived |
| `cpu_util_pct` | `avg_cores / nproc × 100`, where `nproc` is what the container sees (`--cpus` limits show up as throttling, not as fewer cores; record `cpu.max` in `env.json`) | derived |
| `peak_rss_mb` | `max(ru_maxrss)` of the two passes, in MiB | `wait4` rusage |
| `cgroup_memory_peak_mb` | Container-wide high-water mark from `/sys/fs/cgroup/memory.peak` (cgroup v2). Includes page cache, so it is an upper bound; only present inside a container | cgroupfs |
| `cgroup_cpu_s` | Delta of `usage_usec` in `/sys/fs/cgroup/cpu.stat` across the run | cgroupfs |
| `bitrate_kbps`, `video_kbps`, `audio_kbps` | Container and per-stream bitrate | `ffprobe -show_entries format=bit_rate:stream=bit_rate` |
| `size_bytes`, `duration_s`, `frames` | Output file facts | `ffprobe` |
| `lufs_i`, `true_peak_dbtp` | Integrated loudness and true peak of the output (with `--loudness-check`) | `ebur128=peak=true` |

**Why `wait4` and not `psutil` sampling.** Sampling misses short peaks (the `zoompan` supersampled frame
buffers appear and vanish within one scene) and adds its own CPU load. `ru_maxrss` is the kernel's exact
high-water mark. An optional sampler (every 200 ms, reading `/proc/<pid>/stat` and `/proc/<pid>/status`)
can be added later for time-series plots; it is not needed for the four required metrics.

**`memory.peak` caveat.** On kernels before 6.12 `memory.peak` cannot be reset, so inside one long-lived
container it is the maximum over all runs so far. For a per-run container figure, use the one-container-per-run
mode in §5.3. For sizing `mem_limit`, take `max(peak_rss_mb)` across the matrix and add 50 % headroom; do not
size from `memory.peak`, which counts reclaimable cache.

---

## 3. Test matrix

Three profiles × three durations = 9 cells. Timelines are generated, not hand-written, so durations are exact
and every cell exercises the same features (`make_timeline()` in Appendix A).

| Profile | fps | Scenes | Transitions | Captions | What it stresses |
|---|---|---|---|---|---|
| `kenburns` | 30 | 2160×3840 stills, 5 s each, `zoompan` with `supersample: 4`, `ease_in_out`, alternating zoom in/out | `fade` 0.5 s | `karaoke_fill` | Upscale + `zoompan` (the most CPU- and RAM-heavy filter chain in the spec) |
| `clips` | 30 | 8 s 1080p clips (landscape and portrait), 3 s each, `cover` and `blur_pad` alternating | `cut` (concat) | `karaoke_fill` | Decoding, `blur_pad` (split + boxblur + overlay), concat path |
| `mixed60` | 60 | Alternating stills (Ken Burns) and clips, 4 s each | `slideleft` 0.3 s | `word_pop` | 60 fps, level 4.2, xfade chain, per-word ASS events |

Common to all cells: voiceover + music ducked under it (`sidechaincompress`), two-pass `loudnorm` to -14 LUFS,
libx264 `preset medium`, CRF 18, `max_bitrate_kbps: 16000`, AAC 192 kb/s.

| Duration | Scenes (kenburns / clips / mixed60) |
|---|---|
| 15 s | 3 / 5 / 4 |
| 30 s | 6 / 10 / 8 |
| 60 s | 12 / 20 / 15 |

The five `templates/*.json` presets should become an optional second suite (a planned `--suite templates` flag; not in the Appendix A harness yet), useful when a change
targets one template's features (for example the grain filter in `dark_folklore_story`). The main matrix
stays fixed across releases so numbers remain comparable.

### 3.1 Assets

Generated by `make_assets()` with seeded FFmpeg sources, so no binary files are committed and no network is
needed:

* 6 stills, 2160×3840 PNG: `testsrc2` + `hue` shift + `noise=alls=14:allf=u:all_seed=<n>`. The seeded grain
  gives photo-like entropy; plain test cards compress far better than real images and would under-report
  bitrate and encode time.
* 4 clips, 8 s, 30 fps, two 1920×1080 and two 1080×1920: `testsrc2` + temporal seeded noise, x264 CRF 20,
  encoded with `-threads 1` so the bytes do not depend on core count.
* Voiceover: pink noise (`seed=42`), band-passed and gated 2.6 s on / 1.4 s off. Music: synthesised tones, 64 s.

`env.json` stores a sha256 manifest of every asset. The bytes depend on the FFmpeg build, so manifests are
compared only between runs of the same image digest; a manifest change inside one digest means the
generator changed and the baseline must be re-recorded.

---

## 4. Procedure

1. Build or pull the image and record its digest (`docker image inspect --format '{{.Id}}'`).
2. Prepare the host: no other heavy workloads; on bare metal set the CPU governor to `performance`; record the
   CPU model (the harness does this).
3. Generate assets and timelines (first harness step; cached between runs in the output directory).
4. Validate every generated timeline with the Pydantic models before any timing starts (fail fast).
5. **Warm-up**: 1 untimed run of the first cell (fills page cache, loads fonts, initialises fontconfig).
6. **Measured runs**: `repeats` (default 5) of every cell, in an order shuffled with a fixed seed, so slow drift
   (thermal throttling, noisy neighbours) spreads across cells instead of hitting one.
7. After each run: `ffprobe` the output, optionally measure loudness, append one JSON line, delete the video
   (disk use stays flat; the temp work dir keeps `cmd.txt` and stderr for debugging).
8. Write `summary.csv` with median, min and max per cell.

Expected duration on 4 vCPU at 5 repeats: about 5 × the pilot total in §8 (16 min), so about 80 min. Use `--repeats 3` for
pull-request checks and 5 for release baselines.

---

## 5. Running it in Docker

### 5.1 Image

The benchmark runs in the **same image as the production worker** (TIMELINE_SPEC §5.5.5, `python:3.12-slim-trixie`
with FFmpeg 7.1, fonts and the package). Benchmarking a different FFmpeg build than the one you ship measures
the wrong thing.

### 5.2 Single container, whole matrix (default)

```bash
IMG=<image>@sha256:<digest>      # no image is published yet
docker run --rm \
  --cpus 4 --cpuset-cpus 0-3 --memory 8g --memory-swap 8g \
  --network none \
  -e CLIPFORGE_IMAGE_DIGEST="$IMG" \
  -v "$PWD/results/$(date -u +%Y%m%dT%H%M%SZ):/results" \
  "$IMG" python -m clipforge.bench --out /results --repeats 5 --warmup 1 --loudness-check
```

* `--cpuset-cpus` pins the cores so the scheduler cannot migrate work onto busy ones; `--cpus` caps CFS quota.
  Keep both equal to the worker's production limit.
* `--memory-swap` equal to `--memory` disables swap, so an undersized limit shows up as an OOM kill rather than as
  a slow, swapping run.
* `--network none` proves the benchmark needs nothing from the network.

### 5.3 One container per run (per-run cgroup memory)

For per-run `cgroup_memory_peak_mb` on kernels before 6.12, start a fresh container per cell and repeat:

```bash
for rep in 1 2 3 4 5; do for p in kenburns clips mixed60; do for d in 15 30 60; do
  docker run --rm --cpus 4 --cpuset-cpus 0-3 --memory 8g --memory-swap 8g --network none \
    -e CLIPFORGE_IMAGE_DIGEST="$IMG" -v "$PWD/results/run:/results" \
    "$IMG" python -m clipforge.bench --out /results --profiles $p --durations $d --repeats 1 --warmup 0
done; done; done
```

Assets are cached in `/results/assets_root`, so only the first container generates them. Each container
appends to the same `runs.jsonl`, and `summary.csv` is always rebuilt from every line in that file
(`--summarize-only` rebuilds it without rendering).

---

## 6. Output format

`results/<timestamp>/` contains:

| File | Content |
|---|---|
| `env.json` | `bench_version`, UTC time, CPU model, `nproc`, Python, first line of `ffmpeg -version`, kernel, image digest, cgroup `cpu.max` and `memory.max`, asset sha256 manifest, argv |
| `timelines/*.json` | The exact generated timelines (valid against the TIMELINE_SPEC schema) |
| `runs.jsonl` | One object per measured run (warm-ups excluded), fields from §2 plus `profile`, `target_s`, `repeat`, `T_s`, `fps` |
| `summary.csv` | Per cell: `n`, then median / min / max of `total_wall_s`, `realtime_factor`, `avg_cores`, `cpu_util_pct`, `peak_rss_mb`, `bitrate_kbps` |
| `work/<cell>_r<n>/` | `cmd.txt`, `pass1.stderr`, `pass2.stderr`, `subs.ass` for each run |

Example `runs.jsonl` line (from the pilot):

```json
{"profile": "clips", "target_s": 30, "repeat": 0, "warmup": false, "T_s": 30.0, "fps": 30, "pass1_wall_s": 1.127, "pass2_wall_s": 40.777, "compile_s": 0.105, "total_wall_s": 42.112, "realtime_factor": 0.7124, "cpu_s": 143.46, "avg_cores": 3.41, "cpu_util_pct": 85.2, "peak_rss_mb": 1792.9, "duration_s": 30.0, "size_bytes": 42964146, "bitrate_kbps": 11457.105, "video_kbps": 11255.088, "audio_kbps": 192.764, "frames": 900, "lufs_i": -14.0, "true_peak_dbtp": -3.7}
```

---

## 7. Analysis and regression gates

* Report the **median** per cell; show min–max as the spread. With 5 repeats a median is stable to a few per cent
  on a quiet host; the spread tells you whether it was quiet.
* Derive per-second costs, which are what capacity planning needs: `wall_per_content_s = total_wall_s / T_s` and
  `cpu_per_content_s = cpu_s / T_s`. If they are flat from 15 s to 60 s, cost is linear in length and
  `render_timeout()` can be a linear function, as WORKER_ARCHITECTURE §9 assumes.
* **Timeout factor**: `factor_30 = 1.5 × max(wall_per_content_s)` over the 30 fps cells, rounded up; same for 60 fps.
* **Container sizing**: `mem_limit = 1.5 × max(peak_rss_mb)` rounded up to the next GiB; `cpus` = the core count
  above which `realtime_factor` stops improving (run the matrix at 2, 4 and 8 cores once to find it).

CI gate against a baseline recorded on the same runner class and image digest family:

| Check | Fails when |
|---|---|
| Speed | median `total_wall_s` of any cell is > 10 % above baseline |
| Memory | max `peak_rss_mb` of any cell is > 15 % above baseline |
| Bitrate drift | median `bitrate_kbps` differs by > 5 % (signals an encoder or filter change; review, then re-baseline) |
| Correctness | `frames ≠ round(T_s × fps)`, `|duration_s − T_s| > 1/fps`, `lufs_i` outside -14 ± 0.5, or `true_peak_dbtp > -1.0` |

Shared CI runners are noisy; run the speed gate only on a dedicated runner, and run correctness checks everywhere.

---

## 8. Pilot results from drafting (not reproducible from this repository)

One repeat per cell, no warm-up, `--loudness-check`, run on the bare VM (no Docker daemon was available):
Intel Xeon @ 2.10 GHz, 4 vCPU, 15 GB RAM, FFmpeg 6.1.1 (Ubuntu build), Python 3.13, kernel 6.18. The
compiler that produced them was not kept, so treat the numbers as notes that guided the design. They have to be
measured again, with 5 repeats inside the pinned image (§4, §5), before anyone relies on them.

| Profile | T (s) | Wall (s) | Wall per content s | Realtime factor | CPU (s) | Avg cores | CPU util | Peak RSS (MiB) | Bitrate (Mb/s) | Frames | LUFS / TP (dBTP) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `kenburns` | 15 | 51.4 | 3.43 | 0.29 | 112 | 2.17 | 54 % | 1094 | 6.45 | 450 | -14.1 / -3.8 |
| `kenburns` | 30 | 95.8 | 3.19 | 0.31 | 209 | 2.18 | 55 % | 1622 | 7.01 | 899 (expected 900) | -14.0 / -3.7 |
| `kenburns` | 60 | 186.9 | 3.12 | 0.32 | 408 | 2.18 | 55 % | 2648 | 7.06 | 1799 (expected 1800) | -14.0 / -3.5 |
| `clips` | 15 | 23.8 | 1.59 | 0.63 | 80 | 3.35 | 84 % | 1212 | 9.96 | 450 | -14.1 / -3.8 |
| `clips` | 30 | 42.1 | 1.40 | 0.71 | 143 | 3.41 | 85 % | 1793 | 11.46 | 900 | -14.0 / -3.7 |
| `clips` | 60 | 89.3 | 1.49 | 0.67 | 313 | 3.51 | 88 % | 3012 | 11.42 | 1800 | -14.0 / -3.5 |
| `mixed60` | 15 | 62.2 | 4.15 | 0.24 | 156 | 2.50 | 62 % | 1137 | 11.73 | 900 | -14.1 / -3.8 |
| `mixed60` | 30 | 122.5 | 4.08 | 0.24 | 309 | 2.53 | 63 % | 1742 | 11.73 | 1800 | -14.0 / -3.7 |
| `mixed60` | 60 | 269.0 | 4.48 | 0.22 | 672 | 2.50 | 62 % | 2740 | 11.32 | 3600 | -14.0 / -3.5 |

What the pilot shows:

* **Cost is linear in length.** Wall time per content second is flat from 15 s to 60 s within each profile
  (Ken Burns 3.1–3.4, clips 1.4–1.6, mixed 60 fps 4.1–4.5). A linear `render_timeout()` is right. With the §7
  rule, `factor_30 = 1.5 × 3.43 ≈ 5.2`, which the default of 6 covers on this CPU; at 60 fps the measured 4.48
  needs `1.5 × 4.48 ≈ 6.7`, covered by the default's ×2 (12).
* **The loudness pass is cheap.** Pass 1 took 0.7–2.5 s, 1–3 % of the total; pass 2 is where the time goes.
* **Ken Burns does not fill the CPU.** Image timelines averaged 2.2 of 4 cores (55 %), because `zoompan` and the
  lanczos upscale run on one thread per scene; clip timelines reached 3.4–3.5 cores (85–88 %). Next measurement:
  two concurrent renders per 4-core container for image-heavy profiles (WORKER_ARCHITECTURE §3).
* **Peak memory grows with the number of scenes,** from about 1.1 GB at 15 s to 2.6–3.0 GB at 60 s, because
  one filtergraph opens every input at once and each supersampled image scene holds its own buffers. A 6 GB
  worker limit covers 60 s with headroom; for longer timelines, render in chunks of scenes or pre-render image
  scenes to intermediate files.
* **Bitrate stays under the cap.** 6.5–11.7 Mb/s with `max_bitrate_kbps: 16000`, so the cap never bound here;
  grainy footage is where it matters (TIMELINE_SPEC §5.6).
* **Loudness passes the gate everywhere:** -14.0 to -14.1 LUFS, true peak -3.5 to -3.8 dBTP.
* **The frame-count check caught a real bug.** `kenburns` 30 s and 60 s came out one frame short (899 and 1799
  frames). The cause was the `fps` filter dropping `zoompan`'s last frame; the same defect made the
  `dark_folklore_story` (1199 of 1200) and `stress_test_edge_cases` (641 of 642) renders one frame short.
  TIMELINE_SPEC §5.2 now specifies `d = D + 1` followed by `trim=end_frame=D`. After the fix, `kenburns` 30 s re-ran at 900 frames (94.4 s wall, 1621 MiB, otherwise unchanged), and `dark_folklore_story` and `stress_test_edge_cases` re-rendered at exactly 1200 and 642 frames.

---

## Appendix A — `bench/run_bench.py` (cannot run yet)

To become `clipforge/bench/__main__.py`. It is kept here, and not as a file, because it calls functions of the earlier
compiler (`build`, `parse_loudnorm_json`, `encode_args`) that `clipforge.compiler` does not have.

```python
#!/usr/bin/env python3
"""clipforge-pipeline render benchmark (reference implementation for BENCHMARK_PLAN.md).

Usage:
  python bench/run_bench.py --out results/ [--durations 15 30 60] [--profiles kenburns clips mixed60]
                            [--repeats 5] [--warmup 1] [--loudness-check]
Writes results/runs.jsonl (one line per measured run), results/summary.csv and results/env.json.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import platform
import random
import resource
import shlex
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

try:  # installed package layout
    from clipforge import compiler as C
    from clipforge import models as M
except ImportError:  # flat layout used while drafting the spec
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import compile as C  # type: ignore
    import clipforge_models as M  # type: ignore

BENCH_VERSION = "1"
WORDS = ("render every frame at full resolution then let the encoder decide how many bits each "
         "scene deserves while captions stay inside the safe zone").split()


# ---------------------------------------------------------------- assets (deterministic)
def ff(args: list[str]) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args], check=True)


def make_assets(root: Path) -> dict[str, str]:
    """Generate the synthetic asset pack. Every generator is seeded, so the bytes depend only on the
    FFmpeg build; the manifest of sha256 sums is stored with each result set."""
    a = root / "assets" / "bench"
    a.mkdir(parents=True, exist_ok=True)
    jobs = []
    for i in range(6):  # 2160x3840 stills with seeded grain: photo-like entropy, not flat test cards
        jobs.append((a / f"still_{i}.png", ["-f", "lavfi", "-i", f"testsrc2=s=2160x3840:d=1",
                     "-vf", f"hue=h={i * 60},noise=alls=14:allf=u:all_seed={1000 + i}", "-frames:v", "1"]))
    for i, size in enumerate(["1920x1080", "1080x1920", "1920x1080", "1080x1920"]):
        jobs.append((a / f"clip_{i}.mp4", ["-f", "lavfi", "-i", f"testsrc2=s={size}:r=30:d=8",
                     "-vf", f"hue=h={i * 45},noise=alls=10:allf=t+u:all_seed={2000 + i}",
                     "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-threads", "1"]))
    jobs.append((a / "voiceover.wav", ["-f", "lavfi", "-i", "anoisesrc=color=pink:a=0.6:d=64:r=48000:seed=42",
                 "-af", "bandpass=f=900:width_type=h:w=1800,volume='if(lt(mod(t,4),2.6),1,0)':eval=frame,"
                        "volume=6dB,aformat=channel_layouts=mono"]))
    expr = "0.18*sin(2*PI*110*t)+0.12*sin(2*PI*164.8*t)+0.25*sin(2*PI*55*t)*exp(-12*mod(t,0.6))"
    jobs.append((a / "music.wav", ["-f", "lavfi", "-i", f"aevalsrc='{expr}|{expr}':s=48000:d=64"]))
    manifest = {}
    for path, args in jobs:
        if not path.exists():
            ff([*args, str(path)])
        manifest[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return manifest


# ---------------------------------------------------------------- timelines
def words_track(T: float, start: float = 0.3, step: float = 0.36, per_seg: int = 6) -> list[dict]:
    segs, t, k = [], start, 0
    while t + step * 2 < T - 0.2:
        words = []
        for _ in range(per_seg):
            if t + step > T - 0.2:
                break
            words.append({"text": WORDS[k % len(WORDS)], "start": round(t, 3), "end": round(t + step - 0.04, 3)})
            t += step
            k += 1
        segs.append({"start": words[0]["start"], "end": words[-1]["end"], "words": words})
        t += 0.3
    return segs


def make_timeline(profile: str, target_s: int) -> dict:
    fps = 60 if profile.endswith("60") else 30
    if profile == "kenburns":
        scene_len, t_len, ttype = 5.0, 0.5, "fade"
    elif profile == "clips":
        scene_len, t_len, ttype = 3.0, 0.0, "cut"
    elif profile == "mixed60":
        scene_len, t_len, ttype = 4.0, 0.3, "slideleft"
    else:
        raise ValueError(profile)
    n = max(2, math.ceil(target_s / scene_len))
    # n*d - (n-1)*t = target, d quantised to whole frames; the last scene absorbs the rounding
    d = round((target_s + (n - 1) * t_len) / n * fps) / fps
    durs = [d] * (n - 1) + [round((target_s + (n - 1) * t_len - d * (n - 1)) * fps) / fps]
    scenes = []
    for i, dur in enumerate(durs):
        sid = f"s{i:02d}"
        use_image = profile == "kenburns" or (profile == "mixed60" and i % 2 == 0)
        if use_image:
            z0, z1 = (1.0, 1.12) if i % 2 == 0 else (1.12, 1.0)
            scenes.append({"id": sid, "type": "image", "src": f"assets/bench/still_{i % 6}.png", "duration": dur,
                           "motion": {"zoom_start": z0, "zoom_end": z1, "easing": "ease_in_out", "supersample": 4}})
        else:
            scenes.append({"id": sid, "type": "video", "src": f"assets/bench/clip_{i % 4}.mp4", "duration": dur,
                           "fit": "cover" if i % 4 in (1, 3) else "blur_pad"})
    transitions = [{"from_scene": scenes[i]["id"], "to_scene": scenes[i + 1]["id"], "type": ttype,
                    "duration": t_len} for i in range(n - 1)]
    return {
        "schema_version": "1.0",
        "project": {"id": f"bench-{profile}-{target_s}s", "title": f"bench {profile} {target_s}s"},
        "canvas": {"width": 1080, "height": 1920, "fps": fps},
        "audio_tracks": [
            {"id": "vo", "role": "voiceover", "src": "assets/bench/voiceover.wav"},
            {"id": "music", "role": "music", "src": "assets/bench/music.wav", "gain_db": -8, "loop": True,
             "fade_out": 1.0, "ducking": {"under": ["vo"]}},
        ],
        "scenes": scenes,
        "transitions": transitions,
        "subtitles": {"enabled": True, "mode": "word_pop" if fps == 60 else "karaoke_fill",
                      "segments": words_track(float(target_s))},
        "export_preset": {"name": f"bench_{fps}", "crf": 18, "preset": "medium",
                          "level": "4.2" if fps == 60 else "4.1", "max_bitrate_kbps": 16000},
    }


# ---------------------------------------------------------------- measurement
def cgroup_read(name: str) -> int | None:
    p = Path("/sys/fs/cgroup") / name
    try:
        txt = p.read_text()
    except OSError:
        return None
    if name == "cpu.stat":
        return int(dict(line.split() for line in txt.splitlines())["usage_usec"])
    return int(txt.split()[0])


def timed(cmd: list[str], stderr_path: Path) -> dict:
    """Run one ffmpeg process; wall time from perf_counter, CPU and peak RSS from wait4() rusage."""
    with open(stderr_path, "w") as err:
        t0 = time.perf_counter()
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=err)
        _, status, ru = os.wait4(proc.pid, 0)
        wall = time.perf_counter() - t0
    proc.returncode = os.waitstatus_to_exitcode(status)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg rc={proc.returncode}: {stderr_path.read_text()[-2000:]}")
    return {"wall_s": wall, "user_s": ru.ru_utime, "sys_s": ru.ru_stime, "maxrss_kb": ru.ru_maxrss}


def ffprobe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries",
                          "format=duration,bit_rate,size:stream=codec_type,bit_rate,nb_frames,avg_frame_rate",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    j = json.loads(out)
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    a = next((s for s in j["streams"] if s["codec_type"] == "audio"), {})
    return {"duration_s": float(j["format"]["duration"]), "size_bytes": int(j["format"]["size"]),
            "bitrate_kbps": int(j["format"]["bit_rate"]) / 1000, "video_kbps": int(v.get("bit_rate", 0)) / 1000,
            "audio_kbps": int(a.get("bit_rate", 0)) / 1000, "frames": int(v.get("nb_frames", 0))}


def loudness(path: Path) -> dict:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-i", str(path), "-map", "0:a",
                        "-af", "ebur128=peak=true", "-f", "null", "-"], capture_output=True, text=True)
    tail = r.stderr[r.stderr.rfind("Summary:"):]
    get = lambda key: float(tail.split(key)[1].split()[0])  # noqa: E731
    return {"lufs_i": get("I:"), "true_peak_dbtp": get("Peak:")}


def run_once(tl_path: Path, root: Path, work: Path, out: Path) -> dict:
    tl = M.Timeline.model_validate_json(tl_path.read_text())
    work.mkdir(parents=True, exist_ok=True)
    cg_mem0, cg_cpu0 = cgroup_read("memory.peak"), cgroup_read("cpu.stat")
    t_start = time.perf_counter()
    inputs, graph, T, _ = C.build(tl, root, work, None, audio_only=True)
    cmd1 = ["ffmpeg", "-hide_banner", "-nostdin", "-y", *sum(inputs, []), "-filter_complex", graph,
            "-map", "[aout]", "-f", "null", "-"]
    p1 = timed(cmd1, work / "pass1.stderr")
    m = C.parse_loudnorm_json((work / "pass1.stderr").read_text())
    if m["input_i"] in ("-inf", "inf") or float(m["input_i"]) < -70:
        m = {"skip": True}
    t_compile = time.perf_counter()
    inputs, graph, T, _ = C.build(tl, root, work, m)
    cmd2 = ["ffmpeg", "-hide_banner", "-nostdin", "-y", *sum(inputs, []), "-filter_complex", graph,
            *C.encode_args(tl, T), str(out)]
    (work / "cmd.txt").write_text(shlex.join(cmd2))
    p2 = timed(cmd2, work / "pass2.stderr")
    total = time.perf_counter() - t_start
    cpu = p1["user_s"] + p1["sys_s"] + p2["user_s"] + p2["sys_s"]
    res = {
        "T_s": T, "fps": tl.canvas.fps,
        "pass1_wall_s": round(p1["wall_s"], 3), "pass2_wall_s": round(p2["wall_s"], 3),
        "compile_s": round(t_compile - t_start - p1["wall_s"], 3), "total_wall_s": round(total, 3),
        "realtime_factor": round(T / total, 4),
        "cpu_s": round(cpu, 2), "avg_cores": round(cpu / total, 2),
        "cpu_util_pct": round(100 * cpu / total / os.cpu_count(), 1),
        "peak_rss_mb": round(max(p1["maxrss_kb"], p2["maxrss_kb"]) / 1024, 1),
    }
    cg_mem1, cg_cpu1 = cgroup_read("memory.peak"), cgroup_read("cpu.stat")
    if cg_mem1 is not None:
        res["cgroup_memory_peak_mb"] = round(cg_mem1 / 2**20, 1)  # container-wide; see BENCHMARK_PLAN §4.2
    if cg_cpu0 is not None and cg_cpu1 is not None:
        res["cgroup_cpu_s"] = round((cg_cpu1 - cg_cpu0) / 1e6, 2)
    res.update(ffprobe(out))
    return res


def environment() -> dict:
    cpu_model = next((ln.split(":", 1)[1].strip() for ln in Path("/proc/cpuinfo").read_text().splitlines()
                      if ln.startswith("model name")), platform.processor())
    ffv = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True).stdout.splitlines()[0]
    return {"bench_version": BENCH_VERSION, "utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "cpu_model": cpu_model, "nproc": os.cpu_count(), "python": platform.python_version(),
            "ffmpeg": ffv, "kernel": platform.release(), "image_digest": os.environ.get("CLIPFORGE_IMAGE_DIGEST"),
            "cpu_limit": cgroup_read("cpu.max") if Path("/sys/fs/cgroup/cpu.max").exists() else None,
            "mem_limit_bytes": cgroup_read("memory.max") if Path("/sys/fs/cgroup/memory.max").exists() else None}


def write_summary(out_dir: Path) -> None:
    """Aggregate every line of runs.jsonl (also lines appended by other containers, see §5.3)."""
    rows = [json.loads(ln) for ln in (out_dir / "runs.jsonl").read_text().splitlines() if ln.strip()]
    cells = sorted({(r["profile"], r["target_s"]) for r in rows})
    keys = ["total_wall_s", "realtime_factor", "avg_cores", "cpu_util_pct", "peak_rss_mb", "bitrate_kbps"]
    with open(out_dir / "summary.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["profile", "target_s", "n"] + [f"{k}_{s}" for k in keys for s in ("median", "min", "max")])
        for p, d in cells:
            rs = [r for r in rows if r["profile"] == p and r["target_s"] == d]
            line = [p, d, len(rs)]
            for k in keys:
                vals = [r[k] for r in rs]
                line += [round(statistics.median(vals), 3), min(vals), max(vals)]
            w.writerow(line)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--durations", type=int, nargs="+", default=[15, 30, 60])
    ap.add_argument("--profiles", nargs="+", default=["kenburns", "clips", "mixed60"])
    ap.add_argument("--repeats", type=int, default=5)
    ap.add_argument("--warmup", type=int, default=1)
    ap.add_argument("--loudness-check", action="store_true")
    ap.add_argument("--seed", type=int, default=7, help="shuffles run order reproducibly")
    ap.add_argument("--summarize-only", action="store_true", help="rebuild summary.csv from runs.jsonl")
    args = ap.parse_args()
    if args.summarize_only:
        write_summary(args.out)
        return

    args.out.mkdir(parents=True, exist_ok=True)
    root = args.out / "assets_root"
    manifest = make_assets(root)
    env = environment() | {"asset_manifest": manifest, "argv": sys.argv[1:]}
    (args.out / "env.json").write_text(json.dumps(env, indent=2))

    cells = [(p, d) for p in args.profiles for d in args.durations]
    for p, d in cells:
        tl = make_timeline(p, d)
        M.Timeline.model_validate(tl)  # fail fast on an invalid generated timeline
        (args.out / "timelines").mkdir(exist_ok=True)
        (args.out / "timelines" / f"{p}_{d}s.json").write_text(json.dumps(tl, indent=2))

    plan = [(p, d, r) for r in range(args.repeats) for p, d in cells]
    random.Random(args.seed).shuffle(plan)  # interleave cells so thermal drift spreads evenly
    warm = [(p, d, -1 - w) for w in range(args.warmup) for p, d in cells[:1]]
    with open(args.out / "runs.jsonl", "a") as jl:
        for p, d, rep in warm + plan:
            tl_path = args.out / "timelines" / f"{p}_{d}s.json"
            out = args.out / "renders" / f"{p}_{d}s_r{rep}.mp4"
            out.parent.mkdir(exist_ok=True)
            res = run_once(tl_path, root, args.out / "work" / f"{p}_{d}s_r{rep}", out)
            if args.loudness_check:
                res |= loudness(out)
            row = {"profile": p, "target_s": d, "repeat": rep, "warmup": rep < 0, **res}
            print(json.dumps(row), flush=True)
            if rep >= 0:
                jl.write(json.dumps(row) + "\n")
                jl.flush()
            out.unlink(missing_ok=True)  # keep disk use flat; the measurement is in the row

    write_summary(args.out)

if __name__ == "__main__":
    main()
```
