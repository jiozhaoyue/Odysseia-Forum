"""Unit tests for crawler_rules, auto-registering record_types, targeted crawl, and mirror sync."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from ody_adapters.storage.archive_sqlite import SQLiteArchiveStore
from ody_adapters.storage.mirror_client import CloudMirrorClient
from ody_adapters.storage.sqlite import SQLiteStorageAdapter
from ody_adapters.tokenizer.cjk_bigram import CjkBigramTokenizer
from ody_core.crawler_rules import (
    classify_message_tag,
    detect_protection_signals,
    extract_discord_message_refs,
    make_stateless_worker_id,
    merge_crawl_index,
)
from ody_core.models import ChannelRecord, CrawlEventRecord, GuildRecord, ThreadCrawlIndex
from ody_core.settings import load_settings
from ody_runtime.roles.targeted_crawler import crawl_thread_targeted, run_mirror_sync


def test_stateless_worker_id_has_no_hostname() -> None:
    wid = make_stateless_worker_id()
    assert wid.startswith("worker-")
    assert len(wid) > 8
    assert make_stateless_worker_id("custom-node") == "custom-node"


def test_classify_message_tag_and_protection_signals() -> None:
    assert classify_message_tag({"id": "1", "author": {"id": "10"}}, op_author_id="10") == "op"
    assert classify_message_tag({"id": "2", "author": {"id": "10"}, "pinned": True}, op_author_id="10") == "pin"
    assert classify_message_tag({"id": "3", "author": {"id": "20", "bot": True}}, op_author_id="10") == "bot"
    assert classify_message_tag({"id": "4", "author": {"id": "30"}}, op_author_id="10", linked_ids={"4"}) == "linked"
    assert classify_message_tag({"id": "5", "author": {"id": "30"}}, op_author_id="10") == "other"

    sigs = detect_protection_signals(
        "请先回复后再调用 /下载 机器人，今日资源获取已达上限，解压码: 1234 https://pan.baidu.com/s/abc",
        author_is_bot=True,
    )
    assert "BOT_PROTECT_GATE" in sigs
    assert "BOT_PROTECT_REPLY_REQUIRED" in sigs
    assert "BOT_PROTECT_QUOTA_HIT" in sigs
    assert "PASSWORD_HINT_DETECTED" in sigs
    assert "EXTERNAL_LINK_ONLY" in sigs

    refs = extract_discord_message_refs(
        "查看楼层 https://discord.com/channels/111/222222222222222222/333333333333333333",
        target_thread_id="222222222222222222",
    )
    assert refs == [("222222222222222222", "333333333333333333")]


def test_record_type_auto_registration_and_monotonic_crawl_index(tmp_path: Path) -> None:
    db = tmp_path / "test.db"
    storage = SQLiteStorageAdapter(db)
    storage.migrate()
    try:
        # Unknown record type must auto-register and emit RECORD_TYPE_AUTO_ADDED first
        ev = storage.record_event(
            CrawlEventRecord(
                event_id="evt-unit-1",
                type_code="NEW_CUSTOM_BOT_WALL",
                target_id="999",
                detail={"reason": "test"},
                worker_id="worker-test",
            )
        )
        assert ev.type_code == "NEW_CUSTOM_BOT_WALL"
        types = {r.code: r for r in storage.list_record_types()}
        assert "NEW_CUSTOM_BOT_WALL" in types
        assert types["NEW_CUSTOM_BOT_WALL"].auto_registered is True
        events = storage.list_crawl_events(limit=10)
        codes = [e.type_code for e in events]
        assert "NEW_CUSTOM_BOT_WALL" in codes
        assert "RECORD_TYPE_AUTO_ADDED" in codes

        # Monotonic merge_crawl_index never regresses op_pin_full -> meta
        merged = merge_crawl_index(
            {"thread_id": "999", "coverage_level": "op_pin_full", "last_seen_msg_id": "200", "access_state": "ok", "protection_flags": ["BOT_PROTECT_GATE"]},
            {"thread_id": "999", "coverage_level": "meta", "last_seen_msg_id": "100", "access_state": "ok", "protection_flags": ["PASSWORD_HINT_DETECTED"]},
        )
        assert merged["coverage_level"] == "op_pin_full"
        assert merged["last_seen_msg_id"] == "200"
        assert merged["protection_flags"] == ["BOT_PROTECT_GATE", "PASSWORD_HINT_DETECTED"]
    finally:
        storage.close()


class _FakeDiscordClient:
    async def fetch_thread_pins(self, thread_id: str) -> list[dict[str, Any]]:
        return [{"id": "100000000000000002", "author": {"id": "10", "username": "opuser"}, "content": "置顶目录", "pinned": True}]

    async def fetch_thread_messages_page(
        self,
        thread_id: str,
        *,
        after: str | None = None,
        before: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        return [
            {"id": thread_id, "author": {"id": "10", "username": "opuser"}, "content": f"主楼 https://discord.com/channels/1/{thread_id}/100000000000000005"},
            {"id": "100000000000000002", "author": {"id": "10", "username": "opuser"}, "content": "置顶目录", "pinned": True},
            {"id": "100000000000000003", "author": {"id": "99", "username": "dlbot", "bot": True}, "content": "请回复后再调用 /下载 机器人"},
            {"id": "100000000000000004", "author": {"id": "88", "username": "passerby"}, "content": "纯水楼"},
        ]

    async def fetch_single_message(self, channel_id: str, message_id: str) -> dict[str, Any] | None:
        return {"id": message_id, "author": {"id": "77", "username": "helper"}, "content": "顺链补档楼"}


def test_targeted_crawl_filters_other_and_logs_protection(tmp_path: Path) -> None:
    db = tmp_path / "targeted.db"
    storage = SQLiteStorageAdapter(db)
    archive = SQLiteArchiveStore(db)
    storage.migrate()
    archive.migrate()
    settings = load_settings(profile="targeted")
    try:
        res = asyncio.run(
            crawl_thread_targeted(
                "100000000000000001",
                client=_FakeDiscordClient(),  # type: ignore[arg-type]
                storage=storage,
                archive=archive,
                settings=settings,
                worker_id="worker-unit",
            )
        )
        assert res["status"] == "ok"
        assert res["coverage_level"] == "op_pin_full"
        assert res["counts"]["op"] == 1
        assert res["counts"]["pin"] == 1
        assert res["counts"]["bot"] == 1
        assert res["counts"]["linked"] == 1
        assert res["counts"]["other_skipped"] == 1
        assert "BOT_PROTECT_GATE" in res["protection_flags"]
        assert "BOT_PROTECT_REPLY_REQUIRED" in res["protection_flags"]
        idx = storage.get_crawl_index("100000000000000001")
        assert idx is not None and idx.coverage_level == "op_pin_full"
    finally:
        archive.close()
        storage.close()


def test_mirror_sync_pull_and_push_roundtrip(tmp_path: Path) -> None:
    db = tmp_path / "mirror.db"
    storage = SQLiteStorageAdapter(db)
    storage.migrate()
    tok = CjkBigramTokenizer()
    pushed_payloads: list[dict[str, Any]] = []

    def _fake_transport(
        method: str,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any] | None,
    ) -> tuple[int, dict[str, Any]]:
        assert headers.get("Authorization") == "Bearer secret-tok"
        if url.endswith("/v1/sync/mirror/pull"):
            return 200, {
                "guilds": [{"guild_id": "g1", "name": "Guild One", "icon_url": "https://cdn.example/g1.png"}],
                "channels": [{"channel_id": "c1", "guild_id": "g1", "guild_name": "Guild One", "category_name": "Cat A", "name": "Forum 1", "is_whitelisted": True}],
                "authors": [{"author_id": "a1", "name": "alice", "display_name": "Alice"}],
                "threads": [{"thread_id": "t1", "guild_id": "g1", "channel_id": "c1", "author_id": "a1", "title": "Cloud Thread", "updated_at": "2026-12-28T00:00:00Z"}],
                "crawl_index": [{"thread_id": "t1", "guild_id": "g1", "channel_id": "c1", "coverage_level": "meta", "access_state": "ok"}],
                "record_types": [],
                "tasks": [],
                "next_cursor": "2026-12-28T00:00:00Z",
                "has_more": False,
            }
        if url.endswith("/v1/sync/mirror/push"):
            assert payload is not None
            pushed_payloads.append(payload)
            return 200, {"ok": True, "accepted": {"threads": len(payload.get("threads") or []), "channels": len(payload.get("channels") or [])}}
        raise AssertionError(f"Unexpected URL: {url}")

    try:
        storage.upsert_guild(GuildRecord(guild_id="g1", name="Guild One"))
        storage.upsert_channel(ChannelRecord(channel_id="c1", guild_id="g1", name="Forum 1", category_name="Cat A", is_whitelisted=True))
        storage.upsert_crawl_index(ThreadCrawlIndex(thread_id="t1", guild_id="g1", channel_id="c1", coverage_level="op_pin_full"))
        mclient = CloudMirrorClient(base_url="https://edge.example", service_token="secret-tok", transport=_fake_transport)
        res = run_mirror_sync(storage=storage, tokenizer=tok, client=mclient, direction="both", worker_id="worker-unit")
        assert res["pulled"]["threads"] == 1
        assert res["pushed"]["threads"] >= 1
        assert storage.get_thread("t1") is not None
        # Local op_pin_full must not be downgraded by cloud meta
        ci = storage.get_crawl_index("t1")
        assert ci is not None and ci.coverage_level == "op_pin_full"
        assert len(pushed_payloads) >= 1
    finally:
        storage.close()
