# clipforge-pipeline — Worker Architecture

Status: design v1.0 · Applies to: `clipforge-pipeline` renderer `>=1.0` · Companion docs: `TIMELINE_SPEC.md`, `BENCHMARK_PLAN.md`

This document decides how render jobs are queued, executed, observed and cleaned up. It defines one
`QueueBackend` interface with two implementations:

| Mode | When | Dependencies | Backend |
|---|---|---|---|
| **local** (default) | `pip install clipforge-pipeline && clipforge serve` on a laptop, CI, tests | none beyond the Python stdlib + ffmpeg | SQLite (WAL) file + asyncio, worker runs in the API process or as a second process |
| **production** | `docker compose up` | Redis 7+ | ARQ on Redis, N worker containers |

The mode is chosen by one setting:

```bash
CLIPFORGE_QUEUE_URL=sqlite:///./.clipforge/queue.db   # default when unset
CLIPFORGE_QUEUE_URL=redis://redis:6379/0              # docker-compose.yml sets this
```

Everything in Appendix A–C (SQLite queue, FFmpeg runner, worker loop) was executed and tested in this
environment; the test results are in §11. The ARQ adapter in Appendix D is a sketch written against ARQ's
documented API and was **not** executed here (no Redis server was available).

---

## 1. Requirements

| # | Requirement | Why it matters for video rendering |
|---|---|---|
| R1 | Zero-dependency local mode | Contributors must be able to run `clipforge render` and the API without installing Redis. |
| R2 | Horizontally scalable production mode | A 60 s 1080×1920 render takes 1–5 min of 4 CPU cores; throughput comes from more workers, not a faster queue. |
| R3 | Idempotent submission | Clients retry on network errors; the same timeline + assets must never be rendered twice concurrently, and a finished render should be returned, not repeated. |
| R4 | Live progress | Web UIs show a progress bar; progress must survive a reconnect (replay from a sequence number). |
| R5 | Bounded resource use | One broken input (an endless stream, a corrupted file, a filtergraph that never terminates) must not pin a worker forever or leave orphan `ffmpeg` processes. |
| R6 | No garbage | Per-job temp dirs (decoded intermediates, `.ass` files, loudness pass output) are removed on every exit path, including worker crashes. |
| R7 | Asyncio-native | The API (FastAPI/Starlette WebSocket) and the worker share one async codebase; no thread-per-job model. |
| R8 | Permissive licensing | The project is MIT/Apache-2.0; hard dependencies should be too. |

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
                                        │  run_ffmpeg pass 2 (full render)
                                        │  atomic publish  /work/out/{key}.mp4
                                        ▼
                                  EventBus.publish()  ──►  job_events table | Redis stream cf:events:{id}
