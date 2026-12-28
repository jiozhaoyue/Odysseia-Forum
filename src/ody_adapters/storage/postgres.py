"""PostgreSQL StorageAdapter (psycopg v3, true multi-process concurrency, GIN tsvector)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

from ody_core.merge import merge_thread, record_missing_404
from ody_core.models import (
    AuthorRecord,
    ChannelRecord,
    DeltaBatch,
    IngestEnvelope,
    TagRecord,
    ThreadRecord,
    utc_now_iso,
)
from ody_core.ports import TokenizerAdapter

PG_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meta_counters (
    key TEXT PRIMARY KEY,
    value BIGINT NOT NULL
);
INSERT INTO meta_counters (key, value) VALUES ('change_seq', 0)
ON CONFLICT (key) DO NOTHING;

CREATE TABLE IF NOT EXISTS channels (
    channel_id TEXT PRIMARY KEY,
    guild_id TEXT NOT NULL DEFAULT '',
    name TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL DEFAULT 'forum',
    available_tags_json JSONB NOT NULL DEFAULT '[]'::jsonb,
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
    is_negative_cached BOOLEAN NOT NULL DEFAULT FALSE,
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
    is_archived BOOLEAN NOT NULL DEFAULT FALSE,
    reaction_count INTEGER NOT NULL DEFAULT 0,
    reply_count INTEGER NOT NULL DEFAULT 0,
    latest_update_at TEXT,
    latest_update_link TEXT,
    display_count BIGINT NOT NULL DEFAULT 0,
    collection_count INTEGER NOT NULL DEFAULT 0,
    thumbnail_urls_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    cover_key TEXT,
    cover_status TEXT NOT NULL DEFAULT 'none',
    source_url_expires_at TEXT,
    has_card BOOLEAN NOT NULL DEFAULT FALSE,
    card_meta_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_rebuild BOOLEAN NOT NULL DEFAULT FALSE,
    rebuild_status TEXT NOT NULL DEFAULT 'normal',
    title_tokens TEXT NOT NULL DEFAULT '',
    excerpt_tokens TEXT NOT NULL DEFAULT '',
    search_vec tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('simple', coalesce(title_tokens, '')), 'A') ||
        setweight(to_tsvector('simple', coalesce(excerpt_tokens, '')), 'B')
    ) STORED,
    primary_source TEXT NOT NULL DEFAULT '',
    field_provenance_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    content_hash TEXT NOT NULL DEFAULT '',
    change_seq BIGINT NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT '',
    is_deleted BOOLEAN NOT NULL DEFAULT FALSE,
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
CREATE INDEX IF NOT EXISTS idx_threads_search_vec ON threads USING GIN(search_vec);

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
    size_bytes BIGINT,
    source_url TEXT,
    local_rel_path TEXT,
    r2_key TEXT,
    sha256 TEXT
);
CREATE INDEX IF NOT EXISTS idx_attachments_thread ON attachments_meta(thread_id);

CREATE TABLE IF NOT EXISTS sync_state (
    target_name TEXT PRIMARY KEY,
    last_change_seq BIGINT NOT NULL DEFAULT 0,
    last_synced_at TEXT,
    rows_written_today INTEGER NOT NULL DEFAULT 0,
    quota_day_utc TEXT
);
"""


def _connect_pg(dsn: str) -> Any:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise RuntimeError(
            "postgres adapter requires optional dependency: pip install 'odysseia-indexer[postgres]'"
        ) from exc
    return psycopg.connect(dsn, row_factory=dict_row, autocommit=False)


def _decode_json(val: Any, default: Any) -> Any:
    if val is None:
        return default
    if isinstance(val, (dict, list)):
        return val
    return json.loads(val)


def _row_to_thread(cur: Any, row: dict[str, Any]) -> ThreadRecord:
    tid = str(row["thread_id"])
    cur.execute(
        "SELECT tag_id, tag_name FROM thread_tags WHERE thread_id = %s ORDER BY tag_name ASC, tag_id ASC",
        (tid,),
    )
    tags = [
        TagRecord(tag_id=str(r["tag_id"]), channel_id=str(row["channel_id"]), name=str(r["tag_name"]))
        for r in cur.fetchall()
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
        thumbnail_urls=_decode_json(row["thumbnail_urls_json"], []),
        cover_key=row["cover_key"],
        cover_status=row["cover_status"] or "none",
        source_url_expires_at=row["source_url_expires_at"],
        has_card=bool(row["has_card"]),
        card_meta=_decode_json(row["card_meta_json"], {}),
        is_rebuild=bool(row["is_rebuild"]),
        rebuild_status=row["rebuild_status"] or "normal",
        tags=tags,
        title_tokens=str(row["title_tokens"] or ""),
        excerpt_tokens=str(row["excerpt_tokens"] or ""),
        primary_source=str(row["primary_source"] or ""),
        field_provenance=_decode_json(row["field_provenance_json"], {}),
        content_hash=str(row["content_hash"] or ""),
        change_seq=int(row["change_seq"] or 0),
        updated_at=str(row["updated_at"] or ""),
        is_deleted=bool(row["is_deleted"]),
        missing_since=row["missing_since"],
        missing_count=int(row["missing_count"] or 0),
        next_recheck_at=row["next_recheck_at"],
    )


