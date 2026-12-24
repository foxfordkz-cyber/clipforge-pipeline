"""Zero-dependency SQLite job queue (design: WORKER_ARCHITECTURE.md).

Every state change and its event are written in one transaction, so a client that follows the
events always sees how a job ended.
"""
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

# A running job lost its worker, or its attempt failed and may be retried. SQLite evaluates this on
# the row before the update.
AFTER_ATTEMPT = ("CASE WHEN cancel_requested THEN 'cancelled' WHEN attempts >= max_attempts THEN 'failed'"
                 " ELSE 'queued' END")


@dataclass
class Job:
    id: str
    idempotency_key: str
    state: str
    payload: dict
    attempts: int
    created: bool = False  # True if this enqueue created it


class SQLiteQueue:
    """The instance is the lease owner: give each worker slot its own, or slots cannot tell their leases apart."""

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
            if con.in_transaction:  # not when BEGIN failed: a second error would hide the reason
                con.execute("ROLLBACK")
            raise
        finally:
            con.close()

    @staticmethod
    def _add_event(con: sqlite3.Connection, job_id: str, event: dict) -> int:
        seq = con.execute("SELECT COALESCE(MAX(seq),0)+1 FROM job_events WHERE job_id=?", (job_id,)).fetchone()[0]
        now = time.time()
        con.execute("INSERT INTO job_events VALUES (?,?,?,?)", (job_id, seq, json.dumps({"ts": now, **event}), now))
        return seq

    def _add_state(self, con: sqlite3.Connection, job_id: str, state: str, **fields: Any) -> None:
        fields = {k: v for k, v in fields.items() if v is not None}
        self._add_event(con, job_id, {"type": "state", "state": state, **fields})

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
                self._add_state(con, jid, "queued")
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
            # 1) recover expired leases (crashed worker)
            lost = "lease expired (worker lost)"
            for jid, state, attempt in con.execute(
                    f"UPDATE jobs SET state = {AFTER_ATTEMPT}, error=?, lease_owner=NULL, lease_expires=NULL,"
                    " updated_at=? WHERE state='running' AND lease_expires < ? RETURNING id, state, attempts",
                    (lost, now, now)).fetchall():
                self._add_state(con, jid, "retrying" if state == "queued" else state, attempt=attempt, error=lost)
            # 2) claim one ready job atomically
            r = con.execute(
                "UPDATE jobs SET state='running', attempts=attempts+1, lease_owner=?, lease_expires=?, updated_at=? "
                "WHERE id = (SELECT id FROM jobs WHERE state='queued' AND run_after <= ? "
                "            ORDER BY priority DESC, created_at LIMIT 1) "
                "RETURNING id, idempotency_key, payload, attempts",
                (self.owner, now + self.lease_seconds, now, now)).fetchone()
            if not r:
                return None
            self._add_state(con, r[0], "running", attempt=r[3])
            return Job(r[0], r[1], "running", json.loads(r[2]), r[3])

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
                retry_in: float | None = None) -> Optional[str]:
        now = time.time()

        def fn(con):
            if retry_in is not None:
                row = con.execute(
                    f"UPDATE jobs SET state = {AFTER_ATTEMPT},"
                    " run_after=?, error=?, lease_owner=NULL, lease_expires=NULL, updated_at=? "
                    "WHERE id=? AND lease_owner=? RETURNING state, attempts",
                    (now + retry_in, error, now, job_id, self.owner)).fetchone()
            else:
                row = con.execute(
                    "UPDATE jobs SET state=?, result=?, error=?, lease_owner=NULL, lease_expires=NULL, updated_at=? "
                    "WHERE id=? AND lease_owner=? RETURNING state, attempts",
                    (state, json.dumps(result) if result is not None else None, error, now, job_id,
                     self.owner)).fetchone()
            if not row:
                return None
            new, attempt = row
            self._add_state(con, job_id, "retrying" if new == "queued" else new, attempt=attempt,
                            error=error and error[-500:],
                            output=result.get("output") if isinstance(result, dict) else None)
            return new

        return self._tx(fn)

    async def finish(self, job_id: str, state: str, **kw) -> Optional[str]:
        """End this attempt. Returns the job's new state, or None if the lease was lost and nothing changed."""
        return await asyncio.to_thread(self._finish, job_id, state, **kw)

    def _cancel(self, job_id: str) -> str:
        now = time.time()

        def fn(con):
            if con.execute("UPDATE jobs SET state='cancelled', updated_at=? WHERE id=? AND state='queued'",
                           (now, job_id)).rowcount:
                self._add_state(con, job_id, "cancelled")
            con.execute("UPDATE jobs SET cancel_requested=1, updated_at=? WHERE id=? AND state='running'", (now, job_id))
            return con.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()[0]

        return self._tx(fn)

    async def cancel(self, job_id: str) -> str:
        return await asyncio.to_thread(self._cancel, job_id)

    def _append_event(self, job_id: str, event: dict) -> int:
        return self._tx(lambda con: self._add_event(con, job_id, event))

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
