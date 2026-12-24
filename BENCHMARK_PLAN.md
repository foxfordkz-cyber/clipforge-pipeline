# clipforge-pipeline: Benchmark

Sections 1 to 3 describe a benchmark that exists and has been run. **Section 4 is a plan: nothing in it has been
built or measured.** Companion docs: `TIMELINE_SPEC.md`, `WORKER_ARCHITECTURE.md`.

## 1. Results

2026-12-23, commit `940dcfa`, GitHub-hosted ubuntu26, image 20261214.36.1, 4 × AMD EPYC 9V74 80-Core Processor, 15.6 GiB RAM, FFmpeg 8.0.1-3ubuntu2, [run](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51316576882). Median of 5 runs, with the lowest and the highest in brackets.

| Case | Video, s | Scenes | Render time, s | Speed | Loudness pass, s | CPU cores used | Peak memory, MiB | File, MB |
|---|---|---|---|---|---|---|---|---|
| demo | 12.7 | 4 | 26.4 (26.2–26.5) | 0.48× | 0.50 (0.50–0.51) | 2.7 | 1072 (1042–1084) | 9.14 |
| 15 s | 15 | 4 | 30.3 (30.3–30.5) | 0.49× | 0.58 (0.57–0.58) | 2.7 | 1079 (1051–1130) | 10.72 |
| 30 s | 30 | 8 | 61.5 (61.3–61.7) | 0.49× | 1.06 (1.05–1.07) | 2.8 | 1525 (1490–1558) | 22.34 |
| 60 s | 60 | 16 | 123.5 (123.2–123.6) | 0.49× | 2.01 (2.01–2.03) | 2.8 | 2446 (2396–2514) | 45.31 |
| 30 s, veryfast | 30 | 8 | 51.3 (51.3–51.7) | 0.58× | 1.06 (1.05–1.06) | 2.1 | 1326 (1247–1381) | 22.05 |
| picture | 10 | 1 | 25.9 (25.8–26.1) | 0.39× | 0.42 (0.41–0.42) | 2.4 | 699 (698–700) | 10.78 |
| picture, supersample 2 | 10 | 1 | 17.8 (17.8–17.9) | 0.56× | 0.42 (0.42–0.43) | 3.2 | 646 (644–649) | 10.85 |
| clip | 10 | 1 | 17.4 (17.2–17.5) | 0.58× | 0.42 (0.42–0.42) | 3.6 | 664 (663–665) | 10.58 |
| colour | 10 | 1 | 3.4 (3.4–3.4) | 2.94× | 0.42 (0.42–0.42) | 2.9 | 579 (577–579) | 0.28 |

| x264 preset, same 30 s video | Render time, s | File, MB | SSIM against a near-lossless render (1 = identical) |
|---|---|---|---|
| `medium` | 61.5 (61.3–61.7) | 22.34 | 0.9851 |
| `veryfast` | 51.3 (51.3–51.7) | 22.05 | 0.9795 |

GitHub deletes the logs and files of a run after 90 days, so every single render is also stored in
[`benchmarks/results/`](benchmarks/results/).

**The CPU decides more than anything else here.** GitHub gives the same runner type different CPUs. The first
five runs, all within three hours, got three of them:

| Case, render time in s | EPYC 9V74 (table above) | Xeon Platinum 8573C | EPYC 9V45 |
|---|---|---|---|
| demo | 26.4 (26.2–26.5) | 23.6 (23.2–23.7) | 18.0 (17.6–18.6) |
| 15 s | 30.3 (30.3–30.5) | 27.0 (26.7–27.2) | 20.6 (20.4–21.2) |
| 30 s | 61.5 (61.3–61.7) | 54.8 (54.2–55.4) | 41.8 (41.4–42.8) |
| 60 s | 123.5 (123.2–123.6) | 109.9 (109.5–110.8) | 84.5 (82.8–86.5) |
| 30 s, veryfast | 51.3 (51.3–51.7) | 43.1 (42.7–43.8) | 36.2 (35.6–37.4) |
| picture | 25.9 (25.8–26.1) | 21.1 (21.0–21.2) | 19.8 (19.5–20.3) |
| picture, supersample 2 | 17.8 (17.8–17.9) | 16.5 (16.5–16.6) | 11.2 (10.8–11.3) |
| clip | 17.4 (17.2–17.5) | 16.9 (16.9–17.1) | 10.8 (10.3–10.9) |
| colour | 3.4 (3.4–3.4) | 3.1 (3.1–3.1) | 2.2 (2.1–2.2) |
| Run and commit | [run](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51316576882), `940dcfa` | [run](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51323606993), `fdfc5c6` | [run](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51330468232), `a8289b7` |

