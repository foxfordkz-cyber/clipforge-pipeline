import asyncio
import sqlite3
import time

import pytest

from clipforge.queue.sqlite_queue import SQLiteQueue


@pytest.fixture
def db(tmp_path):
    return str(tmp_path / "q.db")


def test_300_concurrent_enqueues_of_100_keys_create_100_jobs_each_claimed_once(db):
    async def run():
        q = SQLiteQueue(db)
        jobs = await asyncio.gather(*[q.enqueue(f"key-{i % 100}", {"i": i}) for i in range(300)])
        ids_per_key = {}
        for j in jobs:
            ids_per_key.setdefault(j.idempotency_key, set()).add(j.id)
        assert sum(j.created for j in jobs) == 100
        assert all(len(ids) == 1 for ids in ids_per_key.values())

        claimed = []

        async def worker():
            while j := await q.claim():
                claimed.append(j.id)
                await q.finish(j.id, "succeeded", result={"ok": True})

        await asyncio.gather(*[worker() for _ in range(8)])
        assert len(claimed) == 100 and len(set(claimed)) == 100

        again = await q.enqueue("key-5", {})
        assert not again.created and again.state == "succeeded"

    asyncio.run(run())


def test_expired_lease_requeues_the_job_until_its_attempts_run_out(db):
    async def run():
        q = SQLiteQueue(db, lease_seconds=0.3)
        j = await q.enqueue("crashy", {}, max_attempts=2)
        first = await q.claim()
        assert first.id == j.id
        await asyncio.sleep(0.5)
        second = await q.claim()
        assert second.id == j.id and second.attempts == 2
        await asyncio.sleep(0.5)
        assert await q.claim() is None
        assert (await q.get(j.id))["state"] == "failed"
        # a failed key no longer blocks a new attempt
        j2 = await q.enqueue("crashy", {})
        assert j2.created and j2.id != j.id

    asyncio.run(run())


def test_heartbeat_reports_a_cancel_request(db):
    async def run():
        q = SQLiteQueue(db)
        await q.enqueue("k", {})
        j = await q.claim()
        assert await q.heartbeat(j.id)
        await q.cancel(j.id)
        assert not await q.heartbeat(j.id)

    asyncio.run(run())


def expire_lease(q, job_id):
    """What the database looks like once a worker has died and its lease has run out."""
    q._tx(lambda con: con.execute("UPDATE jobs SET lease_expires=? WHERE id=?", (time.time() - 1, job_id)))


async def states(q, job_id):
    return [e["state"] for _, e in await q.events_after(job_id) if e["type"] == "state"]


@pytest.mark.parametrize("how", ["worker dies", "render fails and is retried"])
def test_cancelled_job_ends_as_cancelled_when_its_worker_never_confirms(db, how):
    async def run():
        q = SQLiteQueue(db)
        j = await q.enqueue("k", {})
        await q.claim()
        await q.cancel(j.id)
        if how == "worker dies":
            expire_lease(q, j.id)
        else:
            await q.finish(j.id, "failed", error="boom", retry_in=0)
        assert await q.claim() is None
        assert (await q.get(j.id))["state"] == "cancelled"
        assert (await states(q, j.id))[-1] == "cancelled"
        assert (await q.enqueue("k", {})).created, "the same timeline can be submitted again"

    asyncio.run(run())


def test_every_state_change_is_recorded_as_an_event(db):
    async def run():
        q = SQLiteQueue(db)
        lost = await q.enqueue("worker dies twice", {}, max_attempts=2)
        for _ in range(2):
            await q.claim()
            expire_lease(q, lost.id)
        assert await q.claim() is None
        assert await states(q, lost.id) == ["queued", "running", "retrying", "running", "failed"]

        unwanted = await q.enqueue("cancelled before it starts", {})
        await q.cancel(unwanted.id)
        assert await states(q, unwanted.id) == ["queued", "cancelled"]

    asyncio.run(run())


def test_a_locked_database_is_reported_as_locked(db, monkeypatch):
    q = SQLiteQueue(db)
    connect = q._connect

    def impatient():
        con = connect()
        con.execute("PRAGMA busy_timeout=20")
        return con

    monkeypatch.setattr(q, "_connect", impatient)
    other = sqlite3.connect(db, isolation_level=None)
    other.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(sqlite3.OperationalError, match="database is locked"):
            q._claim()
    finally:
        other.close()
