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

CREATE TABLE IF NOT EXISTS booklists (
    booklist_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    cover_image_url TEXT,
    is_public INTEGER NOT NULL DEFAULT 0,
    display_type INTEGER NOT NULL DEFAULT 1,
    item_count INTEGER NOT NULL DEFAULT 0,
    collection_count INTEGER NOT NULL DEFAULT 0,
    view_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS booklist_items (
    item_id TEXT PRIMARY KEY,
    booklist_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    comment TEXT,
    display_order INTEGER NOT NULL DEFAULT 0,
    added_at TEXT NOT NULL,
    UNIQUE(booklist_id, thread_id)
);

CREATE TABLE IF NOT EXISTS user_collections (
    user_id TEXT NOT NULL,
    target_type INTEGER NOT NULL,
    target_id TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, target_type, target_id)
);

CREATE TABLE IF NOT EXISTS thread_follows (
    user_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    followed_at TEXT NOT NULL,
    last_viewed_at TEXT,
    PRIMARY KEY (user_id, thread_id)
);

CREATE TABLE IF NOT EXISTS user_search_preferences (
    user_id TEXT NOT NULL,
    guild_id TEXT NOT NULL DEFAULT '0',
    preferred_channels_json TEXT NOT NULL DEFAULT '[]',
    include_authors_json TEXT NOT NULL DEFAULT '[]',
    exclude_authors_json TEXT NOT NULL DEFAULT '[]',
    created_after TEXT,
    created_before TEXT,
    active_after TEXT,
    active_before TEXT,
    include_tags_json TEXT NOT NULL DEFAULT '[]',
    exclude_tags_json TEXT NOT NULL DEFAULT '[]',
    include_keywords TEXT NOT NULL DEFAULT '',
    exclude_keywords TEXT NOT NULL DEFAULT '',
    exclude_keyword_exemption_markers_json TEXT NOT NULL DEFAULT '["禁","🈲"]',
    preview_image_mode TEXT NOT NULL DEFAULT 'thumbnail',
    results_per_page INTEGER NOT NULL DEFAULT 20,
    sort_method TEXT NOT NULL DEFAULT 'comprehensive',
    custom_base_sort TEXT NOT NULL DEFAULT 'comprehensive',
    PRIMARY KEY (user_id, guild_id)
);

CREATE TABLE IF NOT EXISTS user_update_preferences (
    user_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    auto_sync INTEGER NOT NULL DEFAULT 0,
    no_remind INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, thread_id)
);

