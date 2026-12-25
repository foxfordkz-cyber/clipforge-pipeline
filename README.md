# clipforge-pipeline

Describe a short vertical video in one JSON file (scenes, transitions, captions, audio) and render it
to an MP4 with FFmpeg. The repository also has the job queue and the worker loop to run renders in the
background.

![Four frames of the example video: a title, a clip with blurred bars, a pan with Kazakh captions, and the end card](docs/demo.jpg)

| Part | State |
|---|---|
| Timeline models, validation and timing arithmetic, `clipforge validate` | works, tested |
| JSON Schema for editors and other languages | generated from the models, tested |
| Timeline to FFmpeg compiler, `clipforge render` | works on Linux and Windows; CI renders and checks real videos, see [what is supported](#what-the-renderer-supports) |
| FFmpeg runner: progress, timeouts, stall detection, kills the whole process group | works, tested with real FFmpeg |
| SQLite job queue: deduplication, leases, retries, cancel, event log | works, tested |
| Worker loop: claim, render, publish atomically, clean up | works, tested with a real timeline |
| Benchmark of render time and memory | works, run on GitHub's Linux runners |
| HTTP API, WebSocket events, Redis backend, Docker image | designed, not written |

## Make a video

You need Python 3.12 or newer and FFmpeg 6.1 or newer on `PATH`, built with libass and libx264. The
usual packages have both: `apt install ffmpeg` (Ubuntu 24.04 or newer), `choco install ffmpeg`.

```bash
git clone https://github.com/foxfordkz-cyber/clipforge-pipeline
cd clipforge-pipeline
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -e .

python examples/demo/make_demo.py
```

The last command makes the pictures and the sound with FFmpeg's own generators, so nothing is
downloaded, and then renders [`examples/demo/timeline.json`](examples/demo/timeline.json) to `demo.mp4`:
12.7 seconds, 1080x1920. To see it without installing anything, open the newest successful run on the
[Actions page](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions) and download the
`demo-video` artifact (GitHub asks you to sign in for that).

Rendering is slower than playing: a 30 second video took 39.7 s and 1.1 GiB of memory on 2026-12-24 (commit `27f2ea9`,
GitHub runner `ubuntu-26.04`, 4 vCPUs of an AMD EPYC 9V74, FFmpeg 8.0.1, [run](https://github.com/foxfordkz-cyber/clipforge-pipeline/actions/runs/51558320388)).
A 60 second video needed the same memory.
[BENCHMARK_PLAN.md](BENCHMARK_PLAN.md) has the other cases and what makes a video slow.

For your own timeline:

```bash
clipforge validate timeline.json
clipforge render timeline.json -o out.mp4 --assets my-files
```

Paths in the timeline are relative to `--assets`. Without it, they are relative to the folder of the
timeline. The files in `templates/` are examples of the format. They name pictures and sound that are not
included, so they pass `validate` but do not render until you add those files.

## What the renderer supports

| Feature | State |
|---|---|
| Image scenes with pan and zoom, video scenes (trim, speed, loop or freeze), colour scenes | yes |
| Fit modes `cover`, `contain`, `blur_pad` | yes |
| Cuts and all transitions of the format | yes |
| Colour grade, vignette, grain | yes |
| Captions: `static`, `karaoke_fill`, `karaoke_sweep`, `active_word`, `word_pop`; callouts | yes |
| Audio tracks: start, trim, loop, volume, fades, ducking, loudness in one or two passes | yes |
| Scene lengths in beats | yes |
| Captions from a file (`subtitles.source: "file"`) | refused |
| Fonts from a file (`font_file`) | refused; install the font on the system |
| A trimmed video clip that is too short for its scene and has to loop | refused; freeze it with `loop_if_short: false` or cut the file |
| HEVC (`libx265`), MOV container | refused |
| `beat_grid.offset` other than 0, transparent scene or background colours | refused |
| The sound of a video clip | not used; add the file as an audio track too |

"Refused" means that `clipforge render` stops before it renders anything and names the feature.
`clipforge validate` accepts these timelines, because they are valid in the format.

A font that is not installed is a warning, not an error: libass draws the text with another font. The
check uses `fc-list`, which Windows does not have, so there the warning only says that the fonts were not
checked.

Caption text is written to a subtitle file and never becomes part of the FFmpeg command or filter graph. The tests render braces, quotes, colons, backslashes, percent signs, and Cyrillic and Kazakh
letters, and check that every character is drawn. That check needs the DejaVu Sans Mono font and
`fc-list`, so it runs only on Linux.

### Windows

CI runs the tests on Windows with FFmpeg from Chocolatey. There are two differences. Windows has no
process groups or `SIGTERM`, so a timeout or a cancel ends the FFmpeg process tree at once with
`taskkill`, without the few seconds that Linux gives FFmpeg to close its files. The stall test needs a
FIFO, so it runs only on Linux.

## Run the tests

```bash
python -m pip install -e ".[dev]"
python -m pytest            # without FFmpeg, the tests that need it are skipped
python -m pytest -m slow    # the five templates at full size; takes minutes
```

CI runs them with FFmpeg 6.1 and 8.0 on Linux and with the current Chocolatey build on Windows. The render
tests read the result with ffprobe (size, frame rate, exact number of frames, audio stream) and compare
the colours of decoded frames, so a black or empty video fails.

## How the queue behaves

The queue is one SQLite file, so it needs no server. It is meant for one machine.

* Submitting the same key twice returns the same job. A partial unique index enforces this, so it
  holds under concurrent submits. A failed or cancelled job does not block a new one.
* A worker holds a lease on its job and renews it. If the worker dies, the lease runs out and the
  next `claim()` returns the job to the queue, or fails it when its attempts are used up.
* A worker that loses its lease stops its render and carries on with other jobs. It can no longer
  finish that job, because `finish()` checks the lease owner.
* A render can therefore run twice, but the output name is the job key and it is published with
  `os.replace`, so readers never see a partial file. A key that would lead to another folder fails the
  job before the render.
* Each state change and its event are written in one transaction, so a client that follows the events
  always sees how a job ended.

The code is in [`sqlite_queue.py`](src/clipforge/queue/sqlite_queue.py) and
[`loop.py`](src/clipforge/worker/loop.py). The worker is a library: `worker_main(queue, render_job, ...)`
with `render_job` from [`render.py`](src/clipforge/render.py) renders queued timelines. The tests for these rules
are in [`tests/test_queue.py`](tests/test_queue.py) and [`tests/test_worker.py`](tests/test_worker.py).

## Documents

* [TIMELINE_SPEC.md](TIMELINE_SPEC.md): the format, its rules, and the FFmpeg filter graph that each part becomes
* [WORKER_ARCHITECTURE.md](WORKER_ARCHITECTURE.md): the queue and worker design, and why SQLite and ARQ were chosen
* [BENCHMARK_PLAN.md](BENCHMARK_PLAN.md): how fast rendering is, how much memory it needs, how that is measured, and what is still to be measured
