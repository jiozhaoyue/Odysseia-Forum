"""Cloudflare D1 HTTP StorageAdapter with daily row-write budget protection."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

from ody_core.models import DeltaBatch, IngestEnvelope

D1_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS channels (
    channel_id TEXT PRIMARY KEY,
    guild_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'forum',
    available_tags_json TEXT NOT NULL DEFAULT '[]',
    active_cursor TEXT,
    archive_before_ts TEXT,
    last_discovered_at TEXT,
    last_reconciled_at TEXT
);

CREATE TABLE IF NOT EXISTS authors (
    author_id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    global_name TEXT,
    display_name TEXT NOT NULL DEFAULT '',
    avatar_url TEXT,
    is_negative_cached INTEGER NOT NULL DEFAULT 0,
    fetched_at TEXT NOT NULL,
    expires_at TEXT
);

CREATE TABLE IF NOT EXISTS threads (
    thread_id TEXT PRIMARY KEY,
    guild_id TEXT NOT NULL DEFAULT '',
    channel_id TEXT NOT NULL DEFAULT '',
    author_id TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL DEFAULT '',
    first_message_content TEXT NOT NULL DEFAULT '',
    first_message_excerpt TEXT NOT NULL DEFAULT '',
    created_at TEXT,
    last_active_at TEXT,
    archived_at TEXT,
    is_archived INTEGER NOT NULL DEFAULT 0,
    reaction_count INTEGER NOT NULL DEFAULT 0,
    reply_count INTEGER NOT NULL DEFAULT 0,
    latest_update_at TEXT,
    latest_update_link TEXT,
    display_count INTEGER NOT NULL DEFAULT 0,
    collection_count INTEGER NOT NULL DEFAULT 0,
    thumbnail_urls_json TEXT NOT NULL DEFAULT '[]',
    cover_key TEXT,
    cover_status TEXT NOT NULL DEFAULT 'none',
    source_url_expires_at TEXT,
    has_card INTEGER NOT NULL DEFAULT 0,
    card_meta_json TEXT NOT NULL DEFAULT '{}',
    is_rebuild INTEGER NOT NULL DEFAULT 0,
    rebuild_status TEXT NOT NULL DEFAULT 'normal',
    title_tokens TEXT NOT NULL DEFAULT '',
    excerpt_tokens TEXT NOT NULL DEFAULT '',
    primary_source TEXT NOT NULL DEFAULT '',
    content_hash TEXT NOT NULL DEFAULT '',
    change_seq INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT '',
    is_deleted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_d1_threads_channel ON threads(channel_id);
CREATE INDEX IF NOT EXISTS idx_d1_threads_active ON threads(last_active_at);
CREATE INDEX IF NOT EXISTS idx_d1_threads_created ON threads(created_at);
CREATE INDEX IF NOT EXISTS idx_d1_threads_reaction ON threads(reaction_count);
CREATE INDEX IF NOT EXISTS idx_d1_threads_deleted ON threads(is_deleted);

CREATE TABLE IF NOT EXISTS thread_tags (
    thread_id TEXT NOT NULL,
    tag_id TEXT NOT NULL,
    tag_name TEXT NOT NULL,
    PRIMARY KEY (thread_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_d1_tt_name ON thread_tags(tag_name);

CREATE VIRTUAL TABLE IF NOT EXISTS thread_fts USING fts5(
    title_tokens,
    excerpt_tokens,
    content='threads',
    content_rowid='rowid',
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS d1_threads_fts_ai AFTER INSERT ON threads BEGIN
    INSERT INTO thread_fts(rowid, title_tokens, excerpt_tokens)
    VALUES (new.rowid, new.title_tokens, new.excerpt_tokens);
END;

CREATE TRIGGER IF NOT EXISTS d1_threads_fts_ad AFTER DELETE ON threads BEGIN
    INSERT INTO thread_fts(thread_fts, rowid, title_tokens, excerpt_tokens)
    VALUES ('delete', old.rowid, old.title_tokens, old.excerpt_tokens);
END;

CREATE TRIGGER IF NOT EXISTS d1_threads_fts_au AFTER UPDATE ON threads
WHEN new.title_tokens IS NOT old.title_tokens OR new.excerpt_tokens IS NOT old.excerpt_tokens
BEGIN
    INSERT INTO thread_fts(thread_fts, rowid, title_tokens, excerpt_tokens)
    VALUES ('delete', old.rowid, old.title_tokens, old.excerpt_tokens);
    INSERT INTO thread_fts(rowid, title_tokens, excerpt_tokens)
    VALUES (new.rowid, new.title_tokens, new.excerpt_tokens);
END;
"""

D1QueryExecutor = Callable[[str, list[Any]], dict[str, Any]]


def make_httpx_d1_executor(account_id: str, database_id: str, api_token: str) -> D1QueryExecutor:
    try:
        import httpx
    except ImportError as exc:
        raise RuntimeError("d1 adapter requires optional dependency: pip install 'odysseia-indexer[d1]'") from exc
    endpoint = f"https://api.cloudflare.com/client/v4/accounts/{account_id}/d1/database/{database_id}/query"
    headers = {"Authorization": f"Bearer {api_token}", "Content-Type": "application/json"}

    def _exec(sql: str, params: list[Any]) -> dict[str, Any]:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(endpoint, headers=headers, json={"sql": sql, "params": params})
            resp.raise_for_status()
            data = resp.json()
            if not data.get("success", False):
                raise RuntimeError(f"D1 query failed: {data.get('errors')}")
            return data

    return _exec