CREATE TABLE IF NOT EXISTS banner_items (
    banner_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    cover_image_url TEXT NOT NULL,
    target_scope TEXT NOT NULL DEFAULT 'global',
    applicant_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'approved',
    display_order INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

-- Lightweight cloud metadata/archive index tables (full 1.55M messages stay local + Drive backup)
CREATE TABLE IF NOT EXISTS thread_pins (
    thread_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    ts_ms INTEGER NOT NULL DEFAULT 0,
    author_name TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    fetched_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (thread_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_d1_tp_thread ON thread_pins(thread_id);

CREATE TABLE IF NOT EXISTS cards (
    thread_id TEXT PRIMARY KEY,
    folder TEXT NOT NULL DEFAULT '',
    asset_rel_path TEXT NOT NULL DEFAULT '',
    card_name TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    png_path TEXT NOT NULL DEFAULT '',
    json_path TEXT NOT NULL DEFAULT '',
    json_bytes INTEGER NOT NULL DEFAULT 0,
    download_cmd TEXT NOT NULL DEFAULT '',
    passwords TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    updated_ms INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_d1_cards_status ON cards(status);

CREATE TABLE IF NOT EXISTS card_versions (
    thread_id TEXT NOT NULL,
    version_key TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    is_latest INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'known',
    saved_path TEXT NOT NULL DEFAULT '',
    fetched_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (thread_id, version_key)
);
CREATE INDEX IF NOT EXISTS idx_d1_cv_thread ON card_versions(thread_id, is_latest);

CREATE TABLE IF NOT EXISTS reviews (
    thread_id TEXT PRIMARY KEY,
    lane TEXT NOT NULL DEFAULT '',
    rank_score REAL NOT NULL DEFAULT 0,
    verdict TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    obtain TEXT NOT NULL DEFAULT '',
    obtain_note TEXT NOT NULL DEFAULT '',
    fit_original INTEGER NOT NULL DEFAULT 0,
    fit_nsfw INTEGER NOT NULL DEFAULT 0,
    fit_malelead INTEGER NOT NULL DEFAULT 0,
    fit_harem INTEGER NOT NULL DEFAULT 0,
    fit_score INTEGER NOT NULL DEFAULT 0,
    has_worldbook INTEGER NOT NULL DEFAULT 0,
    has_greeting INTEGER NOT NULL DEFAULT 0,
    has_frontend INTEGER NOT NULL DEFAULT 0,
    has_art INTEGER NOT NULL DEFAULT 0,
    substance INTEGER NOT NULL DEFAULT 0,
    floors_seen INTEGER NOT NULL DEFAULT 0,
    floors_total INTEGER NOT NULL DEFAULT 0,
    evidence TEXT NOT NULL DEFAULT '',
    report_path TEXT NOT NULL DEFAULT '',
    updated_ms INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_d1_reviews_lane ON reviews(lane, verdict, rank_score DESC);

CREATE TABLE IF NOT EXISTS shortlist (
    lane TEXT NOT NULL,
    rank INTEGER NOT NULL DEFAULT 0,
    thread_id TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    verdict TEXT NOT NULL DEFAULT '',
    score REAL NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    updated_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (lane, thread_id)
);

CREATE TABLE IF NOT EXISTS sync_config (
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
    settings_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL DEFAULT ''
);
INSERT OR IGNORE INTO sync_config (id) VALUES (1);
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


def _sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return str(value)
    text = str(value).replace("\x00", "").replace("'", "''")
    return f"'{text}'"


def export_sqlite_to_d1_sql(source_db: str, output_sql: str) -> dict[str, int]:
    """Export canonical SQLite index + personal tables to an idempotent D1 SQL seed file."""
    import sqlite3
    from pathlib import Path

    conn = sqlite3.connect(f"file:{Path(source_db).resolve()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    out = Path(output_sql).expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}

    def _dump_table(fh: Any, table: str, cols: list[str], *, or_replace: bool = True) -> int:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        if not exists:
            return 0
        verb = "INSERT OR REPLACE" if or_replace else "INSERT OR IGNORE"
        col_list = ", ".join(cols)
        cnt = 0
        for row in conn.execute(f"SELECT {col_list} FROM {table}"):
            vals = ", ".join(_sql_literal(row[c]) for c in cols)
            fh.write(f"{verb} INTO {table} ({col_list}) VALUES ({vals});\n")
            cnt += 1
        return cnt

    try:
        with out.open("w", encoding="utf-8") as fh:
            counts["channels"] = _dump_table(
                fh,
                "channels",
                ["channel_id", "guild_id", "name", "kind", "available_tags_json", "active_cursor", "archive_before_ts", "last_discovered_at", "last_reconciled_at"],
            )
            counts["authors"] = _dump_table(
                fh,
                "authors",
                ["author_id", "name", "global_name", "display_name", "avatar_url", "is_negative_cached", "fetched_at", "expires_at"],
            )
            counts["threads"] = _dump_table(
                fh,
                "threads",
                [
                    "thread_id", "guild_id", "channel_id", "author_id", "title",
                    "first_message_content", "first_message_excerpt", "created_at",
                    "last_active_at", "archived_at", "is_archived", "reaction_count",
                    "reply_count", "latest_update_at", "latest_update_link", "display_count",
                    "collection_count", "thumbnail_urls_json", "cover_key", "cover_status",
                    "source_url_expires_at", "has_card", "card_meta_json", "is_rebuild",
                    "rebuild_status", "title_tokens", "excerpt_tokens", "primary_source",
                    "content_hash", "change_seq", "updated_at", "is_deleted",
                ],
            )
            counts["thread_tags"] = _dump_table(fh, "thread_tags", ["thread_id", "tag_id", "tag_name"])
            counts["booklists"] = _dump_table(
                fh,
                "booklists",
                ["booklist_id", "owner_id", "title", "description", "cover_image_url", "is_public", "display_type", "item_count", "collection_count", "view_count", "created_at", "updated_at"],
            )
            counts["booklist_items"] = _dump_table(
                fh,
                "booklist_items",
                ["item_id", "booklist_id", "thread_id", "comment", "display_order", "added_at"],
            )
            counts["user_collections"] = _dump_table(
                fh,
                "user_collections",
                ["user_id", "target_type", "target_id", "note", "created_at"],
            )
            counts["thread_follows"] = _dump_table(
                fh,
                "thread_follows",
                ["user_id", "thread_id", "followed_at", "last_viewed_at"],
            )
            counts["banner_items"] = _dump_table(
                fh,
                "banner_items",
                ["banner_id", "thread_id", "title", "cover_image_url", "target_scope", "applicant_id", "status", "display_order", "created_at"],
            )
            counts["thread_pins"] = _dump_table(
                fh,
                "thread_pins",
                ["thread_id", "message_id", "ts_ms", "author_name", "content", "fetched_ms"],
            )
            counts["cards"] = _dump_table(
                fh,
                "cards",
                ["thread_id", "folder", "asset_rel_path", "card_name", "status", "png_path", "json_path", "json_bytes", "download_cmd", "passwords", "notes", "updated_ms"],
            )
            counts["card_versions"] = _dump_table(
                fh,
                "card_versions",
                ["thread_id", "version_key", "label", "filename", "url", "sha256", "size", "is_latest", "state", "saved_path", "fetched_ms"],
            )
            counts["reviews"] = _dump_table(
                fh,
                "reviews",
                [
                    "thread_id", "lane", "rank_score", "verdict", "reason", "obtain", "obtain_note",
                    "fit_original", "fit_nsfw", "fit_malelead", "fit_harem", "fit_score",
                    "has_worldbook", "has_greeting", "has_frontend", "has_art", "substance",
                    "floors_seen", "floors_total", "evidence", "report_path", "updated_ms",
                ],
            )
            counts["shortlist"] = _dump_table(
                fh,
                "shortlist",
                ["lane", "rank", "thread_id", "title", "verdict", "score", "note", "updated_ms"],
            )
    finally:
        conn.close()
    return counts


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
            p = env.payload
            if env.entity_type == "channel":
                self._exec(
                    """
                    INSERT INTO channels (
                        channel_id, guild_id, name, kind, available_tags_json,
                        active_cursor, archive_before_ts, last_discovered_at, last_reconciled_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(channel_id) DO UPDATE SET
                        guild_id=excluded.guild_id, name=excluded.name, kind=excluded.kind,
                        available_tags_json=excluded.available_tags_json
                    """,
                    [
                        str(p["channel_id"]),
                        str(p.get("guild_id") or ""),
                        str(p.get("name") or ""),
                        str(p.get("kind") or "forum"),
                        json.dumps(p.get("available_tags") or [], ensure_ascii=False),
                        p.get("active_cursor"),
                        p.get("archive_before_ts"),
                        p.get("last_discovered_at"),
                        p.get("last_reconciled_at"),
                    ],
                )
                written += 1
                continue
            if env.entity_type == "author":
                self._exec(
                    """
                    INSERT INTO authors (
                        author_id, name, global_name, display_name, avatar_url,
                        is_negative_cached, fetched_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(author_id) DO UPDATE SET
                        name=excluded.name, global_name=excluded.global_name,
                        display_name=excluded.display_name, avatar_url=excluded.avatar_url,
                        is_negative_cached=excluded.is_negative_cached, fetched_at=excluded.fetched_at
                    """,
                    [
                        str(p["author_id"]),
                        str(p.get("name") or ""),
                        p.get("global_name"),
                        str(p.get("display_name") or ""),
                        p.get("avatar_url"),
                        int(bool(p.get("is_negative_cached", False))),
                        str(p.get("fetched_at") or ""),
                        p.get("expires_at"),
                    ],
                )
                written += 1
                continue
            if env.entity_type != "thread":
                continue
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