```

**Concurrency default = 1 render per worker.** One render's peak memory grows with the number of scenes
(the benchmark pilot measured 1.1 GB for 15 s and 2.6–3.0 GB for 60 s timelines), so one render per
container keeps `mem_limit` predictable. Scale by adding worker containers, each with a CPU and memory
limit (§9). The pilot also showed that Ken Burns-heavy timelines keep only about 2.2 of 4 cores busy, because
`zoompan` runs on one thread, while clip-based timelines use about 3.4. Two concurrent renders per 4-core
container may therefore raise throughput for image-heavy workloads; that is untested, and `BENCHMARK_PLAN.md`
§8 lists it as the next measurement before changing the default.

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

A render is a pure function of its inputs, so the key is a content hash of **everything that changes the
output bytes** and nothing else:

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
(a worker that loses its lease but keeps running) writes the same bytes to the same name. Delivery is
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
| Permanent | Timeline fails validation; required asset missing; ffmpeg exits non-zero with `Invalid argument`, `No such file`, `Error initializing filter` | `failed` immediately, no retry |
| Retryable | `FFmpegTimeout` (wall clock or stall), worker killed (lease expiry), `ENOSPC` on temp dir, Redis connection error | Retry with backoff `10 s × 3^(attempt-1)`, max 3 attempts |
| Cancel | User `DELETE /v1/jobs/{id}` | `cancelled`; FFmpeg process group killed; temp dir removed |

Lease and heartbeat (SQLite mode; ARQ mode uses ARQ's own in-progress key and `job_timeout`):

* `lease_seconds = 60`, heartbeat every `lease/3 = 20 s`.
* `heartbeat()` returns `False` if the job was cancelled or the lease was taken by another worker; the worker
  then cancels its render task, which kills FFmpeg (Appendix B).
* A worker that dies (OOM-kill, `docker kill`) stops heartbeating; the next `claim()` by any worker moves the job
  back to `queued` (or to `failed` when `attempts == max_attempts`).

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
| `state` | `state` ∈ queued/running/succeeded/failed/cancelled/retrying, `error?`, `output?` | On every transition |
| `stage` | `stage` ∈ `validate`, `probe`, `loudness_measure`, `render`, `finalize` | When a stage starts |
| `progress` | `stage`, `fraction` (0–1, whole job), `out_time_s`, `total_s`, `speed`, `eta_s` | ≤ 4 per second |
| `warning` | `code`, `message` (e.g. `optional_audio_missing`, TIMELINE_SPEC §5.4.5) | As they occur |
| `log` | `level`, `message` (stderr tail on failure, ≤ 4 KB) | On failure only |

Whole-job `fraction` weights the two FFmpeg passes by their measured cost: `loudness_measure` covers 0.00–0.03
(it decodes audio only and took 1–3 % of wall time in the benchmark pilot), `render` covers 0.03–0.98, `finalize` (atomic move, metadata) 0.98–1.00. Within a pass,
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
* **Publish atomically**: move the finished file to `{out}/{key}.mp4.partial-{job_id}` (same filesystem as
  `out`), then `os.replace()` to `{out}/{key}.mp4`. Readers never see a partial file; two racing attempts
  both produce identical bytes, and the last `replace` wins harmlessly.
* **Remove the attempt directory in `finally`**, on success, failure and cancellation.
* **Startup janitor**: when a worker starts it deletes attempt directories and `.partial-*` files older than
  6 h (covers `SIGKILL`/OOM where `finally` never ran). Running it per worker is safe because live attempts are
  younger than the cut-off (the wall-clock timeout cap is 3 h).
* Put `CLIPFORGE_TMP` on local disk (container volume or `tmpfs` with a size limit), never on NFS. Budget
  ≈ 2× the final output size plus 200 MB; measure it in `BENCHMARK_PLAN.md` §4.

---

## 9. FFmpeg subprocess safeguards

Implemented in Appendix B (`run_ffmpeg`) and tested in §11.

| Safeguard | How |
|---|---|
| No shell | `asyncio.create_subprocess_exec(*argv)`; paths and filtergraphs are argv items, never interpolated into a shell string |
| No stdin | `-nostdin` and `stdin=DEVNULL` (FFmpeg otherwise reads `q` from stdin and can hang in containers) |
| Machine-readable progress | `-progress pipe:1 -nostats`; stdout is parsed as `key=value` blocks ending with `progress=` |
| Bounded stderr | Ring buffer of the last 200 lines; attached to the error and the `log` event on failure |
| Own process group | `start_new_session=True` → FFmpeg (and anything it spawns) gets its own group; kills use `os.killpg` |
| Wall-clock timeout | `render_timeout(T, fps) = min(3 h, 120 s + 6 × T × (2 if fps ≥ 60 else 1))`; calibrate the factor from the benchmark's p99 speed |
| Stall watchdog | If `out_time` has not advanced for 60 s, kill (catches a source that blocks, e.g. a network input or a FIFO) |
| Kill sequence | `SIGTERM` to the group → wait `kill_grace_s` (5 s) → `SIGKILL` to the group → wait 5 s |
| Cancellation | Any `CancelledError` (user cancel via heartbeat, ARQ `job_timeout`/abort, worker shutdown) runs the same kill sequence before re-raising |
| Exit status | Non-zero return code → `FFmpegError(returncode, stderr_tail)`; classify permanent vs retryable from the tail (§6) |
| CPU / RAM limits | Per worker container `cpus` and `mem_limit` (below); optional `-threads N` and `-filter_threads N` from settings |
| PID 1 | `init: true` in Compose so zombie processes are reaped and signals are forwarded |
| Graceful shutdown | `stop_grace_period` ≥ kill grace + 10 s; the worker stops claiming on `SIGTERM`, lets the running job's lease expire, and the job is retried elsewhere |

### 9.1 Docker Compose (production mode)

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
    mem_limit: 6g                   # ≥ 1.5 × peak RSS of the longest timeline accepted (60 s pilot: 3.0 GB)
    deploy: {replicas: 2}
    depends_on: {redis: {condition: service_healthy}}

volumes: {redis-data: {}, assets: {}, out: {}, tmp: {}}
```

`noeviction` matters: with an LRU policy Redis could silently drop queued jobs or idempotency keys under
memory pressure. The `tmp` volume is per-host and private to workers; `out` must be shared with the API
(local volume on one host, an object-store upload in `finalize` on many hosts).

### 9.2 Local mode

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

## 11. What was tested

Run in this environment (Python 3.13, SQLite 3.45.1, FFmpeg 6.1.1, 4 vCPU); the test code is in Appendix E:

