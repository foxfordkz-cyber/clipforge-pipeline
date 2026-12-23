# clipforge-pipeline

A JSON format that describes a short vertical video (scenes, transitions, captions, audio), a
validator for it, and the job queue and FFmpeg process runner that a renderer needs.

**It does not render a timeline yet.** The step that turns a timeline into an FFmpeg command is
specified in [TIMELINE_SPEC.md](TIMELINE_SPEC.md) section 5, but its code is not in this repository.

| Part | State |
|---|---|
| Timeline models, validation and timing arithmetic, `clipforge validate` | works, tested |
| JSON Schema for editors and other languages | generated from the models, tested |
| SQLite job queue: deduplication, leases, retries, cancel, event log | works, tested |
| FFmpeg runner: progress, timeouts, stall detection, process-group kill | works on Linux, tested with real FFmpeg; needs POSIX process groups, so not on Windows |
| Worker loop: claim, render, publish atomically, clean up | works, tested with FFmpeg test patterns |
| Timeline to FFmpeg compiler, `clipforge render` | specified, not written |
| HTTP API, WebSocket events, Redis backend, Docker image, benchmark | designed, not written |

## Try it

Python 3.12 or newer. FFmpeg is needed only for the runner tests, which are skipped without it.

```bash
git clone https://github.com/foxfordkz-cyber/clipforge-pipeline
cd clipforge-pipeline
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"

clipforge validate templates
python -m pytest
```

`clipforge validate` takes files or directories, prints the computed length of each timeline, and
exits with 1 if any is invalid:

```
ok     templates/educational_explainer.json: 5 scenes, 29.600 s, 888 frames at 30 fps
error  broken.json
         timeline: Value error, scene 'b' (1.000s) is too short for its transitions (0.500s in + 0.500s out)
```

The templates name images, clips and audio that are not included. Validation does not open them.

## How the queue behaves

The queue is one SQLite file, so it needs no server. It is meant for one machine.

* Submitting the same key twice returns the same job. A partial unique index enforces this, so it
  holds under concurrent submits. A failed or cancelled job does not block a new one.
* A worker holds a lease on its job and renews it. If the worker dies, the lease runs out and the
  next `claim()` returns the job to the queue, or fails it when its attempts are used up.
* A worker that loses its lease stops its render and carries on with other jobs. It can no longer
  finish that job, because `finish()` checks the lease owner.
* A render can therefore run twice, but the output name is the job key and it is published with
  `os.replace`, so readers never see a partial file.
* Each state change and its event are written in one transaction, so a client that follows the events
  always sees how a job ended.

The code is in [`sqlite_queue.py`](src/clipforge/queue/sqlite_queue.py) and
[`loop.py`](src/clipforge/worker/loop.py), and the tests for these rules are in
[`tests/test_queue.py`](tests/test_queue.py) and [`tests/test_worker.py`](tests/test_worker.py).

## Documents

* [TIMELINE_SPEC.md](TIMELINE_SPEC.md): the format, its rules, and the FFmpeg filter graph each part should become
* [WORKER_ARCHITECTURE.md](WORKER_ARCHITECTURE.md): the queue and worker design, and why SQLite and ARQ were chosen
* [BENCHMARK_PLAN.md](BENCHMARK_PLAN.md): how rendering should be measured once the compiler exists

The render times, loudness and bitrate figures in these documents were recorded while drafting, with a
compiler that was not kept. They cannot be reproduced from this repository.
