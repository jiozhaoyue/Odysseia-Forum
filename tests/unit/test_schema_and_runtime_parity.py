"""Parity & compatibility tests: schema sync, auth_prefix, multi-guild discover, FastAPI & OpenAPI."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from ody_adapters.queue.sqlite_queue import SQLiteJobQueueAdapter
from ody_adapters.ratelimit.inprocess import InProcessRateLimitAdapter
from ody_adapters.source.discord_rest import HttpResponse
from ody_adapters.storage.archive_sqlite import SQLiteArchiveStore
from ody_adapters.storage.d1 import D1_SCHEMA_SQL
from ody_adapters.storage.sqlite import SQLiteStorageAdapter
from ody_adapters.tokenizer.cjk_bigram import CjkBigramTokenizer
from ody_core.models import IngestEnvelope
from ody_core.settings import load_settings
from ody_runtime.api.app import create_app
from ody_runtime.api.contracts import build_openapi_spec
from ody_runtime.bootstrap import build_discord_client
from ody_runtime.roles.discover import run_discover_once

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_d1_schema_files_stay_in_sync() -> None:
    sql_file = (REPO_ROOT / "edge" / "cf_worker" / "schema.sql").read_text(encoding="utf-8")
    for token in (
        "CREATE TABLE IF NOT EXISTS sync_config",
        "settings_json TEXT NOT NULL DEFAULT '{}'",
        "CREATE TABLE IF NOT EXISTS cards",
        "CREATE TABLE IF NOT EXISTS card_versions",
        "CREATE TABLE IF NOT EXISTS reviews",
        "CREATE TABLE IF NOT EXISTS shortlist",
        "CREATE TABLE IF NOT EXISTS thread_pins",
    ):
        assert token in sql_file, f"missing in edge/cf_worker/schema.sql: {token}"
        assert token in D1_SCHEMA_SQL, f"missing in d1.py D1_SCHEMA_SQL: {token}"


def test_openapi_contract_has_no_drift() -> None:
    committed = json.loads((REPO_ROOT / "contracts" / "api.openapi.json").read_text(encoding="utf-8"))
    generated = build_openapi_spec()
    assert committed == generated


def test_bootstrap_respects_ody_discord_auth_prefix() -> None:
    seen_auth: list[str] = []

    async def transport(method: str, url: str, headers: dict[str, str]) -> HttpResponse:
        seen_auth.append(headers.get("Authorization", ""))
        return HttpResponse(status_code=200, headers={}, body_text='{"threads":[]}')

    user_settings = load_settings(
        env={"ODY_DISCORD_AUTH_PREFIX": "", "ODY_DISCORD_GUILD_IDS": "g1,g2"}
    )
    assert user_settings.source.auth_prefix == ""
    assert user_settings.source.guild_ids == ["g1", "g2"]
    user_client = build_discord_client(
        user_settings,
        InProcessRateLimitAdapter(global_rps=50, bucket_rps=50),
        bot_token="raw-user-token",
        transport=transport,
    )
    asyncio.run(user_client.list_active_threads("g1"))
    assert seen_auth[-1] == "raw-user-token"

    bot_settings = load_settings(env={"ODY_DISCORD_AUTH_PREFIX": "Bot"})
    bot_client = build_discord_client(
        bot_settings,
        InProcessRateLimitAdapter(global_rps=50, bucket_rps=50),
        bot_token="bot-token",
        transport=transport,
    )
    asyncio.run(bot_client.list_active_threads("g1"))
    assert seen_auth[-1] == "Bot bot-token"


def test_discover_supports_multi_guild_and_rotation(tmp_path: Path) -> None:
    db_path = tmp_path / "disc.db"
    q_path = tmp_path / "jobs.db"
    storage = SQLiteStorageAdapter(db_path)
    storage.migrate()
    queue = SQLiteJobQueueAdapter(q_path)

    called_paths: list[str] = []

    async def transport(method: str, url: str, headers: dict[str, str]) -> HttpResponse:
        called_paths.append(url)
        if "/channels/c1" in url and "/archived/" not in url and "/threads/search" not in url:
            return HttpResponse(200, {}, json.dumps({"id": "c1", "guild_id": "g1", "name": "C1"}))
        if "/channels/c2" in url and "/archived/" not in url and "/threads/search" not in url:
            return HttpResponse(200, {}, json.dumps({"id": "c2", "guild_id": "g2", "name": "C2"}))
        if "/guilds/g1/threads/active" in url or "/guilds/g2/threads/active" in url:
            return HttpResponse(200, {}, json.dumps({"threads": []}))
        if "/threads/search" in url:
            return HttpResponse(200, {}, json.dumps({"threads": []}))
        if "/threads/archived/public" in url:
            return HttpResponse(200, {}, json.dumps({"threads": [], "has_more": False}))
        return HttpResponse(404, {}, "{}")

    settings = load_settings(
        env={
            "ODY_SOURCE__AUTH_PREFIX": "Bot",
            "ODY_SOURCE__GUILD_IDS": '["g1","g2"]',
            "ODY_SOURCE__CHANNEL_IDS": '["c1","c2"]',
            "ODY_SYNC__CHANNELS_PER_RUN": "1",
        }
    )
    client = build_discord_client(
        settings,
        InProcessRateLimitAdapter(global_rps=50, bucket_rps=50),
        bot_token="tok",
        transport=transport,
    )
    res = asyncio.run(run_discover_once(settings=settings, client=client, storage=storage, queue=queue))
    assert res["guilds"] == 2
    assert res["channels"] == 2
    assert any("/guilds/g1/threads/active" in u for u in called_paths)
    archived_calls = [u for u in called_paths if "/threads/archived/public" in u]
    assert len(archived_calls) == 1

    # User-token mode must use /channels/{cid}/threads/search instead of bot-only /guilds/{gid}/threads/active
    called_paths.clear()
    user_settings = load_settings(
        env={
            "ODY_SOURCE__AUTH_PREFIX": "",
            "ODY_SOURCE__GUILD_IDS": '["g1","g2"]',
            "ODY_SOURCE__CHANNEL_IDS": '["c1","c2"]',
            "ODY_SYNC__CHANNELS_PER_RUN": "1",
        }
    )
    user_client = build_discord_client(
        user_settings,
        InProcessRateLimitAdapter(global_rps=50, bucket_rps=50),
        bot_token="user-tok",
        transport=transport,
    )
    asyncio.run(run_discover_once(settings=user_settings, client=user_client, storage=storage, queue=queue))
    assert not any("/guilds/" in u and "/threads/active" in u for u in called_paths)
    assert len([u for u in called_paths if "/threads/search" in u]) == 1
    storage.close()


def test_fastapi_meta_sync_and_archive_parity(tmp_path: Path) -> None:
    db_path = tmp_path / "api.db"
    tok = CjkBigramTokenizer()
    storage = SQLiteStorageAdapter(db_path)
    storage.migrate()
    storage.upsert_thread_envelope(
        IngestEnvelope(
            source="discord_rest",
            entity_type="thread",
            payload={"thread_id": "t1", "guild_id": "g1", "channel_id": "c1", "title": "示例卡帖"},
        ),
        tokenizer=tok,
    )
    storage.close()

    # Create a legacy sync_config table without settings_json to verify safe ALTER migration.
    raw_conn = sqlite3.connect(str(db_path))
    raw_conn.execute(
        """
        CREATE TABLE sync_config (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            enabled INTEGER NOT NULL DEFAULT 1,
            auth_prefix TEXT NOT NULL DEFAULT '',
            guild_ids_json TEXT NOT NULL DEFAULT '[]',
            channel_ids_json TEXT NOT NULL DEFAULT '[]',
            min_interval_minutes INTEGER NOT NULL DEFAULT 180,
            max_interval_minutes INTEGER NOT NULL DEFAULT 420,
            channels_per_run INTEGER NOT NULL DEFAULT 2,
            threads_per_channel INTEGER NOT NULL DEFAULT 25,
            include_active_threads INTEGER NOT NULL DEFAULT 1,
            backfill_archived INTEGER NOT NULL DEFAULT 1,
            sync_images INTEGER NOT NULL DEFAULT 0,
            next_run_after_ms INTEGER NOT NULL DEFAULT 0,
            last_run_at TEXT,
            last_result_json TEXT NOT NULL DEFAULT '{}',
            updated_at TEXT NOT NULL DEFAULT ''
        )
        """
    )
    raw_conn.execute("INSERT INTO sync_config (id) VALUES (1)")
    raw_conn.commit()
    raw_conn.close()

    archive = SQLiteArchiveStore(db_path)
    archive.migrate()
    archive.upsert_pins([{"thread_id": "t1", "message_id": "m1", "author_name": "alice", "content": "置顶"}])
    with archive._conn:
        archive._conn.execute(
            "INSERT INTO cards (thread_id, folder, asset_rel_path, card_name, status, notes, updated_ms) VALUES ('t1','f','cards/demo','Demo','downloaded','nice',1)"
        )
    archive.close()

    settings = load_settings(
        env={
            "ODY_DB_PATH": str(db_path),
            "ODY_AUTH__ADAPTER": "api_token",
            "ODY_API_TOKEN": "test-tok",
            "ODY_TOKENIZER__ADAPTER": "cjk_bigram",
        }
    )
    import os

    os.environ["ODY_API_TOKEN"] = "member-tok"
    os.environ["ODY_ADMIN_API_TOKEN"] = "admin-tok"
    try:
        client = TestClient(create_app(settings))
        hdr = {"Authorization": "Bearer admin-tok"}
        member_hdr = {"Authorization": "Bearer member-tok"}

        # RBAC: non-admin MUST receive 403 on admin endpoints and redacted /v1/meta/config
        assert client.get("/v1/sync/config", headers=member_hdr).status_code == 403
        assert client.put("/v1/sync/config", headers=member_hdr, json={}).status_code == 403
        assert client.post("/v1/sync/trigger", headers=member_hdr).status_code == 403
        assert client.get("/v1/admin/status", headers=member_hdr).status_code == 403
        assert client.get("/v1/admin/banners", headers=member_hdr).status_code == 403
        assert client.get("/v1/data/export?scope=all", headers=member_hdr).status_code == 403
        assert client.post("/v1/data/import", headers=member_hdr, json={"data": {"sync_config": {"enabled": False}}}).status_code == 403
        m_meta = client.get("/v1/meta/config", headers=member_hdr).json()
        assert "sync_token_configured" not in m_meta["features"]
        bn_member = client.post(
            "/v1/banner/apply",
            headers=member_hdr,
            json={"thread_id": "t1", "cover_image_url": "https://example.test/b.png", "title": "投稿"},
        ).json()
        assert bn_member["status"] == "pending"

        # Admin can moderate banner pending -> approved
        bn_mod = client.patch(
            f"/v1/admin/banners/{bn_member['banner_id']}",
            headers=hdr,
            json={"status": "approved"},
        )
        assert bn_mod.status_code == 200
        assert bn_mod.json()["status"] == "approved"

        put_res = client.put(
            "/v1/sync/config",
            headers=hdr,
            json={"min_interval_minutes": 200, "max_interval_minutes": 100, "settings": {"site_title": "本地索引"}},
        )
        assert put_res.status_code == 200
        cfg = put_res.json()
        assert cfg["max_interval_minutes"] == 200
        assert cfg["settings"]["site_title"] == "本地索引"

        meta = client.get("/v1/meta/config", headers=hdr).json()
        assert meta["site_title"] == "本地索引"
        assert meta["features"]["archive_enabled"] is True
        assert "sync_token_configured" in meta["features"]

        summary = client.get("/v1/archive/summary", headers=hdr).json()
        assert summary["cards"] == 1
        assert summary["pins"] == 1

        cards = client.get("/v1/cards?q=Demo", headers=hdr).json()
        assert cards["total"] == 1
        assert cards["items"][0]["card_name"] == "Demo"

        detail_arch = client.get("/v1/threads/t1/archive", headers=hdr).json()
        assert detail_arch["card"]["card_name"] == "Demo"
        assert len(detail_arch["pins"]) == 1

        exp = client.get("/v1/data/export?scope=all", headers=hdr).json()
        assert exp["data"]["sync_config"]["settings"]["site_title"] == "本地索引"
        assert "token_configured" not in exp["data"]["sync_config"]
    finally:
        os.environ.pop("ODY_API_TOKEN", None)
        os.environ.pop("ODY_ADMIN_API_TOKEN", None)