| Test | Result |
|---|---|
| 300 concurrent `enqueue` calls over 100 distinct keys | Exactly 100 jobs created; every duplicate returned the existing job ID |
| 8 concurrent async workers draining 100 jobs | Every job claimed exactly once (100 claims, 100 distinct IDs) |
| Enqueue a key whose job already succeeded | Returned the succeeded job, `created=false` |
| Lease expiry (lease 2 s, worker "dies") | Job re-queued with `attempts=2`; after the second expiry with `max_attempts=2` it became `failed`; a new enqueue with the same key then created a fresh job |
| Cancel a running job | Next `heartbeat()` returned `False` |
| `run_ffmpeg` normal render (4 s lavfi) | Progress callback reached fraction 0.99, `progress=end` seen |
| Wall-clock timeout 3 s on an endless `-re` source | `FFmpegTimeout` after 3.1 s; `pgrep` found no surviving ffmpeg |
| Stall watchdog 3 s on a FIFO that never delivers data | `FFmpegTimeout("no progress")` after 5.0 s; process group killed |
| Task cancellation during a render | ffmpeg gone 0.5 s after `task.cancel()` |
| Non-existent input | `FFmpegError` with non-zero code and the file name in the stderr tail |
| End-to-end worker loop (2 slots): one 3 s 1080×1920 render + one 60 s real-time render cancelled after 3 s | First job `succeeded`, output published as `{key}.mp4`; second `cancelled` with events `running → cancelled`; no temp dirs left; no ffmpeg left |

Not tested here: the ARQ adapter (Appendix D) and anything that needs a running Redis or Docker daemon.

---

## Appendix A — `clipforge/queue/sqlite_queue.py` (tested)

