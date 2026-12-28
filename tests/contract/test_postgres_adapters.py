"""Contract checks for Postgres adapters (SQL/parameter binding + live optional DSN) and egress proxy."""

from __future__ import annotations

import asyncio
import os
import unittest
from typing import Any, Self

from ody_adapters.queue.postgres_queue import PostgresJobQueueAdapter
from ody_adapters.ratelimit.http_egress_proxy import HttpEgressProxyRateLimitAdapter
from ody_adapters.search.postgres_fts import PostgresFTSSearchAdapter, build_pg_tsquery_text
from ody_adapters.storage.postgres import PG_SCHEMA_SQL, PostgresStorageAdapter
from ody_adapters.tokenizer.rjieba_tokenizer import RjiebaTokenizer
from ody_core.models import ChannelRecord, IngestEnvelope, SearchQuery, TagRecord
from ody_core.settings import load_settings
from ody_runtime.bootstrap import build_discord_client


class _FakeCursor:
    def __init__(self, log: list[tuple[str, Any]], rows: list[dict[str, Any]]) -> None:
        self._log = log
        self._rows = rows
        self.rowcount = 1

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def execute(self, sql: str, params: Any = None) -> None:
        self._last_sql = sql
        self._log.append((sql, params))

    def fetchone(self) -> dict[str, Any] | None:
        if self._rows:
            return self._rows[0]
        if "SELECT * FROM threads" in getattr(self, "_last_sql", ""):
            return None
        return {"cnt": 0, "value": 1, "attempts": 1}

    def fetchall(self) -> list[dict[str, Any]]:
        return list(self._rows)


class _FakeConnection:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.log: list[tuple[str, Any]] = []
        self.rows = rows or []
        self.commits = 0
        self.rollbacks = 0

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self.log, self.rows)

    def commit(self) -> None:
        self.commits += 1

    def rollback(self) -> None:
        self.rollbacks += 1

    def close(self) -> None:
        return None


class PostgresAndProxyContractTests(unittest.TestCase):
    def test_pg_schema_and_tsquery_escaping(self) -> None:
        for table in ("channels", "authors", "tags", "threads", "thread_tags", "attachments_meta", "sync_state"):
            self.assertIn(f"CREATE TABLE IF NOT EXISTS {table}", PG_SCHEMA_SQL)
        self.assertIn("USING GIN(search_vec)", PG_SCHEMA_SQL)
        self.assertEqual(build_pg_tsquery_text(["星际", "酒馆'test:a&b"]), "星际 & 酒馆testab")

    def test_pg_queue_uses_skip_locked_and_commits(self) -> None:
        conn = _FakeConnection()
        q = PostgresJobQueueAdapter("postgresql://unused", connection=conn)
        self.assertTrue(q.enqueue(dedupe_key="k1", kind="fetch_thread", payload={"id": "1"}))
        claimed = q.claim("worker-a", limit=2, lease_seconds=60)
        self.assertEqual(claimed, [])
        sql_joined = "\n".join(sql for sql, _ in conn.log)
        self.assertIn("FOR UPDATE SKIP LOCKED", sql_joined)
        self.assertIn("ON CONFLICT (dedupe_key) DO NOTHING", sql_joined)
        self.assertGreaterEqual(conn.commits, 3)

    def test_pg_storage_and_fts_sql_contract(self) -> None:
        conn = _FakeConnection(rows=[])
        tok = RjiebaTokenizer()
        storage = PostgresStorageAdapter("postgresql://unused", connection=conn)
        storage.migrate()
        storage.upsert_channel(
            ChannelRecord(
                channel_id="10",
                guild_id="1",
                name="测试频道",
                available_tags=[TagRecord(tag_id="t1", channel_id="10", name="奇幻")],
            )
        )
        changed, seq = storage.upsert_thread_envelope(
            IngestEnvelope(
                source="discord_rest",
                entity_type="thread",
                payload={"thread_id": "1001", "channel_id": "10", "title": "星际酒馆冒险"},
            ),
            tokenizer=tok,
        )
        self.assertTrue(changed)
        self.assertEqual(seq, 1)
        sql_joined = "\n".join(sql for sql, _ in conn.log)
        self.assertIn("FOR UPDATE", sql_joined)
        self.assertIn("ON CONFLICT(thread_id) DO UPDATE", sql_joined)

        sconn = _FakeConnection(rows=[])
        search = PostgresFTSSearchAdapter("postgresql://unused", tok, connection=sconn)
        res = search.search(SearchQuery(keywords="酒馆", include_tags=["奇幻"]))
        self.assertEqual(res.total, 0)
        s_sql = "\n".join(sql for sql, _ in sconn.log)
        self.assertIn("to_tsquery('simple'", s_sql)
        self.assertIn("ANY(%s)", s_sql)

    def test_http_egress_proxy_adapter_and_client_routing(self) -> None:
        proxy = HttpEgressProxyRateLimitAdapter("http://egress:8080", max_inflight=1)
        p1 = asyncio.run(proxy.acquire("r1"))
        p2 = asyncio.run(proxy.acquire("r2"))
        self.assertTrue(p1.granted)
        self.assertFalse(p2.granted)
        self.assertEqual(p2.reason, "proxy_max_inflight")
        asyncio.run(proxy.release("r1"))
        self.assertTrue(asyncio.run(proxy.acquire("r2")).granted)

        settings = load_settings(
            profile="balanced",
            env={
                "ODY_WORKER__PROCS": "4",
                "ODY_STORAGE__ADAPTER": "postgres",
                "ODY_STORAGE__DSN": "postgresql://u:p@db:5432/ody",
                "ODY_QUEUE__ADAPTER": "postgres_queue",
                "ODY_SEARCH__ADAPTER": "postgres_fts",
                "ODY_RATELIMIT__ADAPTER": "http_egress_proxy",
                "ODY_RATELIMIT__EGRESS_PROXY_URL": "http://egress:8080",
            },
        )
        self.assertEqual(settings.validate_runtime_safety(), [])
        client = build_discord_client(settings, proxy, bot_token="tok")
        self.assertEqual(client.api_base, "http://egress:8080/api/v10")

    @unittest.skipUnless(os.environ.get("ODY_TEST_PG_DSN"), "ODY_TEST_PG_DSN not set")
    def test_live_postgres_roundtrip(self) -> None:
        dsn = os.environ["ODY_TEST_PG_DSN"]
        tok = RjiebaTokenizer()
        storage = PostgresStorageAdapter(dsn)
        storage.migrate()
        storage.upsert_thread_envelope(
            IngestEnvelope(
                source="live_test",
                entity_type="thread",
                payload={"thread_id": "999001", "channel_id": "10", "title": "实时Postgres检索测试"},
            ),
            tokenizer=tok,
        )
        search = PostgresFTSSearchAdapter(dsn, tok)
        res = search.search(SearchQuery(keywords="Postgres"))
        self.assertGreaterEqual(res.total, 1)
        search.close()
        storage.close()


if __name__ == "__main__":
    unittest.main()
