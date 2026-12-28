"""Integration tests: Discord 429/403/404/rebuild handling & multi-process daemon coordination."""

from __future__ import annotations

import asyncio
import json
import multiprocessing
import socket
import tempfile
import threading
import unittest
from pathlib import Path

from ody_adapters.auth.api_token import ApiTokenAuthProvider
from ody_adapters.media.local_disk import LocalDiskMediaCacheAdapter
from ody_adapters.queue.sqlite_queue import SQLiteJobQueueAdapter
from ody_adapters.ratelimit.inprocess import InProcessRateLimitAdapter, RateLimitCore
from ody_adapters.ratelimit.local_coordinator import (
    LocalCoordinatorRateLimitClient,
    make_coordinator_server,
)
from ody_adapters.source.discord_rest import (
    DiscordNotFoundError,
    DiscordReadOnlyRestClient,
    DiscordTransientError,
    HttpResponse,
)
from ody_adapters.storage.sqlite import SQLiteStorageAdapter
from ody_adapters.tokenizer.cjk_bigram import CjkBigramTokenizer
from ody_core.models import ChannelRecord, IngestEnvelope, TagRecord
from ody_core.settings import load_settings
from ody_runtime.api.contracts import build_openapi_spec
from ody_runtime.roles.crawl_worker import process_job
from ody_runtime.roles.writer_daemon import WriterDaemonClient, make_writer_server


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _mp_worker(db_path: str, queue_path: str, rl_url: str, writer_url: str, owner: str) -> None:
    settings = load_settings(profile="balanced", env={})
    tok = CjkBigramTokenizer()
    reader = SQLiteStorageAdapter(db_path, read_only=True)
    writer = WriterDaemonClient(writer_url, reader)
    limiter = LocalCoordinatorRateLimitClient(rl_url)
    queue = SQLiteJobQueueAdapter(queue_path)

    async def fake_transport(method: str, url: str, headers: dict[str, str]) -> HttpResponse:
        if "/messages/" in url:
            tid = url.rstrip("/").split("/")[-1]
            return HttpResponse(
                200,
                {"X-RateLimit-Bucket": "msg-bkt", "X-RateLimit-Remaining": "5", "X-RateLimit-Reset-After": "0.01"},
                json.dumps(
                    {
                        "id": tid,
                        "content": f"帖子 {tid} 的首楼",
                        "timestamp": "2026-06-01T00:00:00+00:00",
                        "reactions": [{"count": 7}],
                        "attachments": [],
                        "embeds": [],
                    }
                ),
            )
        if "/users/" in url:
            uid = url.rstrip("/").split("/")[-1]
            return HttpResponse(200, {}, json.dumps({"id": uid, "username": f"user_{uid}"}))
        return HttpResponse(404, {}, "{}")

    client = DiscordReadOnlyRestClient(
        bot_token="mock",
        rate_limiter=limiter,
        transport=fake_transport,
        max_429_retries=2,
        base_backoff_s=0.01,
        jitter_ratio=0.0,
    )

    async def run() -> None:
        tag_lookup = {"10": {"t1": "标签A"}}
        while True:
            jobs = queue.claim(owner, limit=1, lease_seconds=30)
            if not jobs:
                return
            await process_job(
                job=jobs[0],
                owner=owner,
                settings=settings,
                client=client,
                storage=writer,
                tokenizer=tok,
                queue=queue,
                tag_lookup=tag_lookup,
            )

    try:
        asyncio.run(run())
    finally:
        writer.close()
        queue.close()


