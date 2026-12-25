# clipforge-pipeline — Worker Architecture

Status: design, partly implemented (see the table below) · Companion docs: `TIMELINE_SPEC.md`, `BENCHMARK_PLAN.md`

| Part of this design | In this repository |
|---|---|
| SQLite queue, leases, cancel, event log (§5 enforcement, §6 leases, §7.2) | yes, `clipforge.queue.sqlite_queue` |
| FFmpeg runner: timeouts, stall watchdog, group kill (§9, down to "Exit status") | yes, `clipforge.ffmpeg.runner` |
| The render itself: asset checks, loudness pass, video pass | yes, `clipforge.render.render_job`; `clipforge render` runs the same code without a queue |
| Worker loop: attempt directories, atomic publish, janitor (§8) | yes, `clipforge.worker.loop` |
| Error classes and growing backoff (§6) | partly: every error except `ValueError` is retried after a fixed 10 s |
| `QueueBackend` protocol and `make_backend()` (§4) | no: `SQLiteQueue` has the same operations with simpler signatures |
| `idempotency_key()` (§5) | no: the caller passes the key |
| HTTP and WebSocket API, `clipforge serve / worker`, `CLIPFORGE_*` settings, SIGTERM handling, Docker image, Compose file | no |
| ARQ/Redis backend (Appendix D) | no: a sketch that has never been run |

The rest of this document describes the whole design in the present tense, including the parts that do
not exist yet.

It decides how render jobs are queued, executed, observed and cleaned up, with one `QueueBackend`
interface and two implementations:

| Mode | When | Dependencies | Backend |
|---|---|---|---|
| **local** (default) | `clipforge serve` on a laptop, CI, tests | none beyond the Python stdlib + ffmpeg | SQLite (WAL) file + asyncio, worker runs in the API process or as a second process |
| **production** | `docker compose up` | Redis 7+ | ARQ on Redis, N worker containers |

The mode is chosen by one setting:

```bash
CLIPFORGE_QUEUE_URL=sqlite:///./.clipforge/queue.db   # default when unset
CLIPFORGE_QUEUE_URL=redis://redis:6379/0              # docker-compose.yml sets this
```

---

## 1. Requirements

| # | Requirement | Why it matters for video rendering |
|---|---|---|
| R1 | Zero-dependency local mode | Contributors must be able to run `clipforge render` and the API without installing Redis. |
| R2 | Horizontally scalable production mode | A 60 s 1080×1920 video took 83 to 124 s on 4 vCPUs (`BENCHMARK_PLAN.md`); throughput comes from more workers, not a faster queue. |
| R3 | Idempotent submission | Clients retry on network errors; the same timeline + assets must never be rendered twice concurrently, and a finished render should be returned, not repeated. |
| R4 | Live progress | Web UIs show a progress bar; progress must survive a reconnect (replay from a sequence number). |
| R5 | Bounded resource use | One broken input (an endless stream, a corrupted file, a filtergraph that never terminates) must not pin a worker forever or leave orphan `ffmpeg` processes. |
| R6 | No garbage | Per-job temp dirs (decoded intermediates, `.ass` files, loudness pass output) are removed on every exit path, including worker crashes. |
| R7 | Asyncio-native | The API (FastAPI/Starlette WebSocket) and the worker share one async codebase; no thread-per-job model. |
| R8 | Permissive licensing | Hard dependencies should be MIT or Apache-2.0, so that they do not limit how the project can be licensed. |

Render jobs are **few and long** (seconds to minutes each, single-digit jobs/second at most). Queue
throughput, latency in microseconds, and exotic routing do not matter. Correct cancellation, timeouts
and crash recovery do.

---

## 2. Option comparison: ARQ vs Dramatiq vs SQLite-backed queue

Facts checked on PyPI and the projects' docs in December 2026.