def estimate_d1_row_writes(envelope: IngestEnvelope) -> int:
    """Conservatively estimate D1 rows written including tags and FTS5 inverted-index amplification."""
    tags = envelope.payload.get("tags") or []
    # 1 thread row + tag deletes/inserts + conservative FTS5 overhead factor (2)
    return 1 + len(tags) * 2 + 2


class CloudflareD1SyncTarget:
    """Idempotent batched delta writer targeting Cloudflare D1 free tier."""

    name = "d1"

    def __init__(
        self,
        *,
        account_id: str | None = None,
        database_id: str | None = None,
        api_token: str | None = None,
        executor: D1QueryExecutor | None = None,
    ) -> None:
        if executor is not None:
            self._exec = executor
            return
        acc = (account_id or os.environ.get("ODY_CF_ACCOUNT_ID", "")).strip()
        db = (database_id or os.environ.get("ODY_CF_D1_DATABASE_ID", "")).strip()
        tok = (api_token or os.environ.get("ODY_CF_API_TOKEN", "")).strip()
        if not (acc and db and tok):
            raise RuntimeError(
                "D1 sync requires ODY_CF_ACCOUNT_ID, ODY_CF_D1_DATABASE_ID, and ODY_CF_API_TOKEN"
            )
        self._exec = make_httpx_d1_executor(acc, db, tok)

    def migrate(self) -> None:
        for stmt in (s.strip() for s in D1_SCHEMA_SQL.split(";") if s.strip()):
            self._exec(stmt, [])

    def push_batch(self, batch: DeltaBatch) -> int:
        import json

        written = 0
        for env in batch.envelopes:
            if env.entity_type != "thread":
                continue
            p = env.payload
            self._exec(
                """
                INSERT INTO threads (
                    thread_id, guild_id, channel_id, author_id, title,
                    first_message_content, first_message_excerpt,
                    created_at, last_active_at, archived_at, is_archived,
                    reaction_count, reply_count, latest_update_at, latest_update_link,
                    display_count, collection_count, thumbnail_urls_json, cover_key,
                    cover_status, source_url_expires_at, has_card, card_meta_json,
                    is_rebuild, rebuild_status, title_tokens, excerpt_tokens,
                    primary_source, content_hash, change_seq, updated_at, is_deleted
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(thread_id) DO UPDATE SET
                    guild_id=excluded.guild_id, channel_id=excluded.channel_id,
                    author_id=excluded.author_id, title=excluded.title,
                    first_message_content=excluded.first_message_content,
                    first_message_excerpt=excluded.first_message_excerpt,
                    created_at=excluded.created_at, last_active_at=excluded.last_active_at,
                    archived_at=excluded.archived_at, is_archived=excluded.is_archived,
                    reaction_count=excluded.reaction_count, reply_count=excluded.reply_count,
                    latest_update_at=excluded.latest_update_at, latest_update_link=excluded.latest_update_link,
                    display_count=excluded.display_count, collection_count=excluded.collection_count,
                    thumbnail_urls_json=excluded.thumbnail_urls_json, cover_key=excluded.cover_key,
                    cover_status=excluded.cover_status, source_url_expires_at=excluded.source_url_expires_at,
                    has_card=excluded.has_card, card_meta_json=excluded.card_meta_json,
                    is_rebuild=excluded.is_rebuild, rebuild_status=excluded.rebuild_status,
                    title_tokens=excluded.title_tokens, excerpt_tokens=excluded.excerpt_tokens,
                    primary_source=excluded.primary_source, content_hash=excluded.content_hash,
                    change_seq=excluded.change_seq, updated_at=excluded.updated_at,
                    is_deleted=excluded.is_deleted
                WHERE excluded.content_hash != threads.content_hash OR threads.change_seq < excluded.change_seq
                """,
                [
                    str(p["thread_id"]),
                    str(p.get("guild_id") or ""),
                    str(p.get("channel_id") or ""),
                    str(p.get("author_id") or ""),
                    str(p.get("title") or ""),
                    str(p.get("first_message_content") or ""),
                    str(p.get("first_message_excerpt") or ""),
                    p.get("created_at"),
                    p.get("last_active_at"),
                    p.get("archived_at"),
                    int(bool(p.get("is_archived", False))),
                    int(p.get("reaction_count") or 0),
                    int(p.get("reply_count") or 0),
                    p.get("latest_update_at"),
                    p.get("latest_update_link"),
                    int(p.get("display_count") or 0),
                    int(p.get("collection_count") or 0),
                    json.dumps(p.get("thumbnail_urls") or [], ensure_ascii=False),
                    p.get("cover_key"),
                    str(p.get("cover_status") or "none"),
                    p.get("source_url_expires_at"),
                    int(bool(p.get("has_card", False))),
                    json.dumps(p.get("card_meta") or {}, ensure_ascii=False),
                    int(bool(p.get("is_rebuild", False))),
                    str(p.get("rebuild_status") or "normal"),
                    str(p.get("title_tokens") or ""),
                    str(p.get("excerpt_tokens") or ""),
                    str(p.get("primary_source") or ""),
                    str(p.get("content_hash") or ""),
                    int(p.get("change_seq") or 0),
                    str(p.get("updated_at") or ""),
                    int(bool(p.get("is_deleted", False))),
                ],
            )
            self._exec("DELETE FROM thread_tags WHERE thread_id = ?", [str(p["thread_id"])])
            for tag in p.get("tags") or []:
                self._exec(
                    "INSERT INTO thread_tags (thread_id, tag_id, tag_name) VALUES (?, ?, ?)",
                    [str(p["thread_id"]), str(tag["tag_id"]), str(tag["name"])],
                )
            written += estimate_d1_row_writes(env)
        return written
