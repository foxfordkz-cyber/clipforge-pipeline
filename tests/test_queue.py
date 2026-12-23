import asyncio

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