| | **ARQ** | **Dramatiq** | **SQLite queue (in-repo)** |
|---|---|---|---|
| Latest release | 0.28.0 (2026-04-16) | 2.2.1 (2026-09-02) | n/a (≈250 lines, Appendix A) |
| Licence | MIT | **LGPL-3.0-or-later** | same as repo |
| Python | ≥ 3.9 | ≥ 3.10 | ≥ 3.9 (needs SQLite ≥ 3.35 for `RETURNING`; tested on 3.45.1) |
| Maintenance | PyPI classifier: **"In maintenance only mode"** (bug fixes, no new features; see issue #510) | Actively developed | Owned by this repo |
| Broker | Redis only | RabbitMQ or Redis (StubBroker for tests) | SQLite file, single host |
| Execution model | asyncio coroutines, `max_jobs` concurrent per worker process | Worker processes × threads; `async def` actors need the `AsyncIO` middleware, which runs one event-loop thread per process while each worker thread blocks waiting for its coroutine | asyncio coroutines |
| Job ID / dedup | `enqueue_job(..., _job_id=key)` returns `None` if a job with that ID exists; the ID cannot be reused until the job finishes **and** its result expires (`keep_result`, default 3600 s) | No built-in dedup (needs a custom middleware or an external lock) | Partial unique index on `idempotency_key` for queued/running/succeeded jobs |
| Timeouts | `job_timeout` (default 300 s) cancels the coroutine | `TimeLimit` middleware (raises in the worker thread) | Implemented in the FFmpeg runner (Appendix B) |
| Retries | `max_tries` (default 5), `Retry(defer=…)` | `Retries` middleware with backoff | `max_attempts`, `retry_in` |
| Abort / cancel | `Job.abort()`, needs `allow_abort_jobs=True` on the worker | No first-class cancel of a running message | `cancel()` sets a flag; heartbeat sees it and cancels the task |
| Shutdown behaviour | Running jobs get `task.cancel()` and stay in the queue to be retried | Graceful drain with timeout | Lease expires, job is re-queued (or failed after `max_attempts`) |
| Progress events | Not built in (write to Redis yourself) | Not built in | `job_events` table (Appendix A) |
| Fits R1 (zero-dep) | No | No | **Yes** |
| Fits R2 (scale-out) | **Yes** | Yes | No (single host; not over NFS) |
| Fits R7 (asyncio) | **Yes** | Partially | **Yes** |
| Fits R8 (permissive) | **Yes** | LGPL is fine as an unmodified dependency, but some downstream licence policies flag it | **Yes** |

### 2.1 Decision

1. **Local mode: the in-repo SQLite queue.** It is the only option with zero dependencies, it is small
   enough to own, and its semantics (leases, idempotency index, cancel flag, event log) are exactly what
   the worker needs. WAL mode allows the API process and one or more worker processes on the same host.
2. **Production mode: ARQ on Redis, behind the `QueueBackend` protocol.** ARQ is asyncio-native, MIT,
   tiny, and already has job IDs, timeouts, retries and abort. Its maintenance-only status is acceptable
   because (a) the surface we use is small and stable, and (b) nothing outside `clipforge/queue/arq_backend.py`
   imports `arq`.
3. **Dramatiq is not used.** Its thread-per-message model fights the asyncio codebase, it has no dedup or
   cancel of running work, and the LGPL licence adds review friction for an MIT project. It remains a good
   choice for teams already running RabbitMQ; the protocol makes a third-party backend possible.

**Exit plan for ARQ.** If ARQ stops working with a future Python or redis-py, replace it with a
~300-line Redis Streams backend: `XADD cf:jobs` to enqueue, `XREADGROUP` + `XAUTOCLAIM` (min-idle =
lease) for claim/recovery, `SET cf:idem:{key} {job_id} NX` for dedup, and `HSET cf:job:{id}` for state.
The `QueueBackend` contract in §4 is written so that this swap changes no caller.

---

## 3. Architecture

```
            HTTP POST /v1/renders                 WS /v1/jobs/{id}/events?after=N
 client ────────────────────────────►  API  ◄─────────────────────────────────── client
                                        │  validate Timeline (Pydantic v2)
                                        │  compute idempotency key (§5)
                                        │  QueueBackend.enqueue()
                                        ▼
                     ┌──────────── QueueBackend ────────────┐
                     │ sqlite:// → SQLiteQueue (Appendix A)  │
                     │ redis://  → ArqBackend  (Appendix D)  │
                     └──────────────────────────────────────┘
                                        │ claim / lease / heartbeat
                                        ▼
                                  Worker process  (1 per container, concurrency 1 by default)
                                        │  per-attempt temp dir  /work/tmp/{job}.a{n}
                                        │  compile Timeline → ffmpeg args
                                        │  run_ffmpeg pass 1 (loudness measure, audio only)
                                        │  run_ffmpeg pass 2 (full render; a long video in parts, then a run that joins them)
                                        │  atomic publish  /work/out/{key}.mp4
                                        ▼
                                  EventBus.publish()  ──►  job_events table | Redis stream cf:events:{id}
```

**Concurrency default = 1 render per worker.** One render's peak memory depends on the pictures and clips that
are open at the same time (measured: 1.1 GiB for 15, 30 and 60 s of the demo scenes, 1.8 GiB for the template with the highest
peak, see `BENCHMARK_PLAN.md`), so one render per container keeps `mem_limit` predictable. Scale by adding worker containers, each with a CPU and memory limit (§9).
The demo keeps 3.4 of 4 cores busy. Two renders at once on 4 cores may still
finish more videos per hour. That is not measured; `BENCHMARK_PLAN.md` §4.1 lists it as something to measure
before changing the default.

---

## 4. Interfaces

```python
# clipforge/queue/base.py
from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, AsyncIterator, Protocol


class JobState(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"          # terminal: attempts exhausted or permanent error
    CANCELLED = "cancelled"    # terminal: user cancelled


@dataclass(frozen=True)
class JobSpec:
    idempotency_key: str            # §5, sha256 hex
    timeline: dict                  # validated Timeline, model_dump(mode="json")
    asset_root: str                 # where relative asset paths resolve
    priority: int = 0
    max_attempts: int = 3
    timeout_s: float | None = None  # None → render_timeout(T, fps)


@dataclass
class JobInfo:
    id: str
    idempotency_key: str
    state: JobState
    attempts: int
    created: bool = False           # True only on the enqueue call that created it
    result: dict | None = None      # {"output": path, "duration_s": .., "loudness": {...}}
    error: str | None = None


@dataclass(frozen=True)
class Event:
    seq: int                        # strictly increasing per job, starts at 1
    data: dict = field(default_factory=dict)


class QueueBackend(Protocol):
    async def enqueue(self, spec: JobSpec) -> JobInfo: ...
    """Create the job, or return the existing queued/running/succeeded job with the same key."""

    async def get(self, job_id: str) -> JobInfo | None: ...
    async def cancel(self, job_id: str) -> JobState: ...
    """Queued → cancelled at once. Running → cancel requested; the worker stops within lease/3 + kill grace."""

    async def claim(self) -> tuple[JobInfo, JobSpec] | None: ...   # worker side
    async def heartbeat(self, job_id: str) -> bool: ...             # False → stop working on it
    async def finish(self, job_id: str, state: JobState, *, result: dict | None = None,
                     error: str | None = None, retry_in: float | None = None) -> None: ...


class EventBus(Protocol):
    async def publish(self, job_id: str, data: dict) -> int: ...   # returns seq
    def subscribe(self, job_id: str, after_seq: int = 0) -> AsyncIterator[Event]: ...
```

`make_backend(url: str) -> QueueBackend` picks the implementation from the URL scheme. Both modes run the
same worker loop (Appendix C); only the backend object differs.

---

## 5. Idempotency keys

The inputs decide what the video shows, so the key is a content hash of **everything that changes the
video** and nothing else. (Two renders with the same key are not equal byte for byte, see `TIMELINE_SPEC.md`.)

```python
def idempotency_key(tl: Timeline, asset_root: Path, ffmpeg_version: str, fonts: list[Path]) -> str:
    doc = tl.model_dump(mode="json", exclude={"project": {"title", "description", "author", "tags"}})
    assets = sorted({p for p in iter_asset_paths(tl)})          # every src / file the timeline references
    h = hashlib.sha256()
    h.update(b"clipforge-render-v1\0")
    h.update(json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode())
    for rel in assets:
        h.update(rel.encode() + b"\0" + file_sha256(asset_root / rel).encode())   # missing optional → "absent"
    for f in sorted(fonts):                                    # fonts used by captions/callouts
        h.update(f.name.encode() + b"\0" + file_sha256(f).encode())
    h.update(RENDERER_VERSION.encode() + b"\0" + ffmpeg_version.encode())  # first line of `ffmpeg -version`
    return h.hexdigest()
```

Rules:

* **Canonical JSON** (`sort_keys`, no whitespace, UTF-8) after Pydantic normalisation, so `"fps": 30` and
  `"fps": 30.0`, key order, and defaults left implicit all hash the same.
* **Asset bytes, not paths or mtimes.** Re-uploading the same image does not re-render; editing it does.
  Hash files once per request and cache by `(path, size, mtime_ns)` in the API process.
* **Renderer + FFmpeg version** are part of the key, because a new libx264 or a compiler fix changes output.
* Metadata that never reaches the pixels (`project.title`, `description`, `author`, `tags`) is excluded.
* Clients may also send an `Idempotency-Key` HTTP header; the API stores `header → job_id` for 24 h so a
  retried POST returns the same job even if the client changed metadata. The content key still governs
  dedup between different clients.

Enforcement per backend:

| Backend | Mechanism | Window |
|---|---|---|
| SQLite | `INSERT … ON CONFLICT(idempotency_key) WHERE state IN ('queued','running','succeeded') DO NOTHING RETURNING id`; on no row, `SELECT` the existing job. Failed or cancelled jobs do not block a new attempt. | Until the succeeded row is pruned |
| Redis/ARQ | `SET cf:idem:{key} {job_id} NX EX 604800` first; if it exists, return that job. Then `enqueue_job("render", spec, _job_id=job_id)`. On terminal failure/cancel the worker `DEL`s the idem key. ARQ's own `_job_id` check is a second guard. | 7 days (or until output is evicted) |
| Both | Before enqueueing, `HEAD` the content-addressed output `out/{key}.mp4`; if it exists, return a synthetic succeeded job without queueing. | As long as the file exists |

Because outputs are content-addressed and published atomically (§8), even the rare duplicate execution
(a worker that loses its lease but keeps running) writes the same video to the same name. Delivery is
**at-least-once; the observable result is exactly-once.**

---

## 6. Job lifecycle

```
            enqueue                claim (attempts+1, lease)
  (new) ─────────────► queued ──────────────────────────► running ──── success ───► succeeded
                         ▲  │                               │  │
          retry_in /     │  │ cancel()                      │  ├── permanent error ───► failed
          lease expired  │  ▼                               │  ├── retryable error ──► queued (run_after = now + backoff)
          (attempts <    │ cancelled ◄── cancel flag seen ──┘  └── lease expired & attempts == max ─► failed
           max)          └──────────────────────────────────────── lease expired & attempts < max
```

| Error class | Examples | Action |
|---|---|---|
| Permanent | Timeline fails validation; job key is not a plain file name; required asset missing; FFmpeg ends without an error but wrote too few frames; ffmpeg exits non-zero with `Invalid argument`, `No such file`, `Error initializing filter` | `failed` immediately, no retry |
| Retryable | `FFmpegTimeout` (wall clock or stall), worker killed (lease expiry), `ENOSPC` on temp dir, Redis connection error | Retry with backoff `10 s × 3^(attempt-1)`, max 3 attempts |
| Cancel | User `DELETE /v1/jobs/{id}` | `cancelled`; FFmpeg process group killed; temp dir removed |

Lease and heartbeat (SQLite mode; ARQ mode uses ARQ's own in-progress key and `job_timeout`):

* `lease_seconds = 60`, heartbeat every `lease/3 = 20 s`.
* `heartbeat()` returns `False` if the job was cancelled or the lease was taken by another worker; the worker
  then cancels its render task, which kills FFmpeg (Appendix B), and goes on with other jobs.
* The `SQLiteQueue` instance is the lease owner. Each worker slot has its own instance, so two slots of one
  process cannot mistake each other's lease for their own.
* A worker that dies (OOM-kill, `docker kill`) stops heartbeating; the next `claim()` by any worker moves the job
  back to `queued` (or to `failed` when `attempts == max_attempts`, or to `cancelled` if a cancel was requested).

---

## 7. Progress events and the WebSocket API

### 7.1 Event schema

Every event is a JSON object with a per-job `seq` assigned by the EventBus:

```json
{"seq": 12, "ts": 1765961234.512, "attempt": 1, "type": "progress",
 "stage": "render", "fraction": 0.4375, "out_time_s": 13.12, "total_s": 29.6, "speed": 0.47, "eta_s": 35.7}
```

| `type` | Fields | Emitted |
|---|---|---|
| `state` | `state` ∈ queued/running/succeeded/failed/cancelled/retrying, `error?`, `output?` | On every transition, in the same transaction as the state change |
| `stage` | `stage` ∈ `validate`, `probe`, `loudness_measure`, `render`, `finalize` (so far only `loudness_measure` and `render`) | When a stage starts |
| `progress` | `stage`, `fraction` (0–1, whole job; so far of the `render` stage only), `out_time_s`, `total_s`, `speed`, `eta_s` (not yet) | ≤ 4 per second |
| `warning` | `code` (not yet), `message` (e.g. `optional_audio_missing`, TIMELINE_SPEC §5.4.5) | As they occur |
| `log` | `level`, `message` (stderr tail on failure, ≤ 4 KB) | On failure only |

Whole-job `fraction` weights the two FFmpeg passes by their cost: `loudness_measure` covers 0.00–0.03
(it only reads the sound and takes 1 to 2 % of the time of a video with several scenes, see `BENCHMARK_PLAN.md`), `render` covers 0.03–0.98, `finalize` (atomic move, metadata) 0.98–1.00. Within a pass,
`fraction = out_time_us / 1e6 / T` from FFmpeg's `-progress pipe:1` key/value blocks (`out_time_us`, `frame`,
`speed`, `progress=continue|end`). `eta_s = (1 − fraction) × elapsed / fraction` once `fraction > 0.05`.

### 7.2 Storage

| Backend | Write | Read / live tail | Retention |
|---|---|---|---|
| SQLite | `INSERT INTO job_events (job_id, seq, event, ts)` in the same DB | `SELECT … WHERE seq > ?` polled every 250 ms by the WebSocket handler | Pruned with the job |
| Redis | `XADD cf:events:{job_id} MAXLEN ~ 2000 * data <json>`; `seq` = a per-job `INCR cf:seq:{job_id}` stored in the entry | `XRANGE` for replay, then `XREAD BLOCK 15000` for live | `EXPIRE` 24 h after terminal state |

### 7.3 WebSocket protocol

`GET /v1/jobs/{id}/events?after=<seq>` (upgrade to WebSocket):

1. Server sends `{"type": "snapshot", "job": JobInfo}` (current state, attempts, result/error).
2. Server replays every stored event with `seq > after`, in order.
3. Server streams new events live.
4. Every 15 s without events the server sends `{"type": "ping", "seq": <last seq>}`; clients may ignore it.
5. After a terminal `state` event the server closes with code 1000.
6. On reconnect the client passes the last `seq` it processed, so nothing is lost or duplicated.

The same stream is available as Server-Sent Events at `GET /v1/jobs/{id}/events.sse` for clients behind
proxies that block WebSockets; `Last-Event-ID` carries `seq`.

---

## 8. Temp directories and outputs

* **One directory per attempt**: `{CLIPFORGE_TMP}/{job_id}.a{attempt}`, created with `exist_ok=False`.
  A retry never reuses a half-written directory from a killed attempt.
* Everything an attempt writes goes there: the compiled `.ass` file, `cmd.txt`, `stderr.txt`, the loudness
  pass-1 JSON, and the encoder output.
* **Publish atomically**: move the finished file to `{out}/{key}.mp4.partial-{job_id}.a{attempt}` (same
  filesystem as `out`), then `os.replace()` to `{out}/{key}.mp4`. Readers never see a partial file; two racing
  attempts both hold the same video, and the last `replace` wins harmlessly. If the disk is full, the partial file
  is removed.
* **Remove the attempt directory in `finally`**, on success, failure and cancellation.
* **Startup janitor**: when a worker starts it deletes attempt directories and `.partial-*` files older than
  6 h (covers `SIGKILL`/OOM where `finally` never ran), and nothing else in these folders. Running it per
  worker is safe because live attempts are younger than the cut-off (the wall-clock timeout cap is 3 h).
* Put `CLIPFORGE_TMP` on local disk (container volume or `tmpfs` with a size limit), never on NFS. As a first
  guess, not a measurement: 2× the final output size plus 200 MB. A long video needs the 2×: its parts stay until the joined file is done.

---

## 9. FFmpeg subprocess safeguards

The rows down to "Exit status" are implemented in Appendix B (`run_ffmpeg`) and tested (§11). The rest belong to the
container setup and signal handling, which do not exist yet.

| Safeguard | How |
|---|---|
| No shell | `asyncio.create_subprocess_exec(*argv)`; paths and filtergraphs are argv items, never interpolated into a shell string |
| No stdin | `-nostdin` and `stdin=DEVNULL` (FFmpeg otherwise reads `q` from stdin and can hang in containers) |
| Machine-readable progress | `-progress pipe:1 -nostats`; stdout is parsed as `key=value` blocks ending with `progress=` |
| Bounded stderr | Ring buffer of the last 200 lines; attached to the error and the `log` event on failure |
| Own process group | `start_new_session=True` → FFmpeg (and anything it spawns) gets its own group; kills use `os.killpg` |
| Wall-clock timeout | `render_timeout(T, fps) = min(3 h, 120 s + 6 × T × (2 if fps ≥ 60 else 1))`; the slowest benchmark case needs 2.6 s per second of video at 30 fps, 60 fps is not measured yet |
| Stall watchdog | If `out_time` has not advanced for 60 s, kill (catches a source that blocks, e.g. a network input or a FIFO) |
| Kill sequence | `SIGTERM` to the group → wait `kill_grace_s` (5 s) → `SIGKILL` to the group → wait 5 s. On Windows: `taskkill /F /T`, because `ffmpeg.exe` can be a launcher (Chocolatey) whose child would survive |
| Cancellation | Any `CancelledError` (user cancel via heartbeat, ARQ `job_timeout`/abort, worker shutdown) runs the same kill sequence before re-raising |
| Exit status | Non-zero return code → `FFmpegError(returncode, stderr_tail)`; classify permanent vs retryable from the tail (§6) |
| CPU / RAM limits | Per worker container `cpus` and `mem_limit` (below); optional `-threads N` and `-filter_threads N` from settings |
| PID 1 | `init: true` in Compose so zombie processes are reaped and signals are forwarded |
| Graceful shutdown | `stop_grace_period` ≥ kill grace + 10 s; the worker stops claiming on `SIGTERM`, lets the running job's lease expire, and the job is retried elsewhere |

### 9.1 Docker Compose (production mode, planned)

```yaml
# docker-compose.yml
services:
  redis:
    image: redis:7.4-alpine
    command: ["redis-server", "--appendonly", "yes", "--maxmemory-policy", "noeviction"]
    volumes: ["redis-data:/data"]
    healthcheck: {test: ["CMD", "redis-cli", "ping"], interval: 5s, retries: 10}

  api:
    build: .
    command: ["clipforge", "serve", "--host", "0.0.0.0", "--port", "8000"]
    environment:
      CLIPFORGE_QUEUE_URL: redis://redis:6379/0
      CLIPFORGE_OUT: /work/out
    volumes: ["assets:/work/assets:ro", "out:/work/out"]
    ports: ["8000:8000"]
    depends_on: {redis: {condition: service_healthy}}

  worker:
    build: .
    command: ["clipforge", "worker", "--concurrency", "1"]
    init: true                      # tini as PID 1: reaps zombies, forwards SIGTERM
    stop_grace_period: 20s
    environment:
      CLIPFORGE_QUEUE_URL: redis://redis:6379/0
      CLIPFORGE_TMP: /work/tmp
      CLIPFORGE_OUT: /work/out
    volumes: ["assets:/work/assets:ro", "out:/work/out", "tmp:/work/tmp"]
    cpus: "4"
    mem_limit: 6g                   # ≥ 1.5 × peak memory of the largest timeline accepted (highest measured: 1.8 GiB)
    deploy: {replicas: 2}
    depends_on: {redis: {condition: service_healthy}}

volumes: {redis-data: {}, assets: {}, out: {}, tmp: {}}
```

`noeviction` matters: with an LRU policy Redis could silently drop queued jobs or idempotency keys under
memory pressure. The `tmp` volume is per-host and private to workers; `out` must be shared with the API
(local volume on one host, an object-store upload in `finalize` on many hosts).

### 9.2 Local mode (planned commands)

```bash
clipforge serve                # API + one in-process worker coroutine, sqlite:///./.clipforge/queue.db
clipforge worker               # optional extra worker process on the same machine (same DB file)
clipforge render timeline.json -o out.mp4   # no queue at all: compile + run_ffmpeg directly
```

SQLite settings: `journal_mode=WAL`, `synchronous=NORMAL`, `busy_timeout=30000`, and every write in
`BEGIN IMMEDIATE` so two claimers can never select the same queued row. Do not put the DB on a network
filesystem.

---

## 10. Failure semantics summary

| Failure | Local (SQLite) | Production (ARQ/Redis) | User-visible result |
|---|---|---|---|
| Client retries POST | Same job returned (`created=false`) | Same job via `cf:idem:{key}` | One render |
| Same timeline submitted after success | Succeeded job returned; output re-used | Output `HEAD` hit or idem key | No re-render |
| Worker crashes mid-render | Lease expires (≤ 60 s), job re-queued | ARQ re-runs after its in-progress key expires | `retrying` event, then a new attempt |
| FFmpeg hangs | Stall watchdog (60 s) kills it, retry | Same, plus ARQ `job_timeout` as an outer bound | `retrying` or `failed` |
| FFmpeg error (bad input) | `failed`, stderr tail in `log` event | Same | `failed` with reason |
| User cancels queued job | `cancelled` at once | `Job.abort()` / delete from queue | `cancelled` |
| User cancels running job | Flag → heartbeat (≤ 20 s) → kill group | `Job.abort()` → `CancelledError` → kill group | `cancelled` |
| Disk full in tmp | Retryable error; janitor frees old dirs | Same | `retrying`, then `failed` |
| Redis restart | n/a | AOF restores queue; workers reconnect | Delay only |

---

## 11. What is tested

CI runs these on Linux with the FFmpeg that Ubuntu ships, and on Windows with the one from Chocolatey. The FIFO test runs only on Linux.

| Test file | What it shows |
|---|---|
| `tests/test_queue.py` | 300 concurrent `enqueue` calls over 100 keys create exactly 100 jobs, and 8 concurrent workers claim each once. A succeeded key returns the existing job. An expired lease re-queues the job until its attempts run out, and the key can then be used again. A cancelled job ends as `cancelled` even if its worker dies or its render fails first. Every state change leaves an event. |
| `tests/test_runner.py` | Progress reaches the end. The wall-clock timeout, the stall watchdog (on a FIFO that never delivers data) and task cancellation each leave no FFmpeg process behind. A failure carries the end of stderr. |
| `tests/test_worker.py` | With 2 slots, one 1080x1920 test pattern is rendered and published and one is cancelled, and no temp directory or FFmpeg process is left. A final failure is reported as `failed`, not `retrying`. A worker that loses a lease stops that render and goes on with other jobs. Shutdown works while a cancelled render is being killed. |
| `tests/test_render.py` | The worker renders a real timeline, and the published file has the right length, sound and colours. A timeline that can never render fails at the first attempt. |

Not tested: the ARQ adapter (Appendix D), and anything that needs Redis or Docker.

---

## Appendix A-C: code

* A: [`src/clipforge/queue/sqlite_queue.py`](src/clipforge/queue/sqlite_queue.py)
* B: [`src/clipforge/ffmpeg/runner.py`](src/clipforge/ffmpeg/runner.py)
* C: [`src/clipforge/worker/loop.py`](src/clipforge/worker/loop.py)

## Appendix D — ARQ adapter (sketch, not executed here)

Written against ARQ 0.28's documented API (`create_pool`, `RedisSettings.from_dsn`, `enqueue_job(..., _job_id=)`,
`Job(job_id, redis).abort()`, `WorkerSettings` with `functions`, `max_jobs`, `job_timeout`, `max_tries`,
`allow_abort_jobs`, `keep_result`). Verify against a live Redis before relying on it.