```python
"""Zero-dependency SQLite job queue (reference implementation for WORKER_ARCHITECTURE.md)."""
from __future__ import annotations

import asyncio
import json
import os
import socket
import sqlite3
import time
import uuid
from dataclasses import dataclass
from typing import Any, Optional

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
CREATE TABLE IF NOT EXISTS jobs (
    id              TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL,
    state           TEXT NOT NULL CHECK (state IN ('queued','running','succeeded','failed','cancelled')),
    payload         TEXT NOT NULL,
    priority        INTEGER NOT NULL DEFAULT 0,
    attempts        INTEGER NOT NULL DEFAULT 0,
    max_attempts    INTEGER NOT NULL DEFAULT 3,
    run_after       REAL NOT NULL,
    lease_owner     TEXT,
    lease_expires   REAL,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    result          TEXT,
    error           TEXT,
    created_at      REAL NOT NULL,
    updated_at      REAL NOT NULL
);
-- one live-or-successful job per key; failed/cancelled jobs do not block a new attempt
CREATE UNIQUE INDEX IF NOT EXISTS jobs_idem_live
    ON jobs(idempotency_key) WHERE state IN ('queued','running','succeeded');
CREATE INDEX IF NOT EXISTS jobs_ready ON jobs(state, priority DESC, run_after, created_at);
CREATE TABLE IF NOT EXISTS job_events (
    job_id TEXT NOT NULL, seq INTEGER NOT NULL, event TEXT NOT NULL, ts REAL NOT NULL,
    PRIMARY KEY (job_id, seq)
);
"""


@dataclass
class Job:
    id: str
    idempotency_key: str
    state: str
    payload: dict
    attempts: int
    created: bool = False  # True if this enqueue created it


class SQLiteQueue:
    def __init__(self, path: str, lease_seconds: float = 60.0):
        self.path, self.lease_seconds = path, lease_seconds
        self.owner = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        con = self._connect()
        con.executescript(SCHEMA)
        con.close()

    def _connect(self) -> sqlite3.Connection:
        # isolation_level=None: we issue BEGIN IMMEDIATE ourselves (takes the write lock up front,
        # so two claimers can never read the same 'queued' row and both update it).
        con = sqlite3.connect(self.path, timeout=30, isolation_level=None, check_same_thread=False)
        con.execute("PRAGMA busy_timeout=30000")
        return con

    def _tx(self, fn):
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            out = fn(con)
            con.execute("COMMIT")
            return out
        except BaseException:
            con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    # ---------------- producer side ----------------
    def _enqueue(self, key: str, payload: dict, max_attempts: int, priority: int) -> Job:
        now = time.time()
        jid = uuid.uuid4().hex

        def fn(con):
            row = con.execute(
                "INSERT INTO jobs (id, idempotency_key, state, payload, priority, max_attempts, run_after,"
                " created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)"
                " ON CONFLICT(idempotency_key) WHERE state IN ('queued','running','succeeded') DO NOTHING"
                " RETURNING id",
                (jid, key, "queued", json.dumps(payload), priority, max_attempts, now, now, now),
            ).fetchone()
            if row:
                return Job(jid, key, "queued", payload, 0, created=True)
            r = con.execute(
                "SELECT id, state, payload, attempts FROM jobs WHERE idempotency_key=? "
                "AND state IN ('queued','running','succeeded')", (key,)).fetchone()
            return Job(r[0], key, r[1], json.loads(r[2]), r[3], created=False)

        return self._tx(fn)

    async def enqueue(self, key: str, payload: dict, max_attempts: int = 3, priority: int = 0) -> Job:
        return await asyncio.to_thread(self._enqueue, key, payload, max_attempts, priority)

    # ---------------- worker side ----------------
    def _claim(self) -> Optional[Job]:
        now = time.time()

        def fn(con):
            # 1) recover expired leases (crashed worker) -> back to queue, or fail if out of attempts
            con.execute(
                "UPDATE jobs SET state = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'queued' END,"
                " error = CASE WHEN attempts >= max_attempts THEN 'lease expired (worker lost)' ELSE error END,"
                " lease_owner=NULL, lease_expires=NULL, updated_at=? "
                "WHERE state='running' AND lease_expires < ?", (now, now))
            # 2) claim one ready job atomically
            r = con.execute(
                "UPDATE jobs SET state='running', attempts=attempts+1, lease_owner=?, lease_expires=?, updated_at=? "
                "WHERE id = (SELECT id FROM jobs WHERE state='queued' AND run_after <= ? AND cancel_requested=0 "
                "            ORDER BY priority DESC, created_at LIMIT 1) "
                "RETURNING id, idempotency_key, payload, attempts",
                (self.owner, now + self.lease_seconds, now, now)).fetchone()
            return Job(r[0], r[1], "running", json.loads(r[2]), r[3]) if r else None

        return self._tx(fn)

    async def claim(self) -> Optional[Job]:
        return await asyncio.to_thread(self._claim)

    def _heartbeat(self, job_id: str) -> bool:
        """Extend the lease. Returns False if we lost the job or cancellation was requested."""
        now = time.time()

        def fn(con):
            r = con.execute(
                "UPDATE jobs SET lease_expires=?, updated_at=? WHERE id=? AND lease_owner=? AND state='running' "
                "RETURNING cancel_requested", (now + self.lease_seconds, now, job_id, self.owner)).fetchone()
            return bool(r) and r[0] == 0

        return self._tx(fn)

    async def heartbeat(self, job_id: str) -> bool:
        return await asyncio.to_thread(self._heartbeat, job_id)

    def _finish(self, job_id: str, state: str, result: Any = None, error: str | None = None,
                retry_in: float | None = None) -> None:
        now = time.time()

        def fn(con):
            if retry_in is not None:
                con.execute(
                    "UPDATE jobs SET state = CASE WHEN attempts >= max_attempts THEN 'failed' ELSE 'queued' END,"
                    " run_after=?, error=?, lease_owner=NULL, lease_expires=NULL, updated_at=? "
                    "WHERE id=? AND lease_owner=?", (now + retry_in, error, now, job_id, self.owner))
            else:
                con.execute(
                    "UPDATE jobs SET state=?, result=?, error=?, lease_owner=NULL, lease_expires=NULL, updated_at=? "
                    "WHERE id=? AND lease_owner=?",
                    (state, json.dumps(result) if result is not None else None, error, now, job_id, self.owner))

        self._tx(fn)

    async def finish(self, job_id: str, state: str, **kw) -> None:
        await asyncio.to_thread(self._finish, job_id, state, **kw)

    def _cancel(self, job_id: str) -> str:
        now = time.time()

        def fn(con):
            con.execute("UPDATE jobs SET state='cancelled', updated_at=? WHERE id=? AND state='queued'", (now, job_id))
            con.execute("UPDATE jobs SET cancel_requested=1, updated_at=? WHERE id=? AND state='running'", (now, job_id))
            return con.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()[0]

        return self._tx(fn)

    async def cancel(self, job_id: str) -> str:
        return await asyncio.to_thread(self._cancel, job_id)

    def _append_event(self, job_id: str, event: dict) -> int:
        def fn(con):
            seq = con.execute("SELECT COALESCE(MAX(seq),0)+1 FROM job_events WHERE job_id=?", (job_id,)).fetchone()[0]
            con.execute("INSERT INTO job_events VALUES (?,?,?,?)", (job_id, seq, json.dumps(event), time.time()))
            return seq

        return self._tx(fn)

    async def append_event(self, job_id: str, event: dict) -> int:
        return await asyncio.to_thread(self._append_event, job_id, event)

    # ---------------- readers (API / WebSocket) ----------------
    def _get(self, job_id: str) -> Optional[dict]:
        con = self._connect()
        try:
            r = con.execute("SELECT id, idempotency_key, state, attempts, max_attempts, cancel_requested, result, error,"
                            " created_at, updated_at FROM jobs WHERE id=?", (job_id,)).fetchone()
        finally:
            con.close()
        if not r:
            return None
        keys = ("id", "idempotency_key", "state", "attempts", "max_attempts", "cancel_requested", "result", "error",
                "created_at", "updated_at")
        d = dict(zip(keys, r))
        d["result"] = json.loads(d["result"]) if d["result"] else None
        return d

    async def get(self, job_id: str) -> Optional[dict]:
        return await asyncio.to_thread(self._get, job_id)

    def _events_after(self, job_id: str, after_seq: int, limit: int = 500) -> list[tuple[int, dict]]:
        con = self._connect()
        try:
            rows = con.execute("SELECT seq, event FROM job_events WHERE job_id=? AND seq>? ORDER BY seq LIMIT ?",
                               (job_id, after_seq, limit)).fetchall()
        finally:
            con.close()
        return [(s, json.loads(e)) for s, e in rows]

    async def events_after(self, job_id: str, after_seq: int = 0) -> list[tuple[int, dict]]:
        return await asyncio.to_thread(self._events_after, job_id, after_seq)

    def _prune(self, older_than_s: float) -> int:
        cutoff = time.time() - older_than_s

        def fn(con):
            con.execute("DELETE FROM job_events WHERE job_id IN (SELECT id FROM jobs WHERE state IN "
                        "('succeeded','failed','cancelled') AND updated_at < ?)", (cutoff,))
            return con.execute("DELETE FROM jobs WHERE state IN ('failed','cancelled') AND updated_at < ?",
                               (cutoff,)).rowcount

        return self._tx(fn)
```

