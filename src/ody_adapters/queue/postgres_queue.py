"""PostgreSQL JobQueueAdapter using SELECT ... FOR UPDATE SKIP LOCKED for lock-free concurrency."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

from ody_core.models import JobRecord

PG_QUEUE_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    dedupe_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    payload_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    priority INTEGER NOT NULL DEFAULT 5,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    run_after DOUBLE PRECISION NOT NULL DEFAULT 0,
    lease_owner TEXT,
    lease_until DOUBLE PRECISION NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pg_jobs_claim ON jobs(status, run_after, lease_until, priority, created_at);
"""


def _connect_pg(dsn: str) -> Any:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise RuntimeError(
            "postgres_queue adapter requires optional dependency: pip install 'odysseia-indexer[postgres]'"
        ) from exc
    return psycopg.connect(dsn, row_factory=dict_row, autocommit=False)


class PostgresJobQueueAdapter:
    name = "postgres_queue"

    def __init__(self, dsn: str, *, connection: Any = None) -> None:
        self.dsn = dsn
        self._conn = connection if connection is not None else _connect_pg(dsn)
        with self._conn.cursor() as cur:
            cur.execute(PG_QUEUE_SQL)
        self._conn.commit()

    def enqueue(
        self,
        *,
        dedupe_key: str,
        kind: str,
        payload: dict[str, Any],
        priority: int = 5,
        run_after: float = 0.0,
    ) -> bool:
        now = time.time()
        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO jobs (
                    job_id, dedupe_key, kind, payload_json, priority,
                    status, attempts, run_after, lease_until, created_at, updated_at
                ) VALUES (%s, %s, %s, %s::jsonb, %s, 'pending', 0, %s, 0, %s, %s)
                ON CONFLICT (dedupe_key) DO NOTHING
                """,
                (
                    uuid.uuid4().hex,
                    dedupe_key,
                    kind,
                    json.dumps(payload, ensure_ascii=False),
                    int(priority),
                    float(run_after),
                    now,
                    now,
                ),
            )
            inserted = cur.rowcount > 0
        self._conn.commit()
        return inserted

    def claim(self, owner: str, limit: int = 1, lease_seconds: int = 90) -> list[JobRecord]:
        now = time.time()
        lease_until = now + float(lease_seconds)
        with self._conn.cursor() as cur:
            cur.execute(
                """
                WITH picked AS (
                    SELECT job_id FROM jobs
                    WHERE (status = 'pending' AND run_after <= %s)
                       OR (status = 'leased' AND lease_until <= %s)
                    ORDER BY priority ASC, created_at ASC
                    LIMIT %s
                    FOR UPDATE SKIP LOCKED
                )
                UPDATE jobs j
                SET status = 'leased',
                    lease_owner = %s,
                    lease_until = %s,
                    attempts = j.attempts + 1,
                    updated_at = %s
                FROM picked
                WHERE j.job_id = picked.job_id
                RETURNING j.*
                """,
                (now, now, int(limit), owner, lease_until, now),
            )
            rows = cur.fetchall()
        self._conn.commit()
        out: list[JobRecord] = []
        for r in rows:
            payload = r["payload_json"]
            if isinstance(payload, str):
                payload = json.loads(payload)
            out.append(
                JobRecord(
                    job_id=str(r["job_id"]),
                    dedupe_key=str(r["dedupe_key"]),
                    kind=str(r["kind"]),  # type: ignore[arg-type]
                    payload=dict(payload or {}),
                    priority=int(r["priority"]),
                    status="leased",
                    attempts=int(r["attempts"]),
                    run_after=float(r["run_after"]),
                    lease_owner=owner,
                    lease_until=lease_until,
                    last_error=r["last_error"],
                )
            )
        return out

    def heartbeat(self, job_id: str, owner: str, lease_seconds: int = 90) -> bool:
        now = time.time()
        with self._conn.cursor() as cur:
            cur.execute(
                """
                UPDATE jobs SET lease_until = %s, updated_at = %s
                WHERE job_id = %s AND status = 'leased' AND lease_owner = %s
                """,
                (now + float(lease_seconds), now, job_id, owner),
            )
            ok = cur.rowcount > 0
        self._conn.commit()
        return ok

    def ack(self, job_id: str, owner: str) -> None:
        now = time.time()
        with self._conn.cursor() as cur:
            cur.execute(
                """
                UPDATE jobs SET status = 'done', lease_owner = NULL, lease_until = 0, updated_at = %s
                WHERE job_id = %s AND lease_owner = %s
                """,
                (now, job_id, owner),
            )
        self._conn.commit()

    def nack(
        self,
        job_id: str,
        owner: str,
        error: str,
        delay_seconds: float,
        max_attempts: int = 5,
    ) -> None:
        now = time.time()
        with self._conn.cursor() as cur:
            cur.execute(
                "SELECT attempts FROM jobs WHERE job_id = %s AND lease_owner = %s",
                (job_id, owner),
            )
            row = cur.fetchone()
            if not row:
                self._conn.commit()
                return
            if int(row["attempts"]) >= int(max_attempts):
                cur.execute(
                    """
                    UPDATE jobs
                    SET status = 'dead', lease_owner = NULL, lease_until = 0,
                        last_error = %s, updated_at = %s
                    WHERE job_id = %s
                    """,
                    (error[:1000], now, job_id),
                )
            else:
                cur.execute(
                    """
                    UPDATE jobs
                    SET status = 'pending', lease_owner = NULL, lease_until = 0,
                        run_after = %s, last_error = %s, updated_at = %s
                    WHERE job_id = %s
                    """,
                    (now + max(0.0, float(delay_seconds)), error[:1000], now, job_id),
                )
        self._conn.commit()

    def stats(self) -> dict[str, int]:
        with self._conn.cursor() as cur:
            cur.execute("SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status")
            rows = cur.fetchall()
        out = {"pending": 0, "leased": 0, "done": 0, "dead": 0}
        for r in rows:
            out[str(r["status"])] = int(r["cnt"])
        return out

    def close(self) -> None:
        self._conn.close()