class RatelimitAndDiscordIntegrationTests(unittest.TestCase):
    def test_normal_post_fetches_one_message_and_rebuild_missing_source_kept(self) -> None:
        calls: list[str] = []

        async def transport(method: str, url: str, headers: dict[str, str]) -> HttpResponse:
            calls.append(url)
            if url.endswith("/channels/101/messages/101"):
                return HttpResponse(
                    200,
                    {},
                    json.dumps(
                        {
                            "id": "101",
                            "content": "普通帖子内容",
                            "timestamp": "2026-05-01T00:00:00+00:00",
                            "reactions": [{"count": 9}],
                            "attachments": [],
                        }
                    ),
                )
            if url.endswith("/channels/202/messages/202"):
                return HttpResponse(
                    200,
                    {},
                    json.dumps(
                        {
                            "id": "202",
                            "content": "发帖人: <@999>\n原始创建时间: 2025 年 1 月 1 日 10:00\n补档: 1. [x](https://discord.com/channels/1/50/60)",
                            "timestamp": "2026-05-01T00:00:00+00:00",
                            "reactions": [{"count": 3}],
                            "attachments": [],
                        }
                    ),
                )
            if "/channels/202/messages?after=202" in url:
                return HttpResponse(200, {}, json.dumps([{"content": "旧帖简介\n-# 👍 25"}]))
            if url.endswith("/channels/50/messages/60"):
                return HttpResponse(404, {}, "{}")
            return HttpResponse(404, {}, "{}")

        limiter = InProcessRateLimitAdapter(global_rps=100, bucket_rps=100, max_inflight=2, jitter_ratio=0.0)
        client = DiscordReadOnlyRestClient(bot_token="mock", rate_limiter=limiter, transport=transport)

        normal = asyncio.run(client.fetch_thread_metadata({"id": "101", "parent_id": "10", "name": "Normal"}))
        self.assertEqual(len(calls), 1)
        self.assertEqual(normal["reaction_count"], 9)
        self.assertFalse(normal["is_rebuild"])

        rebuilt = asyncio.run(client.fetch_thread_metadata({"id": "202", "parent_id": "10", "name": "Rebuilt"}))
        self.assertTrue(rebuilt["is_rebuild"])
        self.assertEqual(rebuilt["rebuild_status"], "missing_source")
        self.assertEqual(rebuilt["author_id"], "999")
        self.assertEqual(rebuilt["reaction_count"], 28)
        self.assertEqual(rebuilt["first_message_excerpt"], "旧帖简介")

    def test_429_retry_circuit_breaker_and_no_missing_count_on_transient(self) -> None:
        attempts = {"n": 0}

        async def retry_transport(method: str, url: str, headers: dict[str, str]) -> HttpResponse:
            attempts["n"] += 1
            if attempts["n"] == 1:
                return HttpResponse(429, {"Retry-After": "0.02"}, json.dumps({"retry_after": 0.02, "global": False}))
            return HttpResponse(200, {}, json.dumps({"id": "1", "content": "ok", "attachments": []}))

        limiter = InProcessRateLimitAdapter(global_rps=100, bucket_rps=100, max_inflight=2, cb_threshold=5, jitter_ratio=0.0)
        client = DiscordReadOnlyRestClient(
            bot_token="mock",
            rate_limiter=limiter,
            transport=retry_transport,
            max_429_retries=2,
            base_backoff_s=0.01,
            jitter_ratio=0.0,
        )
        res = asyncio.run(client.request_json("r1", "/channels/1/messages/1"))
        self.assertEqual(res["id"], "1")
        self.assertEqual(attempts["n"], 2)

        # Transient 429/500 must NEVER increment missing_count in crawl_worker
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "db.sqlite"
            q_path = Path(tmp) / "jobs.db"
            storage = SQLiteStorageAdapter(db_path)
            storage.migrate()
            storage.upsert_thread_envelope(
                IngestEnvelope(
                    source="seed",
                    entity_type="thread",
                    payload={"thread_id": "303", "channel_id": "10", "title": "KeepMe"},
                ),
                tokenizer=CjkBigramTokenizer(),
            )
            queue = SQLiteJobQueueAdapter(q_path)
            queue.enqueue(dedupe_key="t303", kind="fetch_thread", payload={"thread_obj": {"id": "303", "parent_id": "10"}})
            job = queue.claim("w1", limit=1)[0]

            async def err_500(method: str, url: str, headers: dict[str, str]) -> HttpResponse:
                return HttpResponse(500, {}, "oops")

            failing_client = DiscordReadOnlyRestClient(
                bot_token="mock",
                rate_limiter=InProcessRateLimitAdapter(global_rps=100, bucket_rps=100, max_inflight=1, jitter_ratio=0.0),
                transport=err_500,
                max_429_retries=0,
                jitter_ratio=0.0,
            )
            outcome = asyncio.run(
                process_job(
                    job=job,
                    owner="w1",
                    settings=load_settings(profile="balanced", env={}),
                    client=failing_client,
                    storage=storage,
                    tokenizer=CjkBigramTokenizer(),
                    queue=queue,
                    tag_lookup={},
                )
            )
            self.assertEqual(outcome, "retried")
            rec = storage.get_thread("303")
            assert rec is not None
            self.assertEqual(rec.missing_count, 0)
            self.assertFalse(rec.is_deleted)
            storage.close()
            queue.close()

        # Circuit breaker trips after repeated global 429s
        cb_core = RateLimitCore(global_rps=100, bucket_rps=100, cb_threshold=2, cb_cooldown_s=10.0, jitter_ratio=0.0)
        cb_core.observe_429("r", 0.05, is_global=True)
        cb_core.observe_429("r", 0.05, is_global=True)
        permit = cb_core.acquire("r")
        self.assertFalse(permit.granted)
        self.assertEqual(permit.reason, "circuit_open")

    def test_multiprocess_coordinator_and_writer_daemon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "main.db"
            q_path = Path(tmp) / "jobs.db"
            tok = CjkBigramTokenizer()
            storage = SQLiteStorageAdapter(db_path)
            storage.migrate()
            storage.upsert_channel(
                ChannelRecord(
                    channel_id="10",
                    guild_id="1",
                    name="测试区",
                    available_tags=[TagRecord(tag_id="t1", channel_id="10", name="标签A")],
                )
            )

            queue = SQLiteJobQueueAdapter(q_path)
            total = 12
            for i in range(total):
                tid = str(5000 + i)
                queue.enqueue(
                    dedupe_key=f"mp-{tid}",
                    kind="fetch_thread",
                    payload={"thread_obj": {"id": tid, "parent_id": "10", "owner_id": f"u{i}", "name": f"并发帖{i}", "applied_tags": ["t1"]}},
                )
            queue.close()

            rl_port = _free_port()
            wr_port = _free_port()
            rl_core = RateLimitCore(global_rps=100, bucket_rps=100, max_inflight=2, jitter_ratio=0.0)
            rl_srv = make_coordinator_server(rl_core, port=rl_port)
            wr_srv = make_writer_server(storage, tok, port=wr_port)
            t_rl = threading.Thread(target=rl_srv.serve_forever, daemon=True)
            t_wr = threading.Thread(target=wr_srv.serve_forever, daemon=True)
            t_rl.start()
            t_wr.start()

            try:
                rl_url = f"http://127.0.0.1:{rl_port}"
                wr_url = f"http://127.0.0.1:{wr_port}"
                procs = [
                    multiprocessing.Process(
                        target=_mp_worker,
                        args=(str(db_path), str(q_path), rl_url, wr_url, f"w-{i}"),
                    )
                    for i in range(2)
                ]
                for p in procs:
                    p.start()
                for p in procs:
                    p.join(timeout=20)
                    self.assertEqual(p.exitcode, 0)

                health = storage.health()
                self.assertEqual(health["counts"]["threads"], total)
                self.assertEqual(health["counts"]["authors"], total)
                self.assertEqual(rl_core.stats()["total_grants"], total * 2)
            finally:
                rl_srv.shutdown()
                rl_srv.server_close()
                wr_srv.shutdown()
                wr_srv.server_close()
                storage.close()

    def test_auth_media_and_openapi_contract(self) -> None:
        auth = ApiTokenAuthProvider(expected_token="secret-xyz")
        self.assertIsNone(auth.authenticate({}, {}))
        self.assertIsNotNone(auth.authenticate({"Authorization": "Bearer secret-xyz"}, {}))
        self.assertIsNotNone(auth.authenticate({"X-API-Key": "secret-xyz"}, {}))

        with tempfile.TemporaryDirectory() as tmp:
            cache = LocalDiskMediaCacheAdapter(tmp)
            rel = cache.put_bytes("thread-1/cover.webp", b"RIFFwebp")
            self.assertTrue(rel.startswith("cache/covers/"))
            self.assertTrue(cache.exists("thread-1/cover.webp"))
            self.assertEqual(cache.get_bytes("thread-1/cover.webp"), b"RIFFwebp")

        spec = build_openapi_spec()
        for expected in ("/v1/health", "/v1/auth/me", "/v1/meta/channels", "/v1/search", "/v1/threads/{thread_id}", "/v1/media/refresh"):
            self.assertIn(expected, spec["paths"])


if __name__ == "__main__":
    unittest.main()
