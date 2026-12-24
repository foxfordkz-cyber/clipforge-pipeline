# clipforge-pipeline: Benchmark

Sections 1 to 3 describe a benchmark that exists and has been run. **Section 4 is a plan: nothing in it has been
built or measured.** Companion docs: `TIMELINE_SPEC.md`, `WORKER_ARCHITECTURE.md`.

## 1. Results

2026-12-24, commit `27f2ea9`, GitHub-hosted ubuntu26, image 20261214.36.1, 4 × INTEL(R) XEON(R) PLATINUM 8573C, 15.6 GiB RAM, FFmpeg 8.0.1-3ubuntu2, [run](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51558320388). Median of 5 runs, with the lowest and the highest in brackets.

| Case | Video, s | Scenes | Render time, s | Speed | Loudness pass, s | CPU cores used | Peak memory, MiB | File, MB |
|---|---|---|---|---|---|---|---|---|
| demo | 12.7 | 4 | 16.0 (15.9–16.1) | 0.79× | 0.35 (0.34–0.36) | 3.4 | 1074 (1033–1075) | 9.47 |
| 15 s | 15 | 4 | 18.4 (18.4–18.5) | 0.82× | 0.40 (0.40–0.41) | 3.4 | 1071 (1030–1084) | 10.97 |
| 30 s | 30 | 8 | 38.8 (38.5–39.0) | 0.77× | 0.73 (0.71–0.73) | 3.3 | 1169 (1166–1169) | 23.13 |
| 60 s | 60 | 16 | 78.1 (77.7–78.4) | 0.77× | 1.34 (1.31–1.37) | 3.3 | 1166 (1165–1169) | 47.15 |
| 30 s, veryfast | 30 | 8 | 25.5 (25.0–25.8) | 1.18× | 0.70 (0.70–0.74) | 2.6 | 932 (931–934) | 22.75 |
| picture | 10 | 1 | 12.8 (12.7–12.8) | 0.78× | 0.29 (0.29–0.30) | 3.4 | 714 (712–715) | 10.77 |
| picture, supersample 2 | 10 | 1 | 11.7 (11.7–11.8) | 0.85× | 0.30 (0.30–0.32) | 3.4 | 643 (643–645) | 10.85 |
| clip | 10 | 1 | 14.3 (14.2–14.4) | 0.70× | 0.30 (0.29–0.30) | 3.6 | 672 (671–674) | 10.58 |
| colour | 10 | 1 | 2.7 (2.6–2.7) | 3.74× | 0.30 (0.29–0.30) | 2.9 | 586 (586–587) | 0.28 |

| x264 preset, same 30 s video | Render time, s | File, MB | SSIM against a near-lossless render (1 = identical) |
|---|---|---|---|
| `medium` | 38.8 (38.5–39.0) | 23.13 | 0.9858 |
| `veryfast` | 25.5 (25.0–25.8) | 22.75 | 0.9804 |

GitHub deletes the logs and files of a run after 90 days, so every single render is also stored in
[`benchmarks/results/`](benchmarks/results/).

### What they say

* **Rendering with x264 `medium` is slower than playing.** A second of the demo takes 1.1 to 1.3 seconds on 4 vCPUs, depending on the CPU.
* **Time grows in step with length.** 15, 30 and 60 seconds of video all cost 1.2 to 1.3 seconds per second (Xeon 8573C).
* **Memory stops growing with length.** 30 and 60 seconds need the same, because a long video is rendered in parts and FFmpeg
  opens only the pictures and clips of one part. More pictures at a time still cost more: `stress_test_edge_cases` below
  has the highest peak, 1.8 GiB.
* **A picture with pan and zoom costs about as much as a clip:** 12.8 and 14.3 s for 10 seconds, a plain colour 2.7 s.
* **`supersample: 2` renders a picture scene in about 10 % less time.** It also doubles the steps in which a slow zoom moves
  (`TIMELINE_SPEC.md` 5.2). How visible that is has not been checked.
* **`veryfast` saves about a third of the time.** The file stays about the same size, and the picture is further from the original.
* **The extra loudness pass is almost free.** It takes about 2 % of the time, so speed is no reason to set `two_pass: false`.

### Compared with the version before

Commit `27f2ea9` against `3410024`, [run](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51558320388), every case 5 times, both versions in turns on the same machine.
The rows come from different machines, so compare inside a row only. Median, with the lowest and the highest in brackets.