## Appendix B — `clipforge/ffmpeg/runner.py` (tested)

```python
"""FFmpeg subprocess with progress parsing, wall-clock timeout, stall watchdog and group kill."""
from __future__ import annotations

import asyncio
import collections
import os
import signal
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional


class FFmpegError(RuntimeError):
    def __init__(self, msg: str, returncode: int | None, stderr_tail: str):
        super().__init__(f"{msg} (rc={returncode})\n{stderr_tail}")
        self.returncode, self.stderr_tail = returncode, stderr_tail


class FFmpegTimeout(FFmpegError):
    pass


@dataclass
class Progress:
    out_time_s: float = 0.0
    frame: int = 0
    speed: Optional[float] = None
    done: bool = False
    raw: dict = field(default_factory=dict)


async def _kill_group(proc: asyncio.subprocess.Process, grace: float) -> None:
    """SIGTERM the whole process group, then SIGKILL after `grace` seconds."""
    if proc.returncode is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
    except ProcessLookupError:
        return
    for sig, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, 5.0)):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(proc.wait(), wait)
            return
        except asyncio.TimeoutError:
            continue


async def run_ffmpeg(
    args: list[str],
    *,
    total_seconds: float,
    on_progress: Callable[[Progress, float], Awaitable[None]] | None = None,
    timeout_s: float,
    stall_timeout_s: float = 60.0,
    kill_grace_s: float = 5.0,
    cwd: str | None = None,
    stderr_lines: int = 200,
) -> Progress:
    """Run `ffmpeg <args>`; args must not contain -progress/-nostats/-nostdin (added here)."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-nostats", "-progress", "pipe:1", *args]
    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=cwd,
        start_new_session=True,  # own process group -> killpg reaches every child
    )
    tail: collections.deque[str] = collections.deque(maxlen=stderr_lines)
    prog = Progress()
    last_advance = time.monotonic()

    async def read_stderr():
        assert proc.stderr
        async for line in proc.stderr:
            tail.append(line.decode("utf-8", "replace").rstrip())

    async def read_progress():
        nonlocal last_advance
        assert proc.stdout
        block: dict[str, str] = {}
        async for raw in proc.stdout:
            k, _, v = raw.decode("utf-8", "replace").strip().partition("=")
            block[k] = v
            if k != "progress":
                continue
            t_us = block.get("out_time_us") or block.get("out_time_ms")  # both are microseconds
            t = int(t_us) / 1e6 if t_us and t_us.lstrip("-").isdigit() else prog.out_time_s
            if t > prog.out_time_s or v == "end":
                last_advance = time.monotonic()
            prog.out_time_s = max(prog.out_time_s, t)
            prog.frame = int(block.get("frame", prog.frame) or 0)
            sp = block.get("speed", "").rstrip("x")
            prog.speed = float(sp) if sp.replace(".", "", 1).isdigit() else prog.speed
            prog.done, prog.raw = v == "end", dict(block)
            if on_progress:
                await on_progress(prog, min(1.0, prog.out_time_s / total_seconds) if total_seconds else 0.0)
            block = {}

    async def watchdog():
        start = time.monotonic()
        while True:
            await asyncio.sleep(1.0)
            now = time.monotonic()
            if now - start > timeout_s:
                raise FFmpegTimeout(f"ffmpeg exceeded {timeout_s:.0f}s wall clock", None, "\n".join(tail))
            if now - last_advance > stall_timeout_s:
                raise FFmpegTimeout(f"ffmpeg made no progress for {stall_timeout_s:.0f}s", None, "\n".join(tail))

    readers = asyncio.gather(read_stderr(), read_progress())
    dog = asyncio.create_task(watchdog())
    waiter = asyncio.create_task(proc.wait())
    try:
        done, _ = await asyncio.wait({dog, waiter}, return_when=asyncio.FIRST_COMPLETED)
        if dog in done:
            dog.result()  # re-raises FFmpegTimeout
        await readers
    except BaseException:  # timeout, CancelledError (job cancelled / worker shutdown), anything
        await _kill_group(proc, kill_grace_s)
        raise
    finally:
        dog.cancel()
        if not readers.done():
            readers.cancel()
    if proc.returncode != 0:
        raise FFmpegError("ffmpeg failed", proc.returncode, "\n".join(tail))
    return prog


def render_timeout(total_seconds: float, fps: int, factor_30: float = 6.0, base_s: float = 120.0,
                   cap_s: float = 3 * 3600) -> float:
    """Wall-clock budget: base + factor x content length (x2 at 60 fps). Calibrate factor from BENCHMARK_PLAN p99."""
    factor = factor_30 * (2 if fps >= 60 else 1)
    return min(cap_s, base_s + factor * total_seconds)
```

