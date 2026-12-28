"""Cross-process safe SQLite job queue with atomic BEGIN IMMEDIATE lease claiming."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

from ody_core.models import JobRecord

_QUEUE_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    dedupe_key TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    priority INTEGER NOT NULL DEFAULT 5,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    run_after REAL NOT NULL DEFAULT 0,
    lease_owner TEXT,
    lease_until REAL NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_claim ON jobs(status, run_after, lease_until, priority, created_at);
"""


class SQLiteJobQueueAdapter:
    name = "sqlite_queue"

    def __init__(self, db_path: str | Path, *, busy_timeout_ms: int = 10000) -> None:
        self.db_path = Path(db_path).expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(
            str(self.db_path),
            timeout=busy_timeout_ms / 1000.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.executescript(_QUEUE_SQL)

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
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO jobs (
                    job_id, dedupe_key, kind, payload_json, priority,
                    status, attempts, run_after, lease_until, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'pending', 0, ?, 0, ?, ?)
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
            self._conn.execute("COMMIT")
            return cur.rowcount > 0
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def claim(self, owner: str, limit: int = 1, lease_seconds: int = 90) -> list[JobRecord]:
        now = time.time()
        lease_until = now + float(lease_seconds)
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            rows = self._conn.execute(
                """
                SELECT * FROM jobs
                WHERE (
                    (status = 'pending' AND run_after <= ?)
                    OR (status = 'leased' AND lease_until <= ?)
                )
                ORDER BY priority ASC, created_at ASC
                LIMIT ?
                """,
                (now, now, int(limit)),
            ).fetchall()
            claimed: list[JobRecord] = []
            for r in rows:
                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'leased',
                        lease_owner = ?,
                        lease_until = ?,
                        attempts = attempts + 1,
                        updated_at = ?
                    WHERE job_id = ?
                    """,
                    (owner, lease_until, now, r["job_id"]),
                )
                claimed.append(
                    JobRecord(
                        job_id=str(r["job_id"]),
                        dedupe_key=str(r["dedupe_key"]),
                        kind=str(r["kind"]),  # type: ignore[arg-type]
                        payload=json.loads(r["payload_json"] or "{}"),
                        priority=int(r["priority"]),
                        status="leased",
                        attempts=int(r["attempts"]) + 1,
                        run_after=float(r["run_after"]),
                        lease_owner=owner,
                        lease_until=lease_until,
                        last_error=r["last_error"],
                    )
                )
            self._conn.execute("COMMIT")
            return claimed
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def heartbeat(self, job_id: str, owner: str, lease_seconds: int = 90) -> bool:
        now = time.time()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self._conn.execute(
                """
                UPDATE jobs SET lease_until = ?, updated_at = ?
                WHERE job_id = ? AND status = 'leased' AND lease_owner = ?
                """,
                (now + float(lease_seconds), now, job_id, owner),
            )
            self._conn.execute("COMMIT")
            return cur.rowcount > 0
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def ack(self, job_id: str, owner: str) -> None:
        now = time.time()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                UPDATE jobs SET status = 'done', lease_owner = NULL, lease_until = 0, updated_at = ?
                WHERE job_id = ? AND lease_owner = ?
                """,
                (now, job_id, owner),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def nack(
        self,
        job_id: str,
        owner: str,
        error: str,
        delay_seconds: float,
        max_attempts: int = 5,
    ) -> None:
        now = time.time()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT attempts FROM jobs WHERE job_id = ? AND lease_owner = ?",
                (job_id, owner),
            ).fetchone()
            if not row:
                self._conn.execute("COMMIT")
                return
            attempts = int(row["attempts"])
            if attempts >= int(max_attempts):
                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'dead', lease_owner = NULL, lease_until = 0,
                        last_error = ?, updated_at = ?
                    WHERE job_id = ?
                    """,
                    (error[:1000], now, job_id),
                )
            else:
                self._conn.execute(
                    """
                    UPDATE jobs
                    SET status = 'pending', lease_owner = NULL, lease_until = 0,
                        run_after = ?, last_error = ?, updated_at = ?
                    WHERE job_id = ?
                    """,
                    (now + max(0.0, float(delay_seconds)), error[:1000], now, job_id),
                )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def stats(self) -> dict[str, int]:
        rows = self._conn.execute(
            "SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status"
        ).fetchall()
        out = {"pending": 0, "leased": 0, "done": 0, "dead": 0}
        for r in rows:
            out[str(r["status"])] = int(r["cnt"])
        return out

    def close(self) -> None:
        self._conn.close()