The renderer is the same in all of these commits. The other two of the five had the EPYC 9V45 as well: [the first run](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51312349025) (`25ccd89`,
only the first five cases) and [the fifth](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51335782707) (`c269685`). Between these three runs the median of a case differs by up to
8 %, although the CPU is the same. **So a difference of less than about 10 % between two runs means nothing.**

Inside one run the slowest and the fastest render of a case are at most 3 % apart on the first two CPUs and up to 8 % on the
EPYC 9V45. Peak memory varies more, by about 10 %.

### What they say

* **Rendering is slower than playing.** A second of the demo takes 1.4 to 2.1 seconds on 4 vCPUs, depending on the CPU.
* **Time grows in step with length.** 15, 30 and 60 seconds of video all cost 2.0 to 2.1 seconds per second (EPYC 9V74).
* **Pictures with pan and zoom are the slow part.** 10 seconds of one picture take 25.9 s, of a clip 17.4 s, of a plain
  colour 3.4 s (EPYC 9V74). The filters of a picture scene run on one core while the others wait for them: FFmpeg's `zoompan` reads a
  frame of 4320x7680 pixels for every frame it makes. In a [separate test](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51319100824)
  (6 seconds of the same picture, EPYC 9V45, median of 3) the whole render took 13.1 s and the filters alone 11.0 s, of
  which the vignette was about 3 s.
* **`supersample: 2` renders a picture scene in 22 to 43 % less time,** depending on the CPU. It also doubles the steps in which a slow zoom moves
  (`TIMELINE_SPEC.md` 5.2). How visible that is has not been checked.
* **`veryfast` gains little.** It saved 10 to 21 % of the time in the five runs, the file stays about the same size, and the picture is
  further from the original. In picture scenes the render waits for the filters, not for x264.
* **The extra loudness pass is almost free.** It takes 1 to 2 % of the time of a video with several scenes, so speed is
  no reason to set `two_pass: false`.
* **Memory grows with the number of scenes,** by 110 to 120 MiB for each one in this mix. FFmpeg opens every scene when it
  starts and keeps the upscaled pictures until their turn comes. In [another test](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51316708546),
  with one render each, a picture added about 150 MiB, a clip 90 MiB and a plain colour 10 MiB.

**Tried and dropped:** converting a picture to its final pixel format before the effects, not after, so that the vignette
has fewer colour samples to work on. A small test on one CPU made a picture scene 19 % faster. A comparison with five
runs of each version on another CPU, a Xeon 6975P-C, made it 30 % slower, the demo 11 % and `dark_folklore_story` 20 %
slower, and graded colours shifted a little ([run](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51322223837)). Why the two disagree is not known.

## 2. How it is measured

[`benchmarks/render_benchmark.py`](benchmarks/render_benchmark.py) runs the `clipforge render` command, the same
one a user types, and reads what the Linux kernel counted for it.

| Column | Meaning |
|---|---|
| Render time | Wall time of the whole command: Python start, file checks, all FFmpeg runs |
| Speed | Video length divided by the median render time. 1× means as fast as it plays |
| Loudness pass | The first FFmpeg pass, which only measures the sound. Timed on its own, right after each render |
| CPU cores used | CPU time of all processes divided by render time |
| Peak memory | Highest resident memory of FFmpeg (`ru_maxrss` from `wait4`). FFmpeg runs as one process at a time: the loudness pass, the parts of a long video and the run that joins them follow one another. Python, which waits for them, is not included |
| File | Size of the MP4. 1 MB is 1,000,000 bytes |

Each cell is the median of all runs. The brackets hold the lowest and the highest run.

