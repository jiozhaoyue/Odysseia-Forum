"""Canonical SQLite StorageAdapter (WAL, zero startup rebuild, content-hash skip, soft delete)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ody_core.crawler_rules import (
    default_record_type_entries,
    make_auto_record_type,
    merge_crawl_index,
    normalize_type_code,
)
from ody_core.merge import merge_thread, record_missing_404
from ody_core.models import (
    AuthorRecord,
    ChannelRecord,
    CrawlEventRecord,
    CrawlTaskRecord,
    DeltaBatch,
    GuildRecord,
    IngestEnvelope,
    RecordTypeEntry,
    TagRecord,
    ThreadCrawlIndex,
    ThreadRecord,
    utc_now_iso,
)
from ody_core.ports import TokenizerAdapter

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta_counters (
    key TEXT PRIMARY KEY,
    value INTEGER NOT NULL
);
INSERT OR IGNORE INTO meta_counters (key, value) VALUES ('change_seq', 0);

CREATE TABLE IF NOT EXISTS guilds (
    guild_id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    icon_url TEXT,
    updated_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS channels (
    channel_id TEXT PRIMARY KEY,
    guild_id TEXT NOT NULL DEFAULT '',
    guild_name TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'forum',
    parent_id TEXT,
    category_name TEXT NOT NULL DEFAULT '',
    position INTEGER NOT NULL DEFAULT 0,
    is_whitelisted INTEGER NOT NULL DEFAULT 0,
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

CREATE TABLE IF NOT EXISTS tags (
    tag_id TEXT PRIMARY KEY,
    channel_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tags_name ON tags(name);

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
    field_provenance_json TEXT NOT NULL DEFAULT '{}',
    content_hash TEXT NOT NULL DEFAULT '',
    change_seq INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT '',
    is_deleted INTEGER NOT NULL DEFAULT 0,
    missing_since TEXT,
    missing_count INTEGER NOT NULL DEFAULT 0,
    next_recheck_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_threads_channel ON threads(channel_id);
CREATE INDEX IF NOT EXISTS idx_threads_author ON threads(author_id);
CREATE INDEX IF NOT EXISTS idx_threads_created ON threads(created_at);
CREATE INDEX IF NOT EXISTS idx_threads_active ON threads(last_active_at);
CREATE INDEX IF NOT EXISTS idx_threads_reaction ON threads(reaction_count);
CREATE INDEX IF NOT EXISTS idx_threads_reply ON threads(reply_count);
CREATE INDEX IF NOT EXISTS idx_threads_change_seq ON threads(change_seq);
CREATE INDEX IF NOT EXISTS idx_threads_deleted ON threads(is_deleted);

CREATE TABLE IF NOT EXISTS thread_tags (
    thread_id TEXT NOT NULL,
    tag_id TEXT NOT NULL,
    tag_name TEXT NOT NULL,
    PRIMARY KEY (thread_id, tag_id)
);
CREATE INDEX IF NOT EXISTS idx_thread_tags_name ON thread_tags(tag_name);

CREATE TABLE IF NOT EXISTS attachments_meta (
    attachment_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    filename TEXT NOT NULL DEFAULT '',
    content_type TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER,
    source_url TEXT,
    local_rel_path TEXT,
    r2_key TEXT,
    sha256 TEXT
);
CREATE INDEX IF NOT EXISTS idx_attachments_thread ON attachments_meta(thread_id);

CREATE TABLE IF NOT EXISTS sync_state (
    target_name TEXT PRIMARY KEY,
    last_change_seq INTEGER NOT NULL DEFAULT 0,
    last_synced_at TEXT,
    rows_written_today INTEGER NOT NULL DEFAULT 0,
    quota_day_utc TEXT
);

CREATE TABLE IF NOT EXISTS record_types (
    code TEXT PRIMARY KEY,
    category TEXT NOT NULL DEFAULT 'system',
    label_zh TEXT NOT NULL DEFAULT '',
    label_en TEXT NOT NULL DEFAULT '',
    severity TEXT NOT NULL DEFAULT 'info',
    retryable INTEGER NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    schema_hint_json TEXT NOT NULL DEFAULT '{}',
    auto_registered INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS crawl_events (
    event_id TEXT PRIMARY KEY,
    ts_iso TEXT NOT NULL,
    run_id TEXT NOT NULL DEFAULT '',
    worker_id TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT '',
    entity_type TEXT NOT NULL DEFAULT 'thread',
    target_id TEXT NOT NULL DEFAULT '',
    guild_id TEXT NOT NULL DEFAULT '',
    channel_id TEXT NOT NULL DEFAULT '',
    type_code TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ok',
    http_status INTEGER,
    retry_after_s REAL,
    duration_ms INTEGER,
    counts_json TEXT NOT NULL DEFAULT '{}',
    detail_json TEXT NOT NULL DEFAULT '{}',
    message TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_crawl_events_ts ON crawl_events(ts_iso DESC);
CREATE INDEX IF NOT EXISTS idx_crawl_events_type ON crawl_events(type_code);
CREATE INDEX IF NOT EXISTS idx_crawl_events_target ON crawl_events(target_id);

CREATE TABLE IF NOT EXISTS thread_crawl_index (
    thread_id TEXT PRIMARY KEY,
    guild_id TEXT NOT NULL DEFAULT '',
    channel_id TEXT NOT NULL DEFAULT '',
    coverage_level TEXT NOT NULL DEFAULT 'none',
    last_seen_msg_id TEXT NOT NULL DEFAULT '',
    last_message_id_remote TEXT NOT NULL DEFAULT '',
    op_count INTEGER NOT NULL DEFAULT 0,
    pin_count INTEGER NOT NULL DEFAULT 0,
    bot_count INTEGER NOT NULL DEFAULT 0,
    linked_count INTEGER NOT NULL DEFAULT 0,
    other_skipped INTEGER NOT NULL DEFAULT 0,
    access_state TEXT NOT NULL DEFAULT 'ok',
    protection_flags_json TEXT NOT NULL DEFAULT '[]',
    last_event_code TEXT NOT NULL DEFAULT '',
    source_node TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tci_channel ON thread_crawl_index(channel_id);
CREATE INDEX IF NOT EXISTS idx_tci_updated ON thread_crawl_index(updated_at DESC);

CREATE TABLE IF NOT EXISTS crawl_tasks (
    task_id TEXT PRIMARY KEY,
    dedupe_key TEXT UNIQUE NOT NULL,
    task_kind TEXT NOT NULL DEFAULT 'targeted_op_pin',
    thread_id TEXT NOT NULL DEFAULT '',
    channel_id TEXT NOT NULL DEFAULT '',
    guild_id TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 5,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    run_after_ms INTEGER NOT NULL DEFAULT 0,
    lease_owner TEXT,
    lease_until_ms INTEGER NOT NULL DEFAULT 0,
    last_error TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_crawl_tasks_status ON crawl_tasks(status, priority, run_after_ms);

CREATE VIRTUAL TABLE IF NOT EXISTS thread_fts USING fts5(
    title_tokens,
    excerpt_tokens,
    content='threads',
    content_rowid='rowid',
    tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS threads_fts_ai AFTER INSERT ON threads BEGIN
    INSERT INTO thread_fts(rowid, title_tokens, excerpt_tokens)
    VALUES (new.rowid, new.title_tokens, new.excerpt_tokens);
END;

CREATE TRIGGER IF NOT EXISTS threads_fts_ad AFTER DELETE ON threads BEGIN
    INSERT INTO thread_fts(thread_fts, rowid, title_tokens, excerpt_tokens)
    VALUES ('delete', old.rowid, old.title_tokens, old.excerpt_tokens);
END;

CREATE TRIGGER IF NOT EXISTS threads_fts_au AFTER UPDATE ON threads
WHEN new.title_tokens IS NOT old.title_tokens OR new.excerpt_tokens IS NOT old.excerpt_tokens
BEGIN
    INSERT INTO thread_fts(thread_fts, rowid, title_tokens, excerpt_tokens)
    VALUES ('delete', old.rowid, old.title_tokens, old.excerpt_tokens);
    INSERT INTO thread_fts(rowid, title_tokens, excerpt_tokens)
    VALUES (new.rowid, new.title_tokens, new.excerpt_tokens);
END;
"""