| Case | CPU | Before, s | After, s | Time | Memory, MiB | File, MB |
|---|---|---|---|---|---|---|
| demo | Xeon 6975P-C | 18.3 (18.1–18.6) | 14.4 (14.3–14.7) | −21% | 1083 → 1056 | 9.13 → 9.46 |
| 15 s | Xeon 6975P-C | 21.0 (21.0–21.4) | 16.5 (16.4–16.6) | −21% | 1137 → 1071 | 10.55 → 10.95 |
| colour | Xeon 6975P-C | 2.4 (2.4–2.4) | 2.4 (2.4–2.4) | 0% | 587 → 587 | 0.28 → 0.28 |
| 30 s | EPYC 9V74 | 49.2 (49.0–49.4) | 39.7 (39.7–39.8) | −19% | 1536 → 1171 | 22.31 → 23.22 |
| 30 s, veryfast | EPYC 9V74 | 41.5 (41.2–41.8) | 29.3 (28.9–29.5) | −29% | 1344 → 937 | 22.03 → 22.70 |
| 60 s | Xeon 6975P-C | 85.6 (84.3–86.7) | 70.4 (70.1–71.2) | −18% | 2456 → 1168 | 45.35 → 47.15 |
| picture | Xeon 6975P-C | 16.9 (16.5–17.3) | 11.8 (11.5–12.2) | −30% | 706 → 712 | 10.75 → 10.79 |
| picture, supersample 2 | Xeon 6975P-C | 12.7 (12.4–13.0) | 10.6 (10.3–10.8) | −17% | 656 → 645 | 10.86 → 10.85 |
| clip | Xeon 6975P-C | 13.0 (12.6–13.2) | 13.1 (12.6–13.2) | +1% | 672 → 672 | 10.59 → 10.58 |
| picture, graded | EPYC 9V45 | 17.4 (17.4–17.7) | 10.1 (10.0–10.3) | −42% | 701 → 740 | 10.80 → 10.88 |
| picture, contain | EPYC 9V45 | 10.9 (10.7–11.0) | 10.1 (9.9–10.5) | −7% | 650 → 835 | 2.71 → 2.68 |
| picture, blur_pad | EPYC 9V45 | 11.4 (11.2–11.5) | 11.0 (10.7–11.1) | −4% | 1018 → 1363 | 3.27 → 3.30 |
| picture, not moving | EPYC 9V45 | 15.1 (14.9–15.1) | 4.0 (4.0–4.1) | −73% | 897 → 605 | 5.14 → 5.18 |
| dark_folklore_story | EPYC 7763 | 147.8 (147.2–148.6) | 125.6 (125.5–127.3) | −15% | 1577 → 1092 | 82.46 → 82.38 |
| educational_explainer | EPYC 9V74 | 41.4 (41.2–41.6) | 27.3 (27.1–27.5) | −34% | 1243 → 1225 | 7.98 → 8.01 |
| stress_test_edge_cases | EPYC 9V74 | 33.1 (32.7–33.2) | 17.3 (17.2–17.3) | −48% | 2090 → 1847 | 3.76 → 3.70 |
| tech_repo_demo | EPYC 9V45 | 46.0 (45.4–46.9) | 30.6 (30.0–31.0) | −33% | 1492 → 1528 | 7.85 → 8.01 |
| travel_cinematic_broll | EPYC 7763 | 37.5 (37.1–37.7) | 37.3 (37.2–37.9) | 0% | 2042 → 1231 | 23.12 → 23.58 |

* **What got worse.** `contain` and `blur_pad` pictures need more memory than before, and a long video gets a file that
  is 4 % larger. A clip is as fast as before.
* **The picture.** Every video has the same number of frames as before, all of them on time. Compared frame by frame at CRF 1 and
  without film grain, the mean SSIM is 0.98 or higher in every case but one. The exception is the 30 second case, with 0.954 and a worst
  frame of 0.677 at 10.97 s: the old version showed some scenes one frame late, because the rounding of its transitions added up.
  Against the old version with only this corrected, the worst frame of that case is 0.989 ([run](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51545432612)).
* **The sound.** The same length to the sample. Single samples differ, but so do two runs of the old version:
  FFmpeg's `sidechaincompress` does not give the same result twice ([test](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51542079858)).
* **The bitrate limit.** The buffer of a player never gets emptier than 23 %, as with the old version.
* **FFmpeg crashed** in 1 of the renders with the old version, `tech_repo_demo`. It was repeated.

**The length of a part.** 15 seconds is a compromise ([run](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51402258912), a version before the final one, EPYC 9V74, 2 renders each):

| 60 s video | Render time, s | Peak memory, MiB | File, MB |
|---|---|---|---|
| Old version | 110.6 | 2526 | 45.33 |
| In one run | 86.9 | 1880 | 45.64 |
| Parts of 20 s | 89.8 | 1196 | 46.25 |
| Parts of 15 s | 90.5 | 1012 | 46.57 |
| Parts of 10 s | 91.3 | 900 | 46.67 |

Rendering two parts at the same time saved 8 % of the time of the 60 s video and needed twice the memory ([run](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51399936480), one render each), so they follow one another.
A video with more than five pictures and clips is cut into shorter parts. That keeps the memory of `tech_repo_demo` at 1528 instead of 2012 MiB and costs
4 % of its time ([run](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51556313750), median of 3). The cuts follow the time, not the pictures: when many short pictures stand
close together, one part gets them all and needs as much memory as the old version.

**Tried and dropped:** converting a picture to its final pixel format before the effects, not after, so that the vignette
has fewer colour samples to work on. A small test on one CPU made a picture scene 19 % faster. A comparison with five
runs of each version on another CPU, a Xeon 6975P-C, made it 30 % slower, the demo 11 % and `dark_folklore_story` 20 %
slower, and graded colours shifted a little ([run](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51322223837)). Why the two disagree is not known.

### The version before, on three CPUs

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

* **Timeout.** `render_timeout()` allows 120 s plus 6 s per second of video, and twice that at 60 fps. The slowest case in
  section 1, `dark_folklore_story` (40 s, six pictures with grade, vignette and film grain), needs 3.1 s per second of video on an
  EPYC 7763. The factor is not calibrated for slower machines.
* **Memory limit of a worker.** 1.5 times the highest peak of the longest timeline it accepts.

### 4.4 A check that fails when rendering gets slower

It needs a machine of its own, because shared runners vary too much. Proposed limits against a stored result
from the same machine: render time 10 % higher, peak memory 15 % higher, file size 5 % different.