## Appendix C — `clipforge/worker/loop.py` (tested)

```python
"""Reference worker loop: claim -> per-attempt temp dir -> render with heartbeat/cancel -> atomic publish."""
from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import time
from typing import Awaitable, Callable

from sqlite_queue import SQLiteQueue

# render(job_payload, work_dir, emit) -> path of the finished file inside work_dir
RenderFn = Callable[[dict, str, Callable[[dict], Awaitable[None]]], Awaitable[str]]


class JobCancelled(Exception):
    pass


async def run_one(q: SQLiteQueue, render: RenderFn, tmp_root: str, out_root: str) -> bool:
    job = await q.claim()
    if job is None:
        return False
    work = os.path.join(tmp_root, f"{job.id}.a{job.attempts}")  # one dir per attempt: never reuse half-written state
    os.makedirs(work, exist_ok=False)
    seq_state = {"last_emit": 0.0}

    async def emit(ev: dict) -> None:
        # throttle progress to <= 4/s; state changes always go through
        now = time.monotonic()
        if ev.get("type") == "progress" and now - seq_state["last_emit"] < 0.25:
            return
        seq_state["last_emit"] = now
        await q.append_event(job.id, {"ts": time.time(), "attempt": job.attempts, **ev})

    render_task = asyncio.create_task(render(job.payload, work, emit))

    async def heartbeat_loop():
        while True:
            await asyncio.sleep(q.lease_seconds / 3)
            if not await q.heartbeat(job.id):  # cancel requested or lease lost
                render_task.cancel()  # CancelledError reaches run_ffmpeg -> process group killed
                return

    hb = asyncio.create_task(heartbeat_loop())
    await emit({"type": "state", "state": "running"})
    try:
        produced = await render_task
        key = job.idempotency_key
        final = os.path.join(out_root, f"{key}.mp4")  # content-addressed: a duplicate run writes the same name
        partial = final + f".partial-{job.id}"
        shutil.move(produced, partial)  # same filesystem as out_root -> cheap
        os.replace(partial, final)  # atomic publish
        await q.finish(job.id, "succeeded", result={"output": final})
        await emit({"type": "state", "state": "succeeded", "output": final})
    except asyncio.CancelledError:
        info = await q.get(job.id)
        if info and info["cancel_requested"]:
            await q.finish(job.id, "cancelled", error="cancelled by user")
            await emit({"type": "state", "state": "cancelled"})
        else:
            raise  # worker shutdown: leave the lease to expire -> job is retried elsewhere
    except Exception as e:  # noqa: BLE001
        retryable = not isinstance(e, ValueError)  # e.g. validation errors are permanent
        await q.finish(job.id, "failed", error=str(e)[-4000:], retry_in=10.0 if retryable else None)
        await emit({"type": "state", "state": "retrying" if retryable else "failed", "error": str(e)[-500:]})
    finally:
        hb.cancel()
        with contextlib.suppress(BaseException):
            await hb
        shutil.rmtree(work, ignore_errors=True)
    return True


def janitor(tmp_root: str, out_root: str, older_than_s: float = 6 * 3600) -> int:
    """Run at worker start: remove attempt dirs and .partial files left by a killed worker."""
    cutoff, n = time.time() - older_than_s, 0
    for root, pattern in ((tmp_root, None), (out_root, ".partial-")):
        if not os.path.isdir(root):
            continue
        for name in os.listdir(root):
            p = os.path.join(root, name)
            if (pattern is None or pattern in name) and os.path.getmtime(p) < cutoff:
                shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)
                n += 1
    return n


async def worker_main(q: SQLiteQueue, render: RenderFn, tmp_root: str, out_root: str, concurrency: int = 1,
                      idle_sleep: float = 0.5, stop: asyncio.Event | None = None) -> None:
    os.makedirs(tmp_root, exist_ok=True)
    os.makedirs(out_root, exist_ok=True)
    janitor(tmp_root, out_root)
    stop = stop or asyncio.Event()

    async def slot():
        while not stop.is_set():
            if not await run_one(q, render, tmp_root, out_root):
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(stop.wait(), idle_sleep)

    await asyncio.gather(*[slot() for _ in range(concurrency)])
```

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