```python
# clipforge/queue/arq_backend.py
import json, uuid
from arq import create_pool
from arq.connections import RedisSettings
from arq.jobs import Job, JobStatus

IDEM_TTL = 7 * 24 * 3600


class ArqBackend:
    def __init__(self, url: str):
        self.settings = RedisSettings.from_dsn(url)
        self.redis = None

    async def start(self):
        self.redis = await create_pool(self.settings)

    async def enqueue(self, spec):
        job_id = uuid.uuid4().hex
        idem = f"cf:idem:{spec.idempotency_key}"
        if not await self.redis.set(idem, job_id, nx=True, ex=IDEM_TTL):
            existing = (await self.redis.get(idem)).decode()
            return await self.get(existing, created=False)
        job = await self.redis.enqueue_job("render_timeline", spec.__dict__, _job_id=job_id)
        if job is None:  # ARQ already has this id (should not happen with a fresh uuid)
            return await self.get(job_id, created=False)
        await self.redis.hset(f"cf:job:{job_id}", mapping={"state": "queued", "key": spec.idempotency_key})
        return await self.get(job_id, created=True)

    async def cancel(self, job_id):
        await Job(job_id, self.redis).abort(timeout=0)   # worker needs allow_abort_jobs=True
        await self.redis.hset(f"cf:job:{job_id}", "state", "cancelled")
        return "cancelled"

    async def get(self, job_id, created=False):
        h = {k.decode(): v.decode() for k, v in (await self.redis.hgetall(f"cf:job:{job_id}")).items()}
        status = await Job(job_id, self.redis).status()
        ...  # map h + JobStatus (deferred/queued/in_progress/complete/not_found) to JobInfo


async def render_timeline(ctx, spec: dict):
    """ARQ task. ctx['job_id'], ctx['job_try'] are provided by ARQ."""
    redis, job_id = ctx["redis"], ctx["job_id"]

    async def emit(ev):
        seq = await redis.incr(f"cf:seq:{job_id}")
        await redis.xadd(f"cf:events:{job_id}", {"seq": seq, "data": json.dumps(ev)}, maxlen=2000, approximate=True)

    ...  # same body as worker.run_one(): temp dir, compile, run_ffmpeg (CancelledError → kill group), publish


class WorkerSettings:
    functions = [render_timeline]
    redis_settings = RedisSettings.from_dsn("redis://redis:6379/0")
    max_jobs = 1                 # one render per worker process (§3)
    job_timeout = 3 * 3600 + 60  # outer bound; run_ffmpeg's own timeout fires first
    max_tries = 3
    allow_abort_jobs = True
    keep_result = 24 * 3600
```

## Appendix E: tests

[`tests/test_queue.py`](tests/test_queue.py), [`tests/test_runner.py`](tests/test_runner.py) and [`tests/test_worker.py`](tests/test_worker.py).