class PostgresStorageAdapter:
    name = "postgres"

    def __init__(self, dsn: str, *, connection: Any = None, read_only: bool = False) -> None:
        self.dsn = dsn
        self.read_only = read_only
        self._conn = connection if connection is not None else _connect_pg(dsn)

    def _next_seq(self, cur: Any) -> int:
        cur.execute(
            "UPDATE meta_counters SET value = value + 1 WHERE key = 'change_seq' RETURNING value"
        )
        return int(cur.fetchone()["value"])

    def migrate(self) -> None:
        if self.read_only:
            raise RuntimeError("Cannot migrate a read-only Postgres connection")
        with self._conn.cursor() as cur:
            cur.execute(PG_SCHEMA_SQL)
        self._conn.commit()

    def health(self) -> dict[str, Any]:
        counts: dict[str, int] = {}
        with self._conn.cursor() as cur:
            for tbl in ("channels", "authors", "threads", "attachments_meta"):
                cur.execute(f"SELECT COUNT(*) AS cnt FROM {tbl}")
                counts[tbl] = int(cur.fetchone()["cnt"])
            cur.execute("SELECT value FROM meta_counters WHERE key = 'change_seq'")
            seq_row = cur.fetchone()
            latest_seq = int(seq_row["value"]) if seq_row else 0
        return {
            "status": "ok",
            "adapter": self.name,
            "read_only": self.read_only,
            "latest_change_seq": latest_seq,
            "counts": counts,
        }

    def upsert_channel(self, channel: ChannelRecord) -> None:
        tags_json = json.dumps([t.model_dump() for t in channel.available_tags], ensure_ascii=False)
        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO channels (
                    channel_id, guild_id, name, kind, available_tags_json,
                    active_cursor, archive_before_ts, last_discovered_at, last_reconciled_at
                ) VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s, %s, %s)
                ON CONFLICT(channel_id) DO UPDATE SET
                    guild_id = CASE WHEN excluded.guild_id != '' THEN excluded.guild_id ELSE channels.guild_id END,
                    name = CASE WHEN excluded.name != '' THEN excluded.name ELSE channels.name END,
                    kind = excluded.kind,
                    available_tags_json = CASE WHEN excluded.available_tags_json != '[]'::jsonb THEN excluded.available_tags_json ELSE channels.available_tags_json END,
                    active_cursor = COALESCE(excluded.active_cursor, channels.active_cursor),
                    archive_before_ts = COALESCE(excluded.archive_before_ts, channels.archive_before_ts),
                    last_discovered_at = COALESCE(excluded.last_discovered_at, channels.last_discovered_at),
                    last_reconciled_at = COALESCE(excluded.last_reconciled_at, channels.last_reconciled_at)
                """,
                (
                    channel.channel_id,
                    channel.guild_id,
                    channel.name,
                    channel.kind,
                    tags_json,
                    channel.active_cursor,
                    channel.archive_before_ts,
                    channel.last_discovered_at,
                    channel.last_reconciled_at,
                ),
            )
            for tag in channel.available_tags:
                cur.execute(
                    """
                    INSERT INTO tags (tag_id, channel_id, name) VALUES (%s, %s, %s)
                    ON CONFLICT(tag_id) DO UPDATE SET name = excluded.name, channel_id = excluded.channel_id
                    """,
                    (tag.tag_id, tag.channel_id or channel.channel_id, tag.name),
                )
        self._conn.commit()

    def list_channels(self, guild_id: str | None = None) -> list[ChannelRecord]:
        with self._conn.cursor() as cur:
            if guild_id:
                cur.execute(
                    "SELECT * FROM channels WHERE guild_id = %s ORDER BY name ASC, channel_id ASC",
                    (guild_id,),
                )
            else:
                cur.execute("SELECT * FROM channels ORDER BY name ASC, channel_id ASC")
            rows = cur.fetchall()
        out: list[ChannelRecord] = []
        for r in rows:
            raw_tags = _decode_json(r["available_tags_json"], [])
            out.append(
                ChannelRecord(
                    channel_id=str(r["channel_id"]),
                    guild_id=str(r["guild_id"] or ""),
                    name=str(r["name"] or ""),
                    kind=str(r["kind"] or "forum"),
                    available_tags=[TagRecord.model_validate(t) for t in raw_tags],
                    active_cursor=r["active_cursor"],
                    archive_before_ts=r["archive_before_ts"],
                    last_discovered_at=r["last_discovered_at"],
                    last_reconciled_at=r["last_reconciled_at"],
                )
            )
        return out

    def get_author(self, author_id: str, now_iso: str | None = None) -> AuthorRecord | None:
        with self._conn.cursor() as cur:
            cur.execute("SELECT * FROM authors WHERE author_id = %s", (str(author_id),))
            row = cur.fetchone()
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
        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO authors (
                    author_id, name, global_name, display_name, avatar_url,
                    is_negative_cached, fetched_at, expires_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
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
                    author.is_negative_cached,
                    author.fetched_at,
                    author.expires_at,
                ),
            )
        self._conn.commit()

    def get_thread(self, thread_id: str) -> ThreadRecord | None:
        with self._conn.cursor() as cur:
            cur.execute("SELECT * FROM threads WHERE thread_id = %s", (str(thread_id),))
            row = cur.fetchone()
            if not row:
                return None
            return _row_to_thread(cur, row)

    def upsert_thread_envelope(
        self,
        envelope: IngestEnvelope,
        tokenizer: TokenizerAdapter | None = None,
    ) -> tuple[bool, int]:
        thread_id = str(envelope.payload["thread_id"])
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM threads WHERE thread_id = %s FOR UPDATE", (thread_id,)
                )
                row = cur.fetchone()
                existing = _row_to_thread(cur, row) if row else None

                title_src = str(envelope.payload.get("title") or (existing.title if existing else ""))
                excerpt_src = str(
                    envelope.payload.get("first_message_excerpt")
                    or (existing.first_message_excerpt if existing else "")
                )
                t_toks = tokenizer.tokenize(title_src) if tokenizer is not None else None
                e_toks = tokenizer.tokenize(excerpt_src) if tokenizer is not None else None

                merged, changed = merge_thread(
                    existing,
                    envelope,
                    title_tokens=t_toks,
                    excerpt_tokens=e_toks,
                )
                if not changed:
                    self._conn.commit()
                    return False, existing.change_seq if existing else 0

                seq = self._next_seq(cur)
                merged.change_seq = seq
                self._write_thread_row(cur, merged)
            self._conn.commit()
            return True, seq
        except Exception:
            self._conn.rollback()
            raise

    def _write_thread_row(self, cur: Any, record: ThreadRecord) -> None:
        cur.execute(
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
                %s, %s, %s, %s, %s,
                %s, %s,
                %s, %s, %s, %s,
                %s, %s, %s, %s,
                %s, %s,
                %s::jsonb, %s, %s, %s,
                %s, %s::jsonb, %s, %s,
                %s, %s,
                %s, %s::jsonb, %s, %s, %s,
                %s, %s, %s, %s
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
                record.is_archived,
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
                record.has_card,
                json.dumps(record.card_meta, ensure_ascii=False),
                record.is_rebuild,
                record.rebuild_status,
                record.title_tokens,
                record.excerpt_tokens,
                record.primary_source,
                json.dumps(record.field_provenance, ensure_ascii=False),
                record.content_hash,
                record.change_seq,
                record.updated_at,
                record.is_deleted,
                record.missing_since,
                record.missing_count,
                record.next_recheck_at,
            ),
        )
        cur.execute("DELETE FROM thread_tags WHERE thread_id = %s", (record.thread_id,))
        for tag in record.tags:
            cur.execute(
                """
                INSERT INTO tags (tag_id, channel_id, name) VALUES (%s, %s, %s)
                ON CONFLICT(tag_id) DO UPDATE SET name = excluded.name
                """,
                (tag.tag_id, tag.channel_id or record.channel_id, tag.name),
            )
            cur.execute(
                "INSERT INTO thread_tags (thread_id, tag_id, tag_name) VALUES (%s, %s, %s)",
                (record.thread_id, tag.tag_id, tag.name),
            )

    def upsert_attachments(self, attachments: Sequence[dict[str, Any]]) -> int:
        if not attachments:
            return 0
        with self._conn.cursor() as cur:
            for att in attachments:
                cur.execute(
                    """
                    INSERT INTO attachments_meta (
                        attachment_id, thread_id, filename, content_type, size_bytes,
                        source_url, local_rel_path, r2_key, sha256
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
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
        self._conn.commit()
        return len(attachments)

    def record_thread_missing(
        self,
        thread_id: str,
        *,
        soft_delete_threshold: int = 3,
        recheck_after_hours: int = 12,
        observed_at: str | None = None,
    ) -> bool:
        try:
            with self._conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM threads WHERE thread_id = %s FOR UPDATE", (str(thread_id),)
                )
                row = cur.fetchone()
                if not row:
                    self._conn.commit()
                    return False
                existing = _row_to_thread(cur, row)
                updated = record_missing_404(
                    existing,
                    soft_delete_threshold=soft_delete_threshold,
                    recheck_after_hours=recheck_after_hours,
                    observed_at=observed_at,
                )
                updated.change_seq = self._next_seq(cur)
                self._write_thread_row(cur, updated)
            self._conn.commit()
            return updated.is_deleted
        except Exception:
            self._conn.rollback()
            raise

    def list_tags(self, channel_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        with self._conn.cursor() as cur:
            if channel_id:
                cur.execute(
                    """
                    SELECT tt.tag_name AS name, COUNT(*) AS thread_count
                    FROM thread_tags tt
                    JOIN threads t ON t.thread_id = tt.thread_id
                    WHERE t.channel_id = %s AND t.is_deleted = FALSE
                    GROUP BY tt.tag_name
                    ORDER BY thread_count DESC, name ASC
                    LIMIT %s
                    """,
                    (str(channel_id), int(limit)),
                )
            else:
                cur.execute(
                    """
                    SELECT tt.tag_name AS name, COUNT(*) AS thread_count
                    FROM thread_tags tt
                    JOIN threads t ON t.thread_id = tt.thread_id
                    WHERE t.is_deleted = FALSE
                    GROUP BY tt.tag_name
                    ORDER BY thread_count DESC, name ASC
                    LIMIT %s
                    """,
                    (int(limit),),
                )
            return [dict(r) for r in cur.fetchall()]

    def export_delta(self, since_seq: int, limit: int = 500) -> DeltaBatch:
        with self._conn.cursor() as cur:
            cur.execute(
                """
                SELECT * FROM threads
                WHERE change_seq > %s
                ORDER BY change_seq ASC
                LIMIT %s
                """,
                (int(since_seq), int(limit)),
            )
            rows = cur.fetchall()
            envelopes: list[IngestEnvelope] = []
            to_seq = int(since_seq)
            for row in rows:
                rec = _row_to_thread(cur, row)
                to_seq = max(to_seq, rec.change_seq)
                payload = rec.model_dump()
                payload["tags"] = [t.model_dump() for t in rec.tags]
                envelopes.append(
                    IngestEnvelope(
                        source=rec.primary_source or "postgres_export",
                        observed_at=rec.updated_at or utc_now_iso(),
                        entity_type="thread",
                        payload=payload,
                    )
                )
        return DeltaBatch(from_seq=int(since_seq), to_seq=to_seq, envelopes=envelopes)

    def reindex_fts(self, tokenizer: TokenizerAdapter) -> int:
        with self._conn.cursor() as cur:
            cur.execute("SELECT thread_id, title, first_message_excerpt FROM threads")
            rows = cur.fetchall()
            for r in rows:
                t_tok = tokenizer.tokenize(str(r["title"] or ""))
                e_tok = tokenizer.tokenize(str(r["first_message_excerpt"] or ""))
                cur.execute(
                    "UPDATE threads SET title_tokens = %s, excerpt_tokens = %s WHERE thread_id = %s",
                    (t_tok, e_tok, str(r["thread_id"])),
                )
        self._conn.commit()
        return len(rows)

    def get_sync_state(self, target_name: str) -> dict[str, Any]:
        with self._conn.cursor() as cur:
            cur.execute("SELECT * FROM sync_state WHERE target_name = %s", (target_name,))
            row = cur.fetchone()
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
        cur_state = self.get_sync_state(target_name)
        prev_written = (
            int(cur_state["rows_written_today"] or 0) if cur_state["quota_day_utc"] == day else 0
        )
        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO sync_state (
                    target_name, last_change_seq, last_synced_at, rows_written_today, quota_day_utc
                ) VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT(target_name) DO UPDATE SET
                    last_change_seq = excluded.last_change_seq,
                    last_synced_at = excluded.last_synced_at,
                    rows_written_today = excluded.rows_written_today,
                    quota_day_utc = excluded.quota_day_utc
                """,
                (target_name, int(last_change_seq), now, prev_written + int(rows_written_delta), day),
            )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()
