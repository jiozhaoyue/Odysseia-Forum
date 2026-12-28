"""Contract & multi-process concurrency tests for SQLiteJobQueueAdapter."""

from __future__ import annotations

import multiprocessing
import tempfile
import time
import unittest
from pathlib import Path

from ody_adapters.queue.sqlite_queue import SQLiteJobQueueAdapter


def _claim_all_worker(db_path: str, owner: str, out_q: multiprocessing.Queue) -> None:
    q = SQLiteJobQueueAdapter(db_path, busy_timeout_ms=15000)
    claimed_ids: list[str] = []
    try:
        while True:
            jobs = q.claim(owner, limit=2, lease_seconds=30)
            if not jobs:
                break
            for job in jobs:
                claimed_ids.append(job.dedupe_key)
                q.ack(job.job_id, owner)
    finally:
        q.close()
    out_q.put(claimed_ids)


class QueueContractTests(unittest.TestCase):
    def test_dedupe_priority_lease_reclaim_and_dead_letter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            q = SQLiteJobQueueAdapter(Path(tmp) / "jobs.db")
            self.assertTrue(q.enqueue(dedupe_key="k1", kind="fetch_thread", payload={}, priority=5))
            self.assertFalse(q.enqueue(dedupe_key="k1", kind="fetch_thread", payload={}, priority=1))
            self.assertTrue(q.enqueue(dedupe_key="k2", kind="fetch_thread", payload={}, priority=1))

            # Priority 1 claimed before priority 5
            first = q.claim("w1", limit=1, lease_seconds=1)
            self.assertEqual(first[0].dedupe_key, "k2")

            # Wait for lease expiry and reclaim by another owner
            time.sleep(1.05)
            reclaimed = q.claim("w2", limit=1, lease_seconds=10)
            self.assertEqual(reclaimed[0].dedupe_key, "k2")
            self.assertEqual(reclaimed[0].attempts, 2)

            q.nack(reclaimed[0].job_id, "w2", "boom", delay_seconds=0, max_attempts=2)
            self.assertEqual(q.stats()["dead"], 1)
            q.close()

    def test_multiprocess_claim_zero_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = str(Path(tmp) / "jobs.db")
            q = SQLiteJobQueueAdapter(db)
            total = 40
            for i in range(total):
                q.enqueue(dedupe_key=f"job-{i}", kind="fetch_thread", payload={"i": i}, priority=5)
            q.close()

            out_q: multiprocessing.Queue = multiprocessing.Queue()
            procs = [
                multiprocessing.Process(target=_claim_all_worker, args=(db, f"proc-{i}", out_q))
                for i in range(4)
            ]
            for p in procs:
                p.start()
            for p in procs:
                p.join(timeout=15)
                self.assertEqual(p.exitcode, 0)

            all_claimed: list[str] = []
            for _ in range(4):
                all_claimed.extend(out_q.get(timeout=5))

            self.assertEqual(len(all_claimed), total)
            self.assertEqual(len(set(all_claimed)), total)

            q_check = SQLiteJobQueueAdapter(db)
            self.assertEqual(q_check.stats()["done"], total)
            q_check.close()


if __name__ == "__main__":
    unittest.main()