def _open_conn(
    db_path: Path,
    *,
    busy_timeout_ms: int = 10000,
    journal_mode: str = "WAL",
    synchronous: str = "NORMAL",
    read_only: bool = False,
) -> sqlite3.Connection:
    if read_only:
        conn = sqlite3.connect(
            f"file:{db_path.resolve()}?mode=ro",
            uri=True,
            timeout=busy_timeout_ms / 1000.0,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
        return conn
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(db_path),
        timeout=busy_timeout_ms / 1000.0,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    conn.execute(f"PRAGMA journal_mode={journal_mode}")
    conn.execute(f"PRAGMA synchronous={synchronous}")
    conn.execute("PRAGMA foreign_keys=OFF")
    return conn


def _row_to_thread(conn: sqlite3.Connection, row: sqlite3.Row) -> ThreadRecord:
    tid = str(row["thread_id"])
    trows = conn.execute(
        "SELECT tag_id, tag_name FROM thread_tags WHERE thread_id = ? ORDER BY tag_name ASC, tag_id ASC",
        (tid,),
    ).fetchall()
    tags = [
        TagRecord(tag_id=str(r["tag_id"]), channel_id=str(row["channel_id"]), name=str(r["tag_name"]))
        for r in trows
    ]
    return ThreadRecord(
        thread_id=tid,
        guild_id=str(row["guild_id"] or ""),
        channel_id=str(row["channel_id"] or ""),
        author_id=str(row["author_id"] or ""),
        title=str(row["title"] or ""),
        first_message_content=str(row["first_message_content"] or ""),
        first_message_excerpt=str(row["first_message_excerpt"] or ""),
        created_at=row["created_at"],
        last_active_at=row["last_active_at"],
        archived_at=row["archived_at"],
        is_archived=bool(row["is_archived"]),
        reaction_count=int(row["reaction_count"] or 0),
        reply_count=int(row["reply_count"] or 0),
        latest_update_at=row["latest_update_at"],
        latest_update_link=row["latest_update_link"],
        display_count=int(row["display_count"] or 0),
        collection_count=int(row["collection_count"] or 0),
        thumbnail_urls=json.loads(row["thumbnail_urls_json"] or "[]"),
        cover_key=row["cover_key"],
        cover_status=row["cover_status"] or "none",
        source_url_expires_at=row["source_url_expires_at"],
        has_card=bool(row["has_card"]),
        card_meta=json.loads(row["card_meta_json"] or "{}"),
        is_rebuild=bool(row["is_rebuild"]),
        rebuild_status=row["rebuild_status"] or "normal",
        tags=tags,
        title_tokens=str(row["title_tokens"] or ""),
        excerpt_tokens=str(row["excerpt_tokens"] or ""),
        primary_source=str(row["primary_source"] or ""),
        field_provenance=json.loads(row["field_provenance_json"] or "{}"),
        content_hash=str(row["content_hash"] or ""),
        change_seq=int(row["change_seq"] or 0),
        updated_at=str(row["updated_at"] or ""),
        is_deleted=bool(row["is_deleted"]),
        missing_since=row["missing_since"],
        missing_count=int(row["missing_count"] or 0),
        next_recheck_at=row["next_recheck_at"],
    )


class SQLiteStorageAdapter:
    name = "sqlite"

    def __init__(
        self,
        db_path: str | Path,
        *,
        busy_timeout_ms: int = 10000,
        journal_mode: str = "WAL",
        synchronous: str = "NORMAL",
        read_only: bool = False,
    ) -> None:
        self.db_path = Path(db_path).expanduser().resolve()
        self.busy_timeout_ms = busy_timeout_ms
        self.journal_mode = journal_mode
        self.synchronous = synchronous
        self.read_only = read_only
        self._conn = _open_conn(
            self.db_path,
            busy_timeout_ms=busy_timeout_ms,
            journal_mode=journal_mode,
            synchronous=synchronous,
            read_only=read_only,
        )

    def _next_seq(self) -> int:
        self._conn.execute(
            "UPDATE meta_counters SET value = value + 1 WHERE key = 'change_seq'"
        )
        return int(
            self._conn.execute(
                "SELECT value FROM meta_counters WHERE key = 'change_seq'"
            ).fetchone()[0]
        )

    def _ensure_channel_columns(self) -> None:
        cols = {str(r[1]) for r in self._conn.execute("PRAGMA table_info(channels)").fetchall()}
        migrations = (
            ("guild_name", "ALTER TABLE channels ADD COLUMN guild_name TEXT NOT NULL DEFAULT ''"),
            ("parent_id", "ALTER TABLE channels ADD COLUMN parent_id TEXT"),
            ("category_name", "ALTER TABLE channels ADD COLUMN category_name TEXT NOT NULL DEFAULT ''"),
            ("position", "ALTER TABLE channels ADD COLUMN position INTEGER NOT NULL DEFAULT 0"),
            ("is_whitelisted", "ALTER TABLE channels ADD COLUMN is_whitelisted INTEGER NOT NULL DEFAULT 0"),
        )
        for col, ddl in migrations:
            if col not in cols:
                self._conn.execute(ddl)

    def _seed_record_types(self) -> None:
        entries = default_record_type_entries()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            for e in entries:
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO record_types (
                        code, category, label_zh, label_en, severity, retryable,
                        description, schema_hint_json, auto_registered, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        e.code,
                        e.category,
                        e.label_zh,
                        e.label_en,
                        e.severity,
                        int(e.retryable),
                        e.description,
                        json.dumps(e.schema_hint, ensure_ascii=False),
                        int(e.auto_registered),
                        e.created_at,
                    ),
                )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def migrate(self) -> None:
        if self.read_only:
            raise RuntimeError("Cannot migrate a read-only SQLite connection")
        self._conn.executescript(_SCHEMA_SQL)
        self._ensure_channel_columns()
        self._seed_record_types()

    def health(self) -> dict[str, Any]:
        counts = {}
        for tbl in ("channels", "authors", "threads", "attachments_meta"):
            row = self._conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (tbl,)
            ).fetchone()
            counts[tbl] = (
                int(self._conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
                if row
                else 0
            )
        seq_row = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta_counters'"
        ).fetchone()
        latest_seq = (
            int(
                self._conn.execute(
                    "SELECT value FROM meta_counters WHERE key='change_seq'"
                ).fetchone()[0]
            )
            if seq_row
            else 0
        )
        return {
            "status": "ok",
            "adapter": self.name,
            "db_path": str(self.db_path),
            "read_only": self.read_only,
            "latest_change_seq": latest_seq,
            "counts": counts,
        }

    def upsert_guild(self, guild: GuildRecord) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO guilds (guild_id, name, icon_url, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(guild_id) DO UPDATE SET
                    name = CASE WHEN excluded.name != '' THEN excluded.name ELSE guilds.name END,
                    icon_url = COALESCE(excluded.icon_url, guilds.icon_url),
                    updated_at = excluded.updated_at
                """,
                (guild.guild_id, guild.name, guild.icon_url, guild.updated_at or utc_now_iso()),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def list_guilds(self) -> list[GuildRecord]:
        row = self._conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='guilds'"
        ).fetchone()
        if not row:
            return []
        rows = self._conn.execute("SELECT * FROM guilds ORDER BY name ASC, guild_id ASC").fetchall()
        return [
            GuildRecord(
                guild_id=str(r["guild_id"]),
                name=str(r["name"] or ""),
                icon_url=r["icon_url"],
                updated_at=str(r["updated_at"] or ""),
            )
            for r in rows
        ]

    def upsert_channel(self, channel: ChannelRecord) -> None:
        tags_json = json.dumps([t.model_dump() for t in channel.available_tags], ensure_ascii=False)
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO channels (
                    channel_id, guild_id, guild_name, name, kind,
                    parent_id, category_name, position, is_whitelisted,
                    available_tags_json,
                    active_cursor, archive_before_ts, last_discovered_at, last_reconciled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(channel_id) DO UPDATE SET
                    guild_id = CASE WHEN excluded.guild_id != '' THEN excluded.guild_id ELSE channels.guild_id END,
                    guild_name = CASE WHEN excluded.guild_name != '' THEN excluded.guild_name ELSE channels.guild_name END,
                    name = CASE WHEN excluded.name != '' THEN excluded.name ELSE channels.name END,
                    kind = excluded.kind,
                    parent_id = COALESCE(excluded.parent_id, channels.parent_id),
                    category_name = CASE WHEN excluded.category_name != '' THEN excluded.category_name ELSE channels.category_name END,
                    position = CASE WHEN excluded.position != 0 THEN excluded.position ELSE channels.position END,
                    is_whitelisted = CASE WHEN excluded.is_whitelisted != 0 THEN excluded.is_whitelisted ELSE channels.is_whitelisted END,
                    available_tags_json = CASE WHEN excluded.available_tags_json != '[]' THEN excluded.available_tags_json ELSE channels.available_tags_json END,
                    active_cursor = COALESCE(excluded.active_cursor, channels.active_cursor),
                    archive_before_ts = COALESCE(excluded.archive_before_ts, channels.archive_before_ts),
                    last_discovered_at = COALESCE(excluded.last_discovered_at, channels.last_discovered_at),
                    last_reconciled_at = COALESCE(excluded.last_reconciled_at, channels.last_reconciled_at)
                """,
                (
                    channel.channel_id,
                    channel.guild_id,
                    channel.guild_name,
                    channel.name,
                    channel.kind,
                    channel.parent_id,
                    channel.category_name,
                    int(channel.position),
                    int(channel.is_whitelisted),
                    tags_json,
                    channel.active_cursor,
                    channel.archive_before_ts,
                    channel.last_discovered_at,
                    channel.last_reconciled_at,
                ),
            )
            for tag in channel.available_tags:
                self._conn.execute(
                    """
                    INSERT INTO tags (tag_id, channel_id, name) VALUES (?, ?, ?)
                    ON CONFLICT(tag_id) DO UPDATE SET name = excluded.name, channel_id = excluded.channel_id
                    """,
                    (tag.tag_id, tag.channel_id or channel.channel_id, tag.name),
                )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def list_channels(
        self,
        guild_id: str | None = None,
        *,
        whitelist_ids: set[str] | None = None,
        include_unlisted: bool = True,
    ) -> list[ChannelRecord]:
        if guild_id:
            rows = self._conn.execute(
                "SELECT * FROM channels WHERE guild_id = ? ORDER BY position ASC, name ASC, channel_id ASC",
                (guild_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM channels ORDER BY guild_id ASC, position ASC, name ASC, channel_id ASC"
            ).fetchall()
        out: list[ChannelRecord] = []
        wl = {str(x) for x in whitelist_ids} if whitelist_ids else set()
        for r in rows:
            cid = str(r["channel_id"])
            keys = set(r.keys())
            if wl and not include_unlisted and cid not in wl:
                continue
            raw_tags = json.loads(r["available_tags_json"] or "[]")
            tags = [TagRecord.model_validate(t) for t in raw_tags]
            is_wl = (cid in wl) if wl else bool(r["is_whitelisted"] if "is_whitelisted" in keys else 0)
            out.append(
                ChannelRecord(
                    channel_id=cid,
                    guild_id=str(r["guild_id"] or ""),
                    guild_name=str(r["guild_name"] or "") if "guild_name" in keys else "",
                    name=str(r["name"] or ""),
                    kind=str(r["kind"] or "forum"),
                    parent_id=r["parent_id"] if "parent_id" in keys else None,
                    category_name=str(r["category_name"] or "") if "category_name" in keys else "",
                    position=int(r["position"] or 0) if "position" in keys else 0,
                    is_whitelisted=is_wl,
                    available_tags=tags,
                    active_cursor=r["active_cursor"],
                    archive_before_ts=r["archive_before_ts"],
                    last_discovered_at=r["last_discovered_at"],
                    last_reconciled_at=r["last_reconciled_at"],
                )
            )
        return out

    def sync_whitelist_flags(self, whitelist_ids: Sequence[str]) -> None:
        wl = [str(x).strip() for x in whitelist_ids if str(x).strip()]
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute("UPDATE channels SET is_whitelisted = 0")
            for cid in wl:
                self._conn.execute("UPDATE channels SET is_whitelisted = 1 WHERE channel_id = ?", (cid,))
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def get_author(self, author_id: str, now_iso: str | None = None) -> AuthorRecord | None:
        row = self._conn.execute(
            "SELECT * FROM authors WHERE author_id = ?", (str(author_id),)
        ).fetchone()
        if not row:
            return None
        expires_at = row["expires_at"]
        ref_now = now_iso or utc_now_iso()
        if expires_at and expires_at <= ref_now:
            return None
        return AuthorRecord(
            author_id=str(row["author_id"]),
            name=str(row["name"] or ""),
            global_name=row["global_name"],
            display_name=str(row["display_name"] or ""),
            avatar_url=row["avatar_url"],
            is_negative_cached=bool(row["is_negative_cached"]),
            fetched_at=str(row["fetched_at"] or ""),
            expires_at=expires_at,
        )

    def upsert_author(self, author: AuthorRecord) -> None:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO authors (
                    author_id, name, global_name, display_name, avatar_url,
                    is_negative_cached, fetched_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(author_id) DO UPDATE SET
                    name = excluded.name,
                    global_name = excluded.global_name,
                    display_name = excluded.display_name,
                    avatar_url = excluded.avatar_url,
                    is_negative_cached = excluded.is_negative_cached,
                    fetched_at = excluded.fetched_at,
                    expires_at = excluded.expires_at
                """,
                (
                    author.author_id,
                    author.name,
                    author.global_name,
                    author.display_name,
                    author.avatar_url,
                    int(author.is_negative_cached),
                    author.fetched_at,
                    author.expires_at,
                ),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def get_thread(self, thread_id: str) -> ThreadRecord | None:
        row = self._conn.execute(
            "SELECT * FROM threads WHERE thread_id = ?", (str(thread_id),)
        ).fetchone()
        if not row:
            return None
        return _row_to_thread(self._conn, row)

    def upsert_thread_envelope(
        self,
        envelope: IngestEnvelope,
        tokenizer: TokenizerAdapter | None = None,
    ) -> tuple[bool, int]:
        thread_id = str(envelope.payload["thread_id"])
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT * FROM threads WHERE thread_id = ?", (thread_id,)
            ).fetchone()
            existing = _row_to_thread(self._conn, row) if row else None

            title_src = str(envelope.payload.get("title") or (existing.title if existing else ""))
            excerpt_src = str(
                envelope.payload.get("first_message_excerpt")
                or (existing.first_message_excerpt if existing else "")
            )
            title_toks = tokenizer.tokenize(title_src) if tokenizer is not None else None
            excerpt_toks = tokenizer.tokenize(excerpt_src) if tokenizer is not None else None

            merged, changed = merge_thread(
                existing,
                envelope,
                title_tokens=title_toks,
                excerpt_tokens=excerpt_toks,
            )
            if not changed:
                self._conn.execute("COMMIT")
                return False, existing.change_seq if existing else 0

            seq = self._next_seq()
            merged.change_seq = seq
            self._write_thread_row(merged)
            self._conn.execute("COMMIT")
            return True, seq
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def _write_thread_row(self, record: ThreadRecord) -> None:
        self._conn.execute(
            """
            INSERT INTO threads (
                thread_id, guild_id, channel_id, author_id, title,
                first_message_content, first_message_excerpt,
                created_at, last_active_at, archived_at, is_archived,
                reaction_count, reply_count, latest_update_at, latest_update_link,
                display_count, collection_count,
                thumbnail_urls_json, cover_key, cover_status, source_url_expires_at,
                has_card, card_meta_json, is_rebuild, rebuild_status,
                title_tokens, excerpt_tokens,
                primary_source, field_provenance_json, content_hash, change_seq, updated_at,
                is_deleted, missing_since, missing_count, next_recheck_at
            ) VALUES (
                ?, ?, ?, ?, ?,
                ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?,
                ?, ?, ?, ?, ?,
                ?, ?, ?, ?
            )
            ON CONFLICT(thread_id) DO UPDATE SET
                guild_id = excluded.guild_id,
                channel_id = excluded.channel_id,
                author_id = excluded.author_id,
                title = excluded.title,
                first_message_content = excluded.first_message_content,
                first_message_excerpt = excluded.first_message_excerpt,
                created_at = excluded.created_at,
                last_active_at = excluded.last_active_at,
                archived_at = excluded.archived_at,
                is_archived = excluded.is_archived,
                reaction_count = excluded.reaction_count,
                reply_count = excluded.reply_count,
                latest_update_at = excluded.latest_update_at,
                latest_update_link = excluded.latest_update_link,
                display_count = excluded.display_count,
                collection_count = excluded.collection_count,
                thumbnail_urls_json = excluded.thumbnail_urls_json,
                cover_key = excluded.cover_key,
                cover_status = excluded.cover_status,
                source_url_expires_at = excluded.source_url_expires_at,
                has_card = excluded.has_card,
                card_meta_json = excluded.card_meta_json,
                is_rebuild = excluded.is_rebuild,
                rebuild_status = excluded.rebuild_status,
                title_tokens = excluded.title_tokens,
                excerpt_tokens = excluded.excerpt_tokens,
                primary_source = excluded.primary_source,
                field_provenance_json = excluded.field_provenance_json,
                content_hash = excluded.content_hash,
                change_seq = excluded.change_seq,
                updated_at = excluded.updated_at,
                is_deleted = excluded.is_deleted,
                missing_since = excluded.missing_since,
                missing_count = excluded.missing_count,
                next_recheck_at = excluded.next_recheck_at
            """,
            (
                record.thread_id,
                record.guild_id,
                record.channel_id,
                record.author_id,
                record.title,
                record.first_message_content,
                record.first_message_excerpt,
                record.created_at,
                record.last_active_at,
                record.archived_at,
                int(record.is_archived),
                record.reaction_count,
                record.reply_count,
                record.latest_update_at,
                record.latest_update_link,
                record.display_count,
                record.collection_count,
                json.dumps(record.thumbnail_urls, ensure_ascii=False),
                record.cover_key,
                record.cover_status,
                record.source_url_expires_at,
                int(record.has_card),
                json.dumps(record.card_meta, ensure_ascii=False),
                int(record.is_rebuild),
                record.rebuild_status,
                record.title_tokens,
                record.excerpt_tokens,
                record.primary_source,
                json.dumps(record.field_provenance, ensure_ascii=False),
                record.content_hash,
                record.change_seq,
                record.updated_at,
                int(record.is_deleted),
                record.missing_since,
                record.missing_count,
                record.next_recheck_at,
            ),
        )
        self._conn.execute("DELETE FROM thread_tags WHERE thread_id = ?", (record.thread_id,))
        for tag in record.tags:
            self._conn.execute(
                """
                INSERT INTO tags (tag_id, channel_id, name) VALUES (?, ?, ?)
                ON CONFLICT(tag_id) DO UPDATE SET name = excluded.name
                """,
                (tag.tag_id, tag.channel_id or record.channel_id, tag.name),
            )
            self._conn.execute(
                "INSERT INTO thread_tags (thread_id, tag_id, tag_name) VALUES (?, ?, ?)",
                (record.thread_id, tag.tag_id, tag.name),
            )

    def upsert_attachments(self, attachments: Sequence[dict[str, Any]]) -> int:
        if not attachments:
            return 0
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            count = 0
            for att in attachments:
                self._conn.execute(
                    """
                    INSERT INTO attachments_meta (
                        attachment_id, thread_id, filename, content_type, size_bytes,
                        source_url, local_rel_path, r2_key, sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(attachment_id) DO UPDATE SET
                        filename = excluded.filename,
                        content_type = COALESCE(excluded.content_type, attachments_meta.content_type),
                        size_bytes = COALESCE(excluded.size_bytes, attachments_meta.size_bytes),
                        source_url = COALESCE(excluded.source_url, attachments_meta.source_url),
                        local_rel_path = COALESCE(excluded.local_rel_path, attachments_meta.local_rel_path),
                        r2_key = COALESCE(excluded.r2_key, attachments_meta.r2_key),
                        sha256 = COALESCE(excluded.sha256, attachments_meta.sha256)
                    """,
                    (
                        str(att["attachment_id"]),
                        str(att["thread_id"]),
                        str(att.get("filename") or ""),
                        str(att.get("content_type") or ""),
                        att.get("size_bytes"),
                        att.get("source_url"),
                        att.get("local_rel_path"),
                        att.get("r2_key"),
                        att.get("sha256"),
                    ),
                )
                count += 1
            self._conn.execute("COMMIT")
            return count
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def record_thread_missing(
        self,
        thread_id: str,
        *,
        soft_delete_threshold: int = 3,
        recheck_after_hours: int = 12,
        observed_at: str | None = None,
    ) -> bool:
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT * FROM threads WHERE thread_id = ?", (str(thread_id),)
            ).fetchone()
            if not row:
                self._conn.execute("COMMIT")
                return False
            existing = _row_to_thread(self._conn, row)
            updated = record_missing_404(
                existing,
                soft_delete_threshold=soft_delete_threshold,
                recheck_after_hours=recheck_after_hours,
                observed_at=observed_at,
            )
            updated.change_seq = self._next_seq()
            self._write_thread_row(updated)
            self._conn.execute("COMMIT")
            return updated.is_deleted
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def list_tags(self, channel_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        if channel_id:
            rows = self._conn.execute(
                """
                SELECT tt.tag_name AS name, COUNT(*) AS thread_count
                FROM thread_tags tt
                JOIN threads t ON t.thread_id = tt.thread_id
                WHERE t.channel_id = ? AND t.is_deleted = 0
                GROUP BY tt.tag_name
                ORDER BY thread_count DESC, name ASC
                LIMIT ?
                """,
                (str(channel_id), int(limit)),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT tt.tag_name AS name, COUNT(*) AS thread_count
                FROM thread_tags tt
                JOIN threads t ON t.thread_id = tt.thread_id
                WHERE t.is_deleted = 0
                GROUP BY tt.tag_name
                ORDER BY thread_count DESC, name ASC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        return [dict(r) for r in rows]

    def export_delta(self, since_seq: int, limit: int = 500) -> DeltaBatch:
        rows = self._conn.execute(
            """
            SELECT * FROM threads
            WHERE change_seq > ?
            ORDER BY change_seq ASC
            LIMIT ?
            """,
            (int(since_seq), int(limit)),
        ).fetchall()
        envelopes: list[IngestEnvelope] = []
        to_seq = int(since_seq)
        for row in rows:
            rec = _row_to_thread(self._conn, row)
            to_seq = max(to_seq, rec.change_seq)
            payload = rec.model_dump()
            payload["tags"] = [t.model_dump() for t in rec.tags]
            envelopes.append(
                IngestEnvelope(
                    source=rec.primary_source or "sqlite_export",
                    observed_at=rec.updated_at or utc_now_iso(),
                    entity_type="thread",
                    payload=payload,
                )
            )
        return DeltaBatch(from_seq=int(since_seq), to_seq=to_seq, envelopes=envelopes)

    def reindex_fts(self, tokenizer: TokenizerAdapter) -> int:
        rows = self._conn.execute("SELECT rowid, title, first_message_excerpt FROM threads").fetchall()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            for r in rows:
                t_tok = tokenizer.tokenize(str(r["title"] or ""))
                e_tok = tokenizer.tokenize(str(r["first_message_excerpt"] or ""))
                self._conn.execute(
                    "UPDATE threads SET title_tokens = ?, excerpt_tokens = ? WHERE rowid = ?",
                    (t_tok, e_tok, int(r["rowid"])),
                )
            self._conn.execute("INSERT INTO thread_fts(thread_fts) VALUES('rebuild')")
            self._conn.execute("COMMIT")
            return len(rows)
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def get_sync_state(self, target_name: str) -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM sync_state WHERE target_name = ?", (target_name,)
        ).fetchone()
        if not row:
            return {
                "target_name": target_name,
                "last_change_seq": 0,
                "last_synced_at": None,
                "rows_written_today": 0,
                "quota_day_utc": None,
            }
        return dict(row)

    def update_sync_state(
        self,
        target_name: str,
        last_change_seq: int,
        rows_written_delta: int = 0,
        quota_day_utc: str | None = None,
    ) -> None:
        day = quota_day_utc or utc_now_iso()[:10]
        now = utc_now_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self.get_sync_state(target_name)
            prev_written = int(cur["rows_written_today"] or 0) if cur["quota_day_utc"] == day else 0
            self._conn.execute(
                """
                INSERT INTO sync_state (
                    target_name, last_change_seq, last_synced_at, rows_written_today, quota_day_utc
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(target_name) DO UPDATE SET
                    last_change_seq = excluded.last_change_seq,
                    last_synced_at = excluded.last_synced_at,
                    rows_written_today = excluded.rows_written_today,
                    quota_day_utc = excluded.quota_day_utc
                """,
                (target_name, int(last_change_seq), now, prev_written + int(rows_written_delta), day),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise


    def ensure_record_type(
        self,
        raw_code: str,
        *,
        category: str = "system",
        label_zh: str = "",
        label_en: str = "",
        severity: str = "info",
        retryable: bool = False,
        description: str = "",
        worker_id: str = "",
        run_id: str = "",
    ) -> tuple[RecordTypeEntry, bool]:
        code = normalize_type_code(raw_code)
        row = self._conn.execute("SELECT * FROM record_types WHERE code = ?", (code,)).fetchone()
        if row:
            return (
                RecordTypeEntry(
                    code=str(row["code"]),
                    category=row["category"],
                    label_zh=str(row["label_zh"] or ""),
                    label_en=str(row["label_en"] or ""),
                    severity=row["severity"],
                    retryable=bool(row["retryable"]),
                    description=str(row["description"] or ""),
                    schema_hint=json.loads(row["schema_hint_json"] or "{}"),
                    auto_registered=bool(row["auto_registered"]),
                    created_at=str(row["created_at"] or ""),
                ),
                False,
            )
        entry = make_auto_record_type(
            code,
            category=category,
            label_zh=label_zh,
            label_en=label_en,
            severity=severity,
            retryable=retryable,
            description=description,
        )
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO record_types (
                    code, category, label_zh, label_en, severity, retryable,
                    description, schema_hint_json, auto_registered, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
                """,
                (
                    entry.code,
                    entry.category,
                    entry.label_zh,
                    entry.label_en,
                    entry.severity,
                    int(entry.retryable),
                    entry.description,
                    json.dumps(entry.schema_hint, ensure_ascii=False),
                    entry.created_at,
                ),
            )
            if entry.code != "RECORD_TYPE_AUTO_ADDED":
                self._conn.execute(
                    """
                    INSERT INTO crawl_events (
                        event_id, ts_iso, run_id, worker_id, scope, entity_type, target_id,
                        guild_id, channel_id, type_code, status, detail_json, message
                    ) VALUES (?, ?, ?, ?, 'registry', 'sync', ?, '', '', 'RECORD_TYPE_AUTO_ADDED', 'ok', ?, ?)
                    """,
                    (
                        f"evt-{uuid.uuid4().hex[:16]}",
                        entry.created_at,
                        run_id,
                        worker_id,
                        entry.code,
                        json.dumps({"category": entry.category, "severity": entry.severity}, ensure_ascii=False),
                        f"Auto-registered record type {entry.code}",
                    ),
                )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise
        return entry, True

    def list_record_types(self, category: str | None = None) -> list[RecordTypeEntry]:
        if category:
            rows = self._conn.execute(
                "SELECT * FROM record_types WHERE category = ? ORDER BY code ASC", (category,)
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM record_types ORDER BY category ASC, code ASC"
            ).fetchall()
        return [
            RecordTypeEntry(
                code=str(r["code"]),
                category=r["category"],
                label_zh=str(r["label_zh"] or ""),
                label_en=str(r["label_en"] or ""),
                severity=r["severity"],
                retryable=bool(r["retryable"]),
                description=str(r["description"] or ""),
                schema_hint=json.loads(r["schema_hint_json"] or "{}"),
                auto_registered=bool(r["auto_registered"]),
                created_at=str(r["created_at"] or ""),
            )
            for r in rows
        ]

    def record_event(
        self,
        event: CrawlEventRecord,
        *,
        auto_category: str = "system",
        auto_label_zh: str = "",
        auto_label_en: str = "",
        auto_severity: str = "info",
        auto_description: str = "",
    ) -> CrawlEventRecord:
        code = normalize_type_code(event.type_code)
        self.ensure_record_type(
            code,
            category=auto_category,
            label_zh=auto_label_zh,
            label_en=auto_label_en,
            severity=auto_severity,
            description=auto_description,
            worker_id=event.worker_id,
            run_id=event.run_id,
        )
        eid = event.event_id or f"evt-{uuid.uuid4().hex[:16]}"
        ts = event.ts_iso or utc_now_iso()
        stored = event.model_copy(update={"event_id": eid, "ts_iso": ts, "type_code": code})
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO crawl_events (
                    event_id, ts_iso, run_id, worker_id, scope, entity_type, target_id,
                    guild_id, channel_id, type_code, status, http_status, retry_after_s,
                    duration_ms, counts_json, detail_json, message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    stored.event_id,
                    stored.ts_iso,
                    stored.run_id,
                    stored.worker_id,
                    stored.scope,
                    stored.entity_type,
                    stored.target_id,
                    stored.guild_id,
                    stored.channel_id,
                    stored.type_code,
                    stored.status,
                    stored.http_status,
                    stored.retry_after_s,
                    stored.duration_ms,
                    json.dumps(stored.counts, ensure_ascii=False),
                    json.dumps(stored.detail, ensure_ascii=False),
                    stored.message,
                ),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise
        return stored

    def list_crawl_events(
        self,
        *,
        limit: int = 100,
        type_code: str | None = None,
        target_id: str | None = None,
        since_ts: str | None = None,
    ) -> list[CrawlEventRecord]:
        clauses: list[str] = []
        params: list[Any] = []
        if type_code:
            clauses.append("type_code = ?")
            params.append(normalize_type_code(type_code))
        if target_id:
            clauses.append("target_id = ?")
            params.append(str(target_id))
        if since_ts:
            clauses.append("ts_iso > ?")
            params.append(str(since_ts))
        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        lim = max(1, min(1000, int(limit)))
        params.append(lim)
        rows = self._conn.execute(
            f"SELECT * FROM crawl_events {where} ORDER BY ts_iso DESC LIMIT ?",
            params,
        ).fetchall()
        return [
            CrawlEventRecord(
                event_id=str(r["event_id"]),
                ts_iso=str(r["ts_iso"]),
                run_id=str(r["run_id"] or ""),
                worker_id=str(r["worker_id"] or ""),
                scope=str(r["scope"] or ""),
                entity_type=r["entity_type"],
                target_id=str(r["target_id"] or ""),
                guild_id=str(r["guild_id"] or ""),
                channel_id=str(r["channel_id"] or ""),
                type_code=str(r["type_code"]),
                status=r["status"],
                http_status=r["http_status"],
                retry_after_s=r["retry_after_s"],
                duration_ms=r["duration_ms"],
                counts=json.loads(r["counts_json"] or "{}"),
                detail=json.loads(r["detail_json"] or "{}"),
                message=str(r["message"] or ""),
            )
            for r in rows
        ]

    def get_crawl_index(self, thread_id: str) -> ThreadCrawlIndex | None:
        row = self._conn.execute(
            "SELECT * FROM thread_crawl_index WHERE thread_id = ?", (str(thread_id),)
        ).fetchone()
        if not row:
            return None
        return ThreadCrawlIndex(
            thread_id=str(row["thread_id"]),
            guild_id=str(row["guild_id"] or ""),
            channel_id=str(row["channel_id"] or ""),
            coverage_level=row["coverage_level"],
            last_seen_msg_id=str(row["last_seen_msg_id"] or ""),
            last_message_id_remote=str(row["last_message_id_remote"] or ""),
            op_count=int(row["op_count"] or 0),
            pin_count=int(row["pin_count"] or 0),
            bot_count=int(row["bot_count"] or 0),
            linked_count=int(row["linked_count"] or 0),
            other_skipped=int(row["other_skipped"] or 0),
            access_state=row["access_state"],
            protection_flags=json.loads(row["protection_flags_json"] or "[]"),
            last_event_code=str(row["last_event_code"] or ""),
            source_node=str(row["source_node"] or ""),
            updated_at=str(row["updated_at"] or ""),
        )

    def upsert_crawl_index(self, index: ThreadCrawlIndex) -> ThreadCrawlIndex:
        existing = self.get_crawl_index(index.thread_id)
        merged_dict = merge_crawl_index(
            existing.model_dump() if existing else None,
            index.model_dump(),
        )
        merged = ThreadCrawlIndex.model_validate(merged_dict)
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            self._conn.execute(
                """
                INSERT INTO thread_crawl_index (
                    thread_id, guild_id, channel_id, coverage_level,
                    last_seen_msg_id, last_message_id_remote,
                    op_count, pin_count, bot_count, linked_count, other_skipped,
                    access_state, protection_flags_json, last_event_code, source_node, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(thread_id) DO UPDATE SET
                    guild_id = excluded.guild_id,
                    channel_id = excluded.channel_id,
                    coverage_level = excluded.coverage_level,
                    last_seen_msg_id = excluded.last_seen_msg_id,
                    last_message_id_remote = excluded.last_message_id_remote,
                    op_count = excluded.op_count,
                    pin_count = excluded.pin_count,
                    bot_count = excluded.bot_count,
                    linked_count = excluded.linked_count,
                    other_skipped = excluded.other_skipped,
                    access_state = excluded.access_state,
                    protection_flags_json = excluded.protection_flags_json,
                    last_event_code = excluded.last_event_code,
                    source_node = excluded.source_node,
                    updated_at = excluded.updated_at
                """,
                (
                    merged.thread_id,
                    merged.guild_id,
                    merged.channel_id,
                    merged.coverage_level,
                    merged.last_seen_msg_id,
                    merged.last_message_id_remote,
                    merged.op_count,
                    merged.pin_count,
                    merged.bot_count,
                    merged.linked_count,
                    merged.other_skipped,
                    merged.access_state,
                    json.dumps(merged.protection_flags, ensure_ascii=False),
                    merged.last_event_code,
                    merged.source_node,
                    merged.updated_at,
                ),
            )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise
        return merged

    def list_crawl_index(
        self,
        *,
        since_updated_at: str | None = None,
        limit: int = 500,
    ) -> list[ThreadCrawlIndex]:
        lim = max(1, min(5000, int(limit)))
        if since_updated_at:
            rows = self._conn.execute(
                "SELECT * FROM thread_crawl_index WHERE updated_at > ? ORDER BY updated_at ASC LIMIT ?",
                (since_updated_at, lim),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM thread_crawl_index ORDER BY updated_at DESC LIMIT ?",
                (lim,),
            ).fetchall()
        return [
            ThreadCrawlIndex(
                thread_id=str(r["thread_id"]),
                guild_id=str(r["guild_id"] or ""),
                channel_id=str(r["channel_id"] or ""),
                coverage_level=r["coverage_level"],
                last_seen_msg_id=str(r["last_seen_msg_id"] or ""),
                last_message_id_remote=str(r["last_message_id_remote"] or ""),
                op_count=int(r["op_count"] or 0),
                pin_count=int(r["pin_count"] or 0),
                bot_count=int(r["bot_count"] or 0),
                linked_count=int(r["linked_count"] or 0),
                other_skipped=int(r["other_skipped"] or 0),
                access_state=r["access_state"],
                protection_flags=json.loads(r["protection_flags_json"] or "[]"),
                last_event_code=str(r["last_event_code"] or ""),
                source_node=str(r["source_node"] or ""),
                updated_at=str(r["updated_at"] or ""),
            )
            for r in rows
        ]

    def enqueue_crawl_task(self, task: CrawlTaskRecord) -> bool:
        now = utc_now_iso()
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO crawl_tasks (
                    task_id, dedupe_key, task_kind, thread_id, channel_id, guild_id,
                    priority, status, attempts, run_after_ms, lease_owner, lease_until_ms,
                    last_error, payload_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task.task_id,
                    task.dedupe_key,
                    task.task_kind,
                    task.thread_id,
                    task.channel_id,
                    task.guild_id,
                    int(task.priority),
                    task.status,
                    int(task.attempts),
                    int(task.run_after_ms),
                    task.lease_owner,
                    int(task.lease_until_ms),
                    task.last_error,
                    json.dumps(task.payload, ensure_ascii=False),
                    task.created_at or now,
                    task.updated_at or now,
                ),
            )
            self._conn.execute("COMMIT")
            return cur.rowcount > 0
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def list_threads_updated_since(
        self,
        *,
        since_updated_at: str = "",
        limit: int = 200,
    ) -> list[ThreadRecord]:
        lim = max(1, min(1000, int(limit)))
        if since_updated_at:
            rows = self._conn.execute(
                "SELECT * FROM threads WHERE updated_at > ? ORDER BY updated_at ASC LIMIT ?",
                (since_updated_at, lim),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM threads ORDER BY updated_at DESC LIMIT ?",
                (lim,),
            ).fetchall()
        return [_row_to_thread(self._conn, r) for r in rows]

    def list_authors_by_ids(self, author_ids: Sequence[str]) -> list[AuthorRecord]:
        ids = sorted({str(x).strip() for x in author_ids if str(x).strip()})
        if not ids:
            return []
        ph = ",".join("?" for _ in ids)
        rows = self._conn.execute(f"SELECT * FROM authors WHERE author_id IN ({ph})", ids).fetchall()
        return [
            AuthorRecord(
                author_id=str(r["author_id"]),
                name=str(r["name"] or ""),
                global_name=r["global_name"],
                display_name=str(r["display_name"] or ""),
                avatar_url=r["avatar_url"],
                is_negative_cached=bool(r["is_negative_cached"]),
                fetched_at=str(r["fetched_at"] or ""),
                expires_at=r["expires_at"],
            )
            for r in rows
        ]

    def close(self) -> None:
        self._conn.close()