## Appendix E — tests that produced §11

The tests import the modules by the flat file names they had while this document was written
(`sqlite_queue`, `ffmpeg_runner`, `worker`); in the package they live at the paths in Appendices A–C.

```python
# tests/queue/test_queue_and_runner.py
import asyncio
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(__file__))
from ffmpeg_runner import FFmpegError, FFmpegTimeout, run_ffmpeg  # noqa: E402
from sqlite_queue import SQLiteQueue  # noqa: E402


def pg_alive(pid):
    try:
        os.killpg(pid, 0)
        return True
    except ProcessLookupError:
        return False


async def test_queue():
    d = tempfile.mkdtemp()
    q = SQLiteQueue(os.path.join(d, "q.db"), lease_seconds=2)
    # idempotency: 300 enqueues of 100 distinct keys -> 100 jobs
    created = 0
    jobs = await asyncio.gather(*[q.enqueue(f"key-{i % 100}", {"i": i}) for i in range(300)])
    created = sum(j.created for j in jobs)
    ids_per_key = {}
    for j in jobs:
        ids_per_key.setdefault(j.idempotency_key, set()).add(j.id)
    assert created == 100 and all(len(v) == 1 for v in ids_per_key.values()), (created,)
    # 8 concurrent workers, each job claimed exactly once
    claimed = []

    async def worker():
        while True:
            j = await q.claim()
            if not j:
                return
            claimed.append(j.id)
            await q.finish(j.id, "succeeded", result={"ok": True})

    await asyncio.gather(*[worker() for _ in range(8)])
    assert len(claimed) == 100 and len(set(claimed)) == 100, len(claimed)
    # succeeded key still dedups
    again = await q.enqueue("key-5", {})
    assert not again.created and again.state == "succeeded"
    # lease expiry -> requeue, then attempts exhausted -> failed
    j = await q.enqueue("crashy", {}, max_attempts=2)
    c1 = await q.claim(); assert c1.id == j.id
    await asyncio.sleep(2.2)
    c2 = await q.claim(); assert c2 and c2.id == j.id and c2.attempts == 2
    await asyncio.sleep(2.2)
    assert await q.claim() is None
    # failed key no longer blocks a new attempt
    j2 = await q.enqueue("crashy", {})
    assert j2.created and j2.id != j.id
    # cancel of a running job is seen by heartbeat
    c3 = await q.claim(); assert await q.heartbeat(c3.id)
    await q.cancel(c3.id); assert not await q.heartbeat(c3.id)
    print("queue: OK (idempotency 300->100, 8 workers x 100 jobs claimed once, lease expiry, cancel)")


async def test_runner():
    events = []

    async def on_p(p, frac):
        events.append(frac)

    # 1) normal run with progress
    p = await run_ffmpeg(["-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=4", "-f", "null", "-"],
                         total_seconds=4, on_progress=on_p, timeout_s=60)
    assert p.done and events[-1] >= 0.99, events[-3:]
    # 2) wall-clock timeout kills the process group
    t0 = time.monotonic()
    try:
        await run_ffmpeg(["-re", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=30", "-f", "null", "-"],
                         total_seconds=600, timeout_s=3, kill_grace_s=2)
        raise AssertionError("expected timeout")
    except FFmpegTimeout:
        pass
    took = time.monotonic() - t0
    out = subprocess.run(["pgrep", "-f", "testsrc2=s=320x240"], capture_output=True, text=True).stdout.strip()
    assert not out, f"ffmpeg survived: {out}"
    # 3) stall watchdog: a source that never produces frames (reads a FIFO nobody writes)
    fifo = os.path.join(tempfile.mkdtemp(), "never.fifo")
    os.mkfifo(fifo)
    holder = open(fifo, "w+b", buffering=0)  # keeps the FIFO open but never writes
    t1 = time.monotonic()
    try:
        await run_ffmpeg(["-f", "s16le", "-ar", "48000", "-ac", "1", "-i", fifo, "-f", "null", "-"],
                         total_seconds=10, timeout_s=60, stall_timeout_s=3, kill_grace_s=2)
        raise AssertionError("expected stall")
    except FFmpegTimeout as e:
        assert "no progress" in str(e)
    stall_took = time.monotonic() - t1
    holder.close()
    # 4) cancellation (job cancelled / worker shutdown) kills ffmpeg
    task = asyncio.create_task(run_ffmpeg(["-re", "-f", "lavfi", "-i", "testsrc2=s=320x200:r=30", "-f", "null", "-"],
                                          total_seconds=600, timeout_s=600))
    await asyncio.sleep(1.5)
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    await asyncio.sleep(0.5)
    out = subprocess.run(["pgrep", "-f", "testsrc2=s=320x200"], capture_output=True, text=True).stdout.strip()
    assert not out, f"ffmpeg survived cancel: {out}"
    # 5) real failure surfaces stderr tail
    try:
        await run_ffmpeg(["-i", "/nonexistent.mp4", "-f", "null", "-"], total_seconds=1, timeout_s=30)
        raise AssertionError("expected failure")
    except FFmpegTimeout:
        raise
    except FFmpegError as e:
        assert e.returncode != 0 and "nonexistent" in e.stderr_tail
    print(f"runner: OK (progress reached {events[-1]:.2f} in {len(events)} events; timeout kill after {took:.1f}s; "
          f"stall kill after {stall_took:.1f}s; cancel kill; error tail)")


asyncio.run(test_queue())
asyncio.run(test_runner())
```