**Cases.** `demo` is [`examples/demo/timeline.json`](examples/demo/timeline.json): 1080x1920 at 30 fps, two still
pictures with pan and zoom, one clip with blurred bars, one plain colour, three transitions, captions, music that
ducks under a bell, x264 `medium` at CRF 20 with a limit of 8,000 kbit/s. The 15, 30 and 60 second cases repeat those
four scenes once, twice and four times and stretch them to the exact length. `veryfast` is the 30 second case with
another x264 preset. `picture`, `clip` and `colour` are 10 seconds of a single scene of the demo without captions; the
picture has a vignette. All pictures and sounds come from FFmpeg's own generators, so nothing is downloaded.

**Quality.** The two presets are compared with a render of the same video at CRF 1, which is nearly lossless. SSIM is a
measure of how similar two pictures are; it says little about how good a video looks.

**Order.** One render that does not count, then case after case, five times over. A slow minute of the machine
therefore does not hit one case only. A render with a wrong number of frames stops the benchmark.

### Run it yourself

On GitHub: Actions, `benchmark`, Run workflow. The results are on the page of the run and in its
`benchmark-results` artifact. The workflow also runs on pull requests that change the benchmark; other pull requests
do not wait for it.

On a Linux machine with FFmpeg and the DejaVu fonts:

```bash
python -m pip install -e .
python benchmarks/render_benchmark.py                          # every case, 5 times each
python benchmarks/render_benchmark.py --cases demo --runs 1    # a quick look
```

It writes `results.json`, with every single run, and `results.md` to `bench-results/`.

To compare two versions, also for quality (Actions does the same in the `compare` jobs; `before` is a commit, tag or branch):

```bash
python -m pip install -e ".[dev]"
git worktree add ../before 3410024
python benchmarks/compare_versions.py ../before                             # every case, 5 times each
python benchmarks/compare_versions.py ../before --cases demo --runs 1       # a quick look
```

It writes `compare.json` and `compare.md`. A failed render of the old version is counted and repeated; a failed render of the
new one ends the comparison. The templates need the Inter font as well.

## 3. What these numbers do not say

* **Other machines.** Even two GitHub runners differ by a third, see above. Compare two versions of the code only on the
  same machine, best in the same run.
* **Real footage.** The pictures are generated. Camera footage is noisier, so expect larger files and slower
  encoding.
* **Other timelines.** `supersample` above 4, large source files and videos longer than a minute have not been measured.
  60 fps and film grain have only been measured in the templates, in the comparison in section 1.
* **Several renders at once**, and a container with limited memory or CPU, have not been measured.
* **Windows and macOS** have not been measured.

## 4. Plan (not built, not measured)

### 4.1 More cases

| Case | What it would show |
|---|---|
| Many clips with hard cuts, `cover` and `blur_pad` | Decoding, blur, and joining with `concat` |
| The same scenes at 30 and 60 fps | What twice the frames cost |
| Two renders at the same time on 4 cores | Whether a worker should run more than one job |

### 4.2 In the worker's container

There is no Docker image yet. When there is one, measure in that image, because another FFmpeg build has another speed:

```bash
docker run --rm --network none --cpus 4 --cpuset-cpus 0-3 --memory 8g --memory-swap 8g \
  -v "$PWD/results:/results" <image>@sha256:<digest> python benchmarks/render_benchmark.py -o /results
```

`--cpuset-cpus` keeps the work on the same cores. `--memory-swap` equal to `--memory` turns swap off, so a limit that
is too low ends the render instead of slowing it down. `--network none` proves that nothing is downloaded.

### 4.3 Settings that should follow from measurements

* **Timeout.** `render_timeout()` allows 120 s plus 6 s per second of video, and twice that at 60 fps. The slowest case above
  needs 2.6 s per second of video. In the comparison linked above, `dark_folklore_story` (40 s, six pictures
  with grade, vignette and film grain) needed 2.7 s per second on a CPU that is faster than that one. 60 fps has not been
  measured. So the factor is not calibrated yet.
* **Memory limit of a worker.** 1.5 times the highest peak of the longest timeline it accepts.

### 4.4 A check that fails when rendering gets slower

It needs a machine of its own, because shared runners vary too much. Proposed limits against a stored result
from the same machine: render time 10 % higher, peak memory 15 % higher, file size 5 % different.