```python
# tests/queue/test_worker_e2e.py
import asyncio
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(__file__))
from ffmpeg_runner import run_ffmpeg  # noqa: E402
from sqlite_queue import SQLiteQueue  # noqa: E402
from worker import worker_main  # noqa: E402


async def render(payload, work, emit):
    out = os.path.join(work, "out.mp4")
    d = payload["seconds"]

    async def prog(p, frac):
        await emit({"type": "progress", "fraction": round(frac, 4), "out_time_s": p.out_time_s, "speed": p.speed})

    await run_ffmpeg(["-y", *(["-re"] if payload.get("realtime") else []),
                      "-f", "lavfi", "-i", f"testsrc2=s=1080x1920:r=30:d={d}", "-c:v", "libx264", "-preset",
                      "ultrafast", "-pix_fmt", "yuv420p", out],
                     total_seconds=d, on_progress=prog, timeout_s=120)
    return out


async def main():
    d = tempfile.mkdtemp()
    q = SQLiteQueue(os.path.join(d, "q.db"), lease_seconds=3)
    tmp, out = os.path.join(d, "tmp"), os.path.join(d, "out")
    stop = asyncio.Event()
    w = asyncio.create_task(worker_main(q, render, tmp, out, concurrency=2, stop=stop))
    ok = await q.enqueue("ok-key", {"seconds": 3})
    dup = await q.enqueue("ok-key", {"seconds": 3})
    assert dup.id == ok.id and not dup.created
    slow = await q.enqueue("slow-key", {"seconds": 60, "realtime": True})
    await asyncio.sleep(3)
    print("cancel ->", await q.cancel(slow.id))
    for _ in range(60):
        a, b = await q.get(ok.id), await q.get(slow.id)
        if a["state"] == "succeeded" and b["state"] == "cancelled":
            break
        await asyncio.sleep(0.5)
    stop.set()
    await w
    assert a["state"] == "succeeded" and os.path.exists(a["result"]["output"]), a
    assert b["state"] == "cancelled", b
    assert os.listdir(tmp) == [], os.listdir(tmp)
    assert not subprocess.run(["pgrep", "-f", "d=60"], capture_output=True).stdout
    evs = await q.events_after(ok.id)
    kinds = [e["type"] for _, e in evs]
    print(f"ok job: {len(evs)} events, last={evs[-1][1]['state']}, progress events={kinds.count('progress')}")
    print("slow job events:", [e.get("state") for _, e in await q.events_after(slow.id) if e["type"] == "state"])
    print("tmp dirs left:", os.listdir(tmp), "| outputs:", os.listdir(out))


asyncio.run(main())
```
