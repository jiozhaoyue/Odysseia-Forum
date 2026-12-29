"""SQLite personal & community data store (booklists, collections, follows, preferences, banners).

Compatible with original Odysseia-Forum SQLModel schema and odysseia-backup-v2 JSON envelopes.
All Snowflake and entity IDs are stored and returned as strings to prevent JS precision loss.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from ody_core.models import utc_now_iso
from ody_core.personal import (
    BACKUP_FORMAT,
    COLLECTION_TYPE_BOOKLIST,
    COLLECTION_TYPE_THREAD,
    COMPATIBLE_FORMATS,
    BannerItemRecord,
    BooklistItemRecord,
    BooklistRecord,
    ThreadFollowRecord,
    UserCollectionRecord,
    UserSearchPreferencesRecord,
    UserUpdatePreferenceRecord,
    normalize_backup_payload,
)

PERSONAL_SQLITE_SCHEMA = """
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
CREATE INDEX IF NOT EXISTS idx_booklists_owner ON booklists(owner_id);
CREATE INDEX IF NOT EXISTS idx_booklists_public ON booklists(is_public);

CREATE TABLE IF NOT EXISTS booklist_items (
    item_id TEXT PRIMARY KEY,
    booklist_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    comment TEXT,
    display_order INTEGER NOT NULL DEFAULT 0,
    added_at TEXT NOT NULL,
    UNIQUE(booklist_id, thread_id)
);
CREATE INDEX IF NOT EXISTS idx_booklist_items_bl ON booklist_items(booklist_id);
CREATE INDEX IF NOT EXISTS idx_booklist_items_thread ON booklist_items(thread_id);

CREATE TABLE IF NOT EXISTS user_collections (
    user_id TEXT NOT NULL,
    target_type INTEGER NOT NULL,
    target_id TEXT NOT NULL,
    note TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (user_id, target_type, target_id)
);
CREATE INDEX IF NOT EXISTS idx_user_collections_user ON user_collections(user_id, target_type);

CREATE TABLE IF NOT EXISTS thread_follows (
    user_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    followed_at TEXT NOT NULL,
    last_viewed_at TEXT,
    PRIMARY KEY (user_id, thread_id)
);
CREATE INDEX IF NOT EXISTS idx_thread_follows_user ON thread_follows(user_id);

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
CREATE INDEX IF NOT EXISTS idx_banner_scope ON banner_items(target_scope, status);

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


def _open_rw(db_path: Path, busy_timeout_ms: int = 10000) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(db_path),
        timeout=busy_timeout_ms / 1000.0,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _row_to_booklist(row: sqlite3.Row, *, collected: bool = False) -> dict[str, Any]:
    return {
        "id": str(row["booklist_id"]),
        "booklist_id": str(row["booklist_id"]),
        "owner_id": str(row["owner_id"]),
        "title": str(row["title"]),
        "description": row["description"],
        "cover_image_url": row["cover_image_url"],
        "is_public": bool(row["is_public"]),
        "display_type": int(row["display_type"] or 1),
        "item_count": int(row["item_count"] or 0),
        "collection_count": int(row["collection_count"] or 0),
        "view_count": int(row["view_count"] or 0),
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
        "collected_flag": collected,
    }


def _row_to_prefs(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "user_id": str(row["user_id"]),
        "guild_id": str(row["guild_id"]),
        "preferred_channels": json.loads(row["preferred_channels_json"] or "[]"),
        "include_authors": json.loads(row["include_authors_json"] or "[]"),
        "exclude_authors": json.loads(row["exclude_authors_json"] or "[]"),
        "created_after": row["created_after"],
        "created_before": row["created_before"],
        "active_after": row["active_after"],
        "active_before": row["active_before"],
        "include_tags": json.loads(row["include_tags_json"] or "[]"),
        "exclude_tags": json.loads(row["exclude_tags_json"] or "[]"),
        "include_keywords": str(row["include_keywords"] or ""),
        "exclude_keywords": str(row["exclude_keywords"] or ""),
        "exclude_keyword_exemption_markers": json.loads(row["exclude_keyword_exemption_markers_json"] or '["禁","🈲"]'),
        "preview_image_mode": str(row["preview_image_mode"] or "thumbnail"),
        "results_per_page": int(row["results_per_page"] or 20),
        "sort_method": str(row["sort_method"] or "comprehensive"),
        "custom_base_sort": str(row["custom_base_sort"] or "comprehensive"),
    }


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


class SqlitePersonalStore:
    """Manages personal & community records alongside canonical thread storage."""

    def __init__(self, db_path: str | Path, *, busy_timeout_ms: int = 10000) -> None:
        self.db_path = Path(db_path).expanduser().resolve()
        self._conn = _open_rw(self.db_path, busy_timeout_ms=busy_timeout_ms)
        self.ensure_schema()

    def ensure_schema(self) -> None:
        self._conn.executescript(PERSONAL_SQLITE_SCHEMA)
        cols = {
            str(r[1]) for r in self._conn.execute("PRAGMA table_info(sync_config)").fetchall()
        }
        if "settings_json" not in cols:
            self._conn.execute(
                "ALTER TABLE sync_config ADD COLUMN settings_json TEXT NOT NULL DEFAULT '{}'"
            )

    def get_sync_config(self, *, defaults: dict[str, Any] | None = None, token_configured: bool = False) -> dict[str, Any]:
        self._conn.execute("INSERT OR IGNORE INTO sync_config (id) VALUES (1)")
        row = self._conn.execute("SELECT * FROM sync_config WHERE id = 1").fetchone()
        base_settings = dict((defaults or {}).get("settings") or {})
        raw_settings = json.loads(row["settings_json"] or "{}") if row and row["settings_json"] else {}
        if isinstance(raw_settings, dict):
            base_settings.update(raw_settings)
        min_m = max(1, min(10080, int(row["min_interval_minutes"] if row else (defaults or {}).get("min_interval_minutes", 180))))
        max_m = max(min_m, min(10080, int(row["max_interval_minutes"] if row else (defaults or {}).get("max_interval_minutes", 420))))
        return {
            "enabled": bool(row["enabled"]) if row else True,
            "auth_prefix": str(row["auth_prefix"] or "").strip() if row else str((defaults or {}).get("auth_prefix", "")),
            "guild_ids": json.loads(row["guild_ids_json"] or "[]") if row else list((defaults or {}).get("guild_ids") or []),
            "channel_ids": json.loads(row["channel_ids_json"] or "[]") if row else list((defaults or {}).get("channel_ids") or []),
            "min_interval_minutes": min_m,
            "max_interval_minutes": max_m,
            "channels_per_run": max(1, min(50, int(row["channels_per_run"] if row else 2))),
            "threads_per_channel": max(1, min(100, int(row["threads_per_channel"] if row else 25))),
            "include_active_threads": bool(row["include_active_threads"]) if row else True,
            "backfill_archived": bool(row["backfill_archived"]) if row else True,
            "sync_images": bool(row["sync_images"]) if row else False,
            "next_run_after_ms": int(row["next_run_after_ms"] or 0) if row else 0,
            "last_run_at": row["last_run_at"] if row else None,
            "last_result": json.loads(row["last_result_json"] or "{}") if row else {},
            "settings": base_settings,
            "token_configured": token_configured,
        }

    def save_sync_config(
        self,
        patch: dict[str, Any],
        *,
        defaults: dict[str, Any] | None = None,
        token_configured: bool = False,
    ) -> dict[str, Any]:
        cur = self.get_sync_config(defaults=defaults, token_configured=token_configured)
        min_m = max(1, min(10080, int(patch.get("min_interval_minutes", cur["min_interval_minutes"]))))
        max_m = max(min_m, min(10080, int(patch.get("max_interval_minutes", cur["max_interval_minutes"]))))
        merged_settings = dict(cur["settings"])
        if isinstance(patch.get("settings"), dict):
            merged_settings.update(patch["settings"])
        guild_ids = [str(x).strip() for x in patch["guild_ids"] if str(x).strip()] if isinstance(patch.get("guild_ids"), list) else cur["guild_ids"]
        channel_ids = [str(x).strip() for x in patch["channel_ids"] if str(x).strip()] if isinstance(patch.get("channel_ids"), list) else cur["channel_ids"]
        next_after = 0 if patch.get("reset_timer") else cur["next_run_after_ms"]
        self._conn.execute(
            """
            UPDATE sync_config SET
                enabled=?, auth_prefix=?, guild_ids_json=?, channel_ids_json=?,
                min_interval_minutes=?, max_interval_minutes=?, channels_per_run=?,
                threads_per_channel=?, include_active_threads=?, backfill_archived=?,
                sync_images=?, next_run_after_ms=?, settings_json=?, updated_at=?
            WHERE id = 1
            """,
            (
                int(bool(patch.get("enabled", cur["enabled"]))),
                str(patch.get("auth_prefix", cur["auth_prefix"])).strip(),
                json.dumps(guild_ids, ensure_ascii=False),
                json.dumps(channel_ids, ensure_ascii=False),
                min_m,
                max_m,
                max(1, min(50, int(patch.get("channels_per_run", cur["channels_per_run"])))),
                max(1, min(100, int(patch.get("threads_per_channel", cur["threads_per_channel"])))),
                int(bool(patch.get("include_active_threads", cur["include_active_threads"]))),
                int(bool(patch.get("backfill_archived", cur["backfill_archived"]))),
                int(bool(patch.get("sync_images", cur["sync_images"]))),
                next_after,
                json.dumps(merged_settings, ensure_ascii=False),
                utc_now_iso(),
            ),
        )
        return self.get_sync_config(defaults=defaults, token_configured=token_configured)

    def _recalc_booklist_count(self, booklist_id: str) -> None:
        cnt = self._conn.execute(
            "SELECT COUNT(*) FROM booklist_items WHERE booklist_id = ?", (booklist_id,)
        ).fetchone()[0]
        self._conn.execute(
            "UPDATE booklists SET item_count = ?, updated_at = ? WHERE booklist_id = ?",
            (int(cnt), utc_now_iso(), booklist_id),
        )

    def _recalc_booklist_collections(self, booklist_id: str) -> None:
        cnt = self._conn.execute(
            "SELECT COUNT(*) FROM user_collections WHERE target_type = ? AND target_id = ?",
            (COLLECTION_TYPE_BOOKLIST, booklist_id),
        ).fetchone()[0]
        self._conn.execute(
            "UPDATE booklists SET collection_count = ? WHERE booklist_id = ?",
            (int(cnt), booklist_id),
        )

    # --- Booklists ---
    def create_booklist(
        self,
        *,
        owner_id: str,
        title: str,
        description: str | None = None,
        cover_image_url: str | None = None,
        is_public: bool = False,
        display_type: int = 1,
        booklist_id: str | None = None,
    ) -> dict[str, Any]:
        now = utc_now_iso()
        bid = str(booklist_id or f"bl-{uuid.uuid4().hex[:12]}")
        self._conn.execute(
            """
            INSERT INTO booklists (
                booklist_id, owner_id, title, description, cover_image_url,
                is_public, display_type, item_count, collection_count, view_count,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, 0, 0, ?, ?)
            """,
            (bid, str(owner_id), title.strip(), description, cover_image_url, int(bool(is_public)), int(display_type), now, now),
        )
        return self.get_booklist(bid, user_id=owner_id, increment_view=False) or {}

    def list_booklists(
        self,
        *,
        user_id: str,
        only_public: bool = False,
        only_mine: bool = False,
        search_by_collect: bool = False,
        keywords: str | None = None,
        included_thread_id: str | None = None,
        sort_method: int = 4,
        sort_order: str = "desc",
        limit: int = 50,
        offset: int = 0,
    ) -> dict[str, Any]:
        where: list[str] = []
        params: list[Any] = []
        if only_public:
            where.append("b.is_public = 1")
        if only_mine:
            where.append("b.owner_id = ?")
            params.append(str(user_id))
        if search_by_collect:
            where.append(
                "EXISTS (SELECT 1 FROM user_collections c WHERE c.user_id = ? AND c.target_type = ? AND c.target_id = b.booklist_id)"
            )
            params.extend([str(user_id), COLLECTION_TYPE_BOOKLIST])
        if keywords:
            like = f"%{keywords.strip()}%"
            where.append("(b.title LIKE ? OR COALESCE(b.description,'') LIKE ?)")
            params.extend([like, like])
        if included_thread_id:
            where.append("EXISTS (SELECT 1 FROM booklist_items bi WHERE bi.booklist_id = b.booklist_id AND bi.thread_id = ?)")
            params.append(str(included_thread_id))

        where_sql = f"WHERE {' AND '.join(where)}" if where else ""
        total = int(
            self._conn.execute(f"SELECT COUNT(*) FROM booklists b {where_sql}", params).fetchone()[0]
        )
        sort_map = {
            1: "b.item_count",
            2: "b.view_count",
            3: "b.collection_count",
            4: "b.created_at",
            5: "b.updated_at",
        }
        col = sort_map.get(int(sort_method), "b.updated_at")
        direction = "ASC" if sort_order.lower() == "asc" else "DESC"
        rows = self._conn.execute(
            f"SELECT b.* FROM booklists b {where_sql} ORDER BY {col} {direction}, b.booklist_id DESC LIMIT ? OFFSET ?",
            [*params, max(1, min(100, int(limit))), max(0, int(offset))],
        ).fetchall()
        collected_ids = {
            str(r[0])
            for r in self._conn.execute(
                "SELECT target_id FROM user_collections WHERE user_id = ? AND target_type = ?",
                (str(user_id), COLLECTION_TYPE_BOOKLIST),
            )
        }
        items = [_row_to_booklist(r, collected=str(r["booklist_id"]) in collected_ids) for r in rows]
        return {"total": total, "limit": limit, "offset": offset, "items": items}

    def get_booklist(self, booklist_id: str, *, user_id: str, increment_view: bool = False) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM booklists WHERE booklist_id = ?", (str(booklist_id),)).fetchone()
        if not row:
            return None
        if not bool(row["is_public"]) and str(row["owner_id"]) != str(user_id):
            return None
        if increment_view:
            self._conn.execute("UPDATE booklists SET view_count = view_count + 1 WHERE booklist_id = ?", (str(booklist_id),))
            row = self._conn.execute("SELECT * FROM booklists WHERE booklist_id = ?", (str(booklist_id),)).fetchone()
        col_row = self._conn.execute(
            "SELECT 1 FROM user_collections WHERE user_id = ? AND target_type = ? AND target_id = ?",
            (str(user_id), COLLECTION_TYPE_BOOKLIST, str(booklist_id)),
        ).fetchone()
        return _row_to_booklist(row, collected=col_row is not None)

    def update_booklist(self, booklist_id: str, *, owner_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM booklists WHERE booklist_id = ?", (str(booklist_id),)).fetchone()
        if not row or str(row["owner_id"]) != str(owner_id):
            return None
        allowed = {"title", "description", "cover_image_url", "is_public", "display_type"}
        sets = ["updated_at = ?"]
        params: list[Any] = [utc_now_iso()]
        for k, v in updates.items():
            if k not in allowed:
                continue
            if k == "is_public":
                v = int(bool(v))
            sets.append(f"{k} = ?")
            params.append(v)
        params.append(str(booklist_id))
        self._conn.execute(f"UPDATE booklists SET {', '.join(sets)} WHERE booklist_id = ?", params)
        return self.get_booklist(booklist_id, user_id=owner_id)

    def delete_booklist(self, booklist_id: str, *, owner_id: str) -> bool:
        row = self._conn.execute("SELECT owner_id FROM booklists WHERE booklist_id = ?", (str(booklist_id),)).fetchone()
        if not row or str(row["owner_id"]) != str(owner_id):
            return False
        self._conn.execute("DELETE FROM booklist_items WHERE booklist_id = ?", (str(booklist_id),))
        self._conn.execute(
            "DELETE FROM user_collections WHERE target_type = ? AND target_id = ?",
            (COLLECTION_TYPE_BOOKLIST, str(booklist_id)),
        )
        self._conn.execute("DELETE FROM booklists WHERE booklist_id = ?", (str(booklist_id),))
        return True

    def add_booklist_items(self, booklist_id: str, *, owner_id: str, items: list[dict[str, Any]]) -> dict[str, int] | None:
        row = self._conn.execute("SELECT owner_id FROM booklists WHERE booklist_id = ?", (str(booklist_id),)).fetchone()
        if not row or str(row["owner_id"]) != str(owner_id):
            return None
        now = utc_now_iso()
        added = 0
        updated = 0
        for idx, item in enumerate(items):
            tid = str(item.get("thread_id") or "").strip()
            if not tid:
                continue
            existing = self._conn.execute(
                "SELECT item_id FROM booklist_items WHERE booklist_id = ? AND thread_id = ?",
                (str(booklist_id), tid),
            ).fetchone()
            if existing:
                self._conn.execute(
                    "UPDATE booklist_items SET comment = COALESCE(?, comment), display_order = COALESCE(?, display_order) WHERE item_id = ?",
                    (item.get("comment"), item.get("display_order"), str(existing["item_id"])),
                )
                updated += 1
            else:
                iid = str(item.get("item_id") or f"bi-{uuid.uuid4().hex[:12]}")
                self._conn.execute(
                    "INSERT INTO booklist_items (item_id, booklist_id, thread_id, comment, display_order, added_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (iid, str(booklist_id), tid, item.get("comment"), int(item.get("display_order") or idx), now),
                )
                added += 1
        self._recalc_booklist_count(str(booklist_id))
        return {"added": added, "updated": updated}

    def remove_booklist_items(self, booklist_id: str, *, owner_id: str, thread_ids: list[str]) -> int | None:
        row = self._conn.execute("SELECT owner_id FROM booklists WHERE booklist_id = ?", (str(booklist_id),)).fetchone()
        if not row or str(row["owner_id"]) != str(owner_id):
            return None
        removed = 0
        for tid in thread_ids:
            cur = self._conn.execute(
                "DELETE FROM booklist_items WHERE booklist_id = ? AND thread_id = ?",
                (str(booklist_id), str(tid)),
            )
            removed += cur.rowcount
        self._recalc_booklist_count(str(booklist_id))
        return removed

    def update_booklist_item(self, item_id: str, *, owner_id: str, comment: str | None = None, display_order: int | None = None) -> dict[str, Any] | None:
        row = self._conn.execute(
            """
            SELECT bi.*, b.owner_id FROM booklist_items bi
            JOIN booklists b ON b.booklist_id = bi.booklist_id
            WHERE bi.item_id = ?
            """,
            (str(item_id),),
        ).fetchone()
        if not row or str(row["owner_id"]) != str(owner_id):
            return None
        sets: list[str] = []
        params: list[Any] = []
        if comment is not None:
            sets.append("comment = ?")
            params.append(comment)
        if display_order is not None:
            sets.append("display_order = ?")
            params.append(int(display_order))
        if sets:
            params.append(str(item_id))
            self._conn.execute(f"UPDATE booklist_items SET {', '.join(sets)} WHERE item_id = ?", params)
            self._conn.execute("UPDATE booklists SET updated_at = ? WHERE booklist_id = ?", (utc_now_iso(), str(row["booklist_id"])))
        updated = self._conn.execute("SELECT * FROM booklist_items WHERE item_id = ?", (str(item_id),)).fetchone()
        return dict(updated) if updated else None

    def get_booklist_items(self, booklist_id: str, *, user_id: str, limit: int = 50, offset: int = 0) -> dict[str, Any] | None:
        bl = self.get_booklist(booklist_id, user_id=user_id)
        if not bl:
            return None
        total = int(self._conn.execute("SELECT COUNT(*) FROM booklist_items WHERE booklist_id = ?", (str(booklist_id),)).fetchone()[0])
        order_sql = "bi.display_order ASC, bi.added_at DESC" if int(bl["display_type"]) == 2 else "bi.added_at DESC"
        has_threads = _table_exists(self._conn, "threads")
        if has_threads:
            rows = self._conn.execute(
                f"""
                SELECT bi.*, t.channel_id, t.title, t.created_at, t.last_active_at,
                       t.reaction_count, t.reply_count, t.thumbnail_urls_json, t.first_message_excerpt,
                       a.author_id, a.name AS a_name, a.global_name AS a_global_name,
                       a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
                FROM booklist_items bi
                LEFT JOIN threads t ON t.thread_id = bi.thread_id
                LEFT JOIN authors a ON a.author_id = t.author_id
                WHERE bi.booklist_id = ?
                ORDER BY {order_sql}
                LIMIT ? OFFSET ?
                """,
                (str(booklist_id), max(1, min(100, int(limit))), max(0, int(offset))),
            ).fetchall()
        else:
            rows = self._conn.execute(
                f"SELECT * FROM booklist_items bi WHERE bi.booklist_id = ? ORDER BY {order_sql} LIMIT ? OFFSET ?",
                (str(booklist_id), max(1, min(100, int(limit))), max(0, int(offset))),
            ).fetchall()
        collected_threads = {
            str(r[0])
            for r in self._conn.execute(
                "SELECT target_id FROM user_collections WHERE user_id = ? AND target_type = ?",
                (str(user_id), COLLECTION_TYPE_THREAD),
            )
        }
        items: list[dict[str, Any]] = []
        for r in rows:
            rd = dict(r)
            tid = str(rd["thread_id"])
            thumbs = json.loads(rd.get("thumbnail_urls_json") or "[]") if has_threads else []
            items.append(
                {
                    "booklist_item_id": str(rd["item_id"]),
                    "item_id": str(rd["item_id"]),
                    "booklist_id": str(rd["booklist_id"]),
                    "thread_id": tid,
                    "channel_id": str(rd.get("channel_id") or ""),
                    "title": str(rd.get("title") or f"帖子 {tid}"),
                    "author": {
                        "author_id": str(rd.get("author_id") or ""),
                        "name": str(rd.get("a_name") or ""),
                        "global_name": rd.get("a_global_name"),
                        "display_name": str(rd.get("a_display_name") or ""),
                        "avatar_url": rd.get("a_avatar_url"),
                    }
                    if has_threads and rd.get("author_id")
                    else None,
                    "created_at": rd.get("created_at"),
                    "last_active_at": rd.get("last_active_at"),
                    "reaction_count": int(rd.get("reaction_count") or 0),
                    "reply_count": int(rd.get("reply_count") or 0),
                    "thumbnail_urls": thumbs,
                    "first_message_excerpt": str(rd.get("first_message_excerpt") or ""),
                    "comment": rd.get("comment"),
                    "display_order": int(rd.get("display_order") or 0),
                    "added_at": str(rd["added_at"]),
                    "collected_flag": tid in collected_threads,
                }
            )
        return {"total": total, "limit": limit, "offset": offset, "items": items, "booklist": bl}

    # --- Collections ---
    def list_collections(self, *, user_id: str, target_type: int | None = None) -> list[dict[str, Any]]:
        where = ["c.user_id = ?"]
        params: list[Any] = [str(user_id)]
        if target_type in (COLLECTION_TYPE_THREAD, COLLECTION_TYPE_BOOKLIST):
            where.append("c.target_type = ?")
            params.append(int(target_type))
        rows = self._conn.execute(
            f"SELECT * FROM user_collections c WHERE {' AND '.join(where)} ORDER BY c.created_at DESC",
            params,
        ).fetchall()
        has_threads = _table_exists(self._conn, "threads")
        out: list[dict[str, Any]] = []
        for r in rows:
            item: dict[str, Any] = {
                "user_id": str(r["user_id"]),
                "target_type": int(r["target_type"]),
                "target_id": str(r["target_id"]),
                "note": r["note"],
                "created_at": str(r["created_at"]),
            }
            if int(r["target_type"]) == COLLECTION_TYPE_THREAD and has_threads:
                trow = self._conn.execute(
                    "SELECT thread_id, channel_id, guild_id, title, reaction_count, reply_count, created_at, last_active_at, first_message_excerpt, thumbnail_urls_json FROM threads WHERE thread_id = ?",
                    (str(r["target_id"]),),
                ).fetchone()
                if trow:
                    item["thread"] = {
                        "thread_id": str(trow["thread_id"]),
                        "channel_id": str(trow["channel_id"] or ""),
                        "guild_id": str(trow["guild_id"] or ""),
                        "title": str(trow["title"] or ""),
                        "reaction_count": int(trow["reaction_count"] or 0),
                        "reply_count": int(trow["reply_count"] or 0),
                        "created_at": trow["created_at"],
                        "last_active_at": trow["last_active_at"],
                        "first_message_excerpt": str(trow["first_message_excerpt"] or ""),
                        "thumbnail_urls": json.loads(trow["thumbnail_urls_json"] or "[]"),
                    }
            elif int(r["target_type"]) == COLLECTION_TYPE_BOOKLIST:
                brow = self._conn.execute("SELECT * FROM booklists WHERE booklist_id = ?", (str(r["target_id"]),)).fetchone()
                if brow:
                    item["booklist"] = _row_to_booklist(brow, collected=True)
            out.append(item)
        return out

    def upsert_collection(self, *, user_id: str, target_type: int, target_id: str, note: str | None = None) -> dict[str, Any]:
        ttype = COLLECTION_TYPE_BOOKLIST if int(target_type) == COLLECTION_TYPE_BOOKLIST else COLLECTION_TYPE_THREAD
        now = utc_now_iso()
        self._conn.execute(
            """
            INSERT INTO user_collections (user_id, target_type, target_id, note, created_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id, target_type, target_id) DO UPDATE SET note = excluded.note
            """,
            (str(user_id), ttype, str(target_id), note, now),
        )
        if ttype == COLLECTION_TYPE_BOOKLIST:
            self._recalc_booklist_collections(str(target_id))
        return {"user_id": str(user_id), "target_type": ttype, "target_id": str(target_id), "note": note, "created_at": now}

    def remove_collection(self, *, user_id: str, target_type: int, target_id: str) -> bool:
        ttype = COLLECTION_TYPE_BOOKLIST if int(target_type) == COLLECTION_TYPE_BOOKLIST else COLLECTION_TYPE_THREAD
        cur = self._conn.execute(
            "DELETE FROM user_collections WHERE user_id = ? AND target_type = ? AND target_id = ?",
            (str(user_id), ttype, str(target_id)),
        )
        if ttype == COLLECTION_TYPE_BOOKLIST:
            self._recalc_booklist_collections(str(target_id))
        return cur.rowcount > 0

    # --- Follows ---
    def list_follows(self, *, user_id: str, limit: int = 1000, offset: int = 0) -> dict[str, Any]:
        total = int(self._conn.execute("SELECT COUNT(*) FROM thread_follows WHERE user_id = ?", (str(user_id),)).fetchone()[0])
        has_threads = _table_exists(self._conn, "threads")
        if has_threads:
            rows = self._conn.execute(
                """
                SELECT f.followed_at, f.last_viewed_at, f.thread_id,
                       t.guild_id, t.channel_id, t.title, t.created_at, t.last_active_at,
                       t.latest_update_at, t.latest_update_link, t.reaction_count, t.reply_count,
                       t.first_message_excerpt, t.thumbnail_urls_json,
                       a.author_id, a.name AS a_name, a.global_name AS a_global_name,
                       a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
                FROM thread_follows f
                LEFT JOIN threads t ON t.thread_id = f.thread_id
                LEFT JOIN authors a ON a.author_id = t.author_id
                WHERE f.user_id = ?
                ORDER BY COALESCE(t.latest_update_at, t.last_active_at, f.followed_at) DESC
                LIMIT ? OFFSET ?
                """,
                (str(user_id), max(1, min(10000, int(limit))), max(0, int(offset))),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT followed_at, last_viewed_at, thread_id FROM thread_follows WHERE user_id = ? ORDER BY followed_at DESC LIMIT ? OFFSET ?",
                (str(user_id), max(1, min(10000, int(limit))), max(0, int(offset))),
            ).fetchall()
        threads: list[dict[str, Any]] = []
        for r in rows:
            rd = dict(r)
            tid = str(rd["thread_id"])
            latest = rd.get("latest_update_at") or rd.get("last_active_at")
            last_viewed = rd.get("last_viewed_at")
            has_update = bool(latest and last_viewed and str(latest) > str(last_viewed))
            tags: list[str] = []
            if has_threads and _table_exists(self._conn, "thread_tags"):
                tags = [str(tr[0]) for tr in self._conn.execute("SELECT tag_name FROM thread_tags WHERE thread_id = ? ORDER BY tag_name ASC", (tid,))]
            threads.append(
                {
                    "thread_id": tid,
                    "guild_id": str(rd.get("guild_id") or ""),
                    "channel_id": str(rd.get("channel_id") or ""),
                    "title": str(rd.get("title") or f"帖子 {tid}"),
                    "author": {
                        "author_id": str(rd.get("author_id") or ""),
                        "name": str(rd.get("a_name") or ""),
                        "global_name": rd.get("a_global_name"),
                        "display_name": str(rd.get("a_display_name") or ""),
                        "avatar_url": rd.get("a_avatar_url"),
                    }
                    if rd.get("author_id")
                    else None,
                    "created_at": rd.get("created_at"),
                    "last_active_at": rd.get("last_active_at"),
                    "latest_update_at": rd.get("latest_update_at"),
                    "latest_update_link": rd.get("latest_update_link"),
                    "reaction_count": int(rd.get("reaction_count") or 0),
                    "reply_count": int(rd.get("reply_count") or 0),
                    "first_message_excerpt": str(rd.get("first_message_excerpt") or ""),
                    "thumbnail_urls": json.loads(rd.get("thumbnail_urls_json") or "[]") if has_threads else [],
                    "tags": tags,
                    "followed_at": str(rd["followed_at"]),
                    "last_viewed_at": last_viewed,
                    "has_update": has_update,
                }
            )
        return {"total": total, "threads": threads}

    def unread_follow_count(self, *, user_id: str) -> int:
        if not _table_exists(self._conn, "threads"):
            return 0
        row = self._conn.execute(
            """
            SELECT COUNT(*) FROM thread_follows f
            JOIN threads t ON t.thread_id = f.thread_id
            WHERE f.user_id = ?
              AND f.last_viewed_at IS NOT NULL
              AND COALESCE(t.latest_update_at, t.last_active_at, '') > f.last_viewed_at
            """,
            (str(user_id),),
        ).fetchone()
        return int(row[0] if row else 0)

    def add_follow(self, *, user_id: str, thread_id: str) -> dict[str, Any]:
        now = utc_now_iso()
        self._conn.execute(
            """
            INSERT INTO thread_follows (user_id, thread_id, followed_at, last_viewed_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, thread_id) DO NOTHING
            """,
            (str(user_id), str(thread_id), now, now),
        )
        return {"user_id": str(user_id), "thread_id": str(thread_id), "followed_at": now, "last_viewed_at": now}

    def remove_follow(self, *, user_id: str, thread_id: str) -> bool:
        cur = self._conn.execute(
            "DELETE FROM thread_follows WHERE user_id = ? AND thread_id = ?",
            (str(user_id), str(thread_id)),
        )
        return cur.rowcount > 0

    def mark_follows_viewed(self, *, user_id: str) -> int:
        now = utc_now_iso()
        cur = self._conn.execute(
            "UPDATE thread_follows SET last_viewed_at = ? WHERE user_id = ?",
            (now, str(user_id)),
        )
        return cur.rowcount

    # --- Preferences ---
    def get_preferences(self, *, user_id: str, guild_id: str = "0") -> dict[str, Any]:
        row = self._conn.execute(
            "SELECT * FROM user_search_preferences WHERE user_id = ? AND guild_id = ?",
            (str(user_id), str(guild_id)),
        ).fetchone()
        if not row:
            return UserSearchPreferencesRecord(user_id=str(user_id), guild_id=str(guild_id)).model_dump()
        return _row_to_prefs(row)

    def save_preferences(self, *, user_id: str, guild_id: str = "0", data: dict[str, Any]) -> dict[str, Any]:
        current = self.get_preferences(user_id=user_id, guild_id=guild_id)
        merged = {**current, **data, "user_id": str(user_id), "guild_id": str(guild_id)}
        rec = UserSearchPreferencesRecord.model_validate(merged)
        self._conn.execute(
            """
            INSERT INTO user_search_preferences (
                user_id, guild_id, preferred_channels_json, include_authors_json, exclude_authors_json,
                created_after, created_before, active_after, active_before,
                include_tags_json, exclude_tags_json, include_keywords, exclude_keywords,
                exclude_keyword_exemption_markers_json, preview_image_mode, results_per_page,
                sort_method, custom_base_sort
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, guild_id) DO UPDATE SET
                preferred_channels_json = excluded.preferred_channels_json,
                include_authors_json = excluded.include_authors_json,
                exclude_authors_json = excluded.exclude_authors_json,
                created_after = excluded.created_after,
                created_before = excluded.created_before,
                active_after = excluded.active_after,
                active_before = excluded.active_before,
                include_tags_json = excluded.include_tags_json,
                exclude_tags_json = excluded.exclude_tags_json,
                include_keywords = excluded.include_keywords,
                exclude_keywords = excluded.exclude_keywords,
                exclude_keyword_exemption_markers_json = excluded.exclude_keyword_exemption_markers_json,
                preview_image_mode = excluded.preview_image_mode,
                results_per_page = excluded.results_per_page,
                sort_method = excluded.sort_method,
                custom_base_sort = excluded.custom_base_sort
            """,
            (
                rec.user_id,
                rec.guild_id,
                json.dumps(rec.preferred_channels, ensure_ascii=False),
                json.dumps(rec.include_authors, ensure_ascii=False),
                json.dumps(rec.exclude_authors, ensure_ascii=False),
                rec.created_after,
                rec.created_before,
                rec.active_after,
                rec.active_before,
                json.dumps(rec.include_tags, ensure_ascii=False),
                json.dumps(rec.exclude_tags, ensure_ascii=False),
                rec.include_keywords,
                rec.exclude_keywords,
                json.dumps(rec.exclude_keyword_exemption_markers, ensure_ascii=False),
                rec.preview_image_mode,
                rec.results_per_page,
                rec.sort_method,
                rec.custom_base_sort,
            ),
        )
        return rec.model_dump()

    def list_update_preferences(self, *, user_id: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM user_update_preferences WHERE user_id = ? ORDER BY thread_id ASC",
            (str(user_id),),
        ).fetchall()
        return [
            {
                "user_id": str(r["user_id"]),
                "thread_id": str(r["thread_id"]),
                "auto_sync": bool(r["auto_sync"]),
                "no_remind": bool(r["no_remind"]),
            }
            for r in rows
        ]

    def save_update_preference(self, *, user_id: str, thread_id: str, auto_sync: bool, no_remind: bool) -> dict[str, Any]:
        rec = UserUpdatePreferenceRecord(
            user_id=str(user_id),
            thread_id=str(thread_id),
            auto_sync=bool(auto_sync),
            no_remind=bool(no_remind),
        )
        self._conn.execute(
            """
            INSERT INTO user_update_preferences (user_id, thread_id, auto_sync, no_remind)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, thread_id) DO UPDATE SET
                auto_sync = excluded.auto_sync,
                no_remind = excluded.no_remind
            """,
            (rec.user_id, rec.thread_id, int(rec.auto_sync), int(rec.no_remind)),
        )
        return rec.model_dump()

    # --- Banners ---
    def list_banners(self, *, scope: str | None = None) -> list[dict[str, Any]]:
        if scope and scope != "global":
            rows = self._conn.execute(
                "SELECT * FROM banner_items WHERE status = 'approved' AND (target_scope = 'global' OR target_scope = ?) ORDER BY display_order ASC, created_at DESC",
                (str(scope),),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM banner_items WHERE status = 'approved' ORDER BY display_order ASC, created_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def add_banner(self, *, thread_id: str, cover_image_url: str, target_scope: str, applicant_id: str, title: str = "", status: str = "pending") -> dict[str, Any]:
        bid = f"bn-{uuid.uuid4().hex[:12]}"
        now = utc_now_iso()
        self._conn.execute(
            """
            INSERT INTO banner_items (banner_id, thread_id, title, cover_image_url, target_scope, applicant_id, status, display_order, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (bid, str(thread_id), title, cover_image_url, str(target_scope or "global"), str(applicant_id), status, now),
        )
        return {
            "success": True,
            "message": "已添加 Banner" if status == "approved" else "已提交 Banner 申请，等待管理员审核",
            "status": status,
            "application_id": bid,
            "banner_id": bid,
        }

    def list_all_banners(self, *, status_filter: str | None = None) -> list[dict[str, Any]]:
        if status_filter:
            rows = self._conn.execute(
                "SELECT * FROM banner_items WHERE status = ? ORDER BY created_at DESC",
                (str(status_filter),),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM banner_items ORDER BY CASE status WHEN 'pending' THEN 0 ELSE 1 END, created_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def update_banner_status(self, *, banner_id: str, status: str) -> dict[str, Any] | None:
        self._conn.execute(
            "UPDATE banner_items SET status = ? WHERE banner_id = ?",
            (str(status), str(banner_id)),
        )
        row = self._conn.execute("SELECT * FROM banner_items WHERE banner_id = ?", (str(banner_id),)).fetchone()
        return dict(row) if row else None

    def delete_banner(self, *, banner_id: str) -> bool:
        cur = self._conn.execute("DELETE FROM banner_items WHERE banner_id = ?", (str(banner_id),))
        return cur.rowcount > 0

    # --- Full-Site Export / Import ---
    def export_data(self, *, user_id: str, scope: str = "personal") -> dict[str, Any]:
        payload: dict[str, Any] = {
            "format": BACKUP_FORMAT,
            "compatible_with": COMPATIBLE_FORMATS,
            "exported_at": utc_now_iso(),
            "scope": scope,
            "data": {},
        }
        d = payload["data"]
        if scope in ("all", "personal", "booklists"):
            bl_rows = self._conn.execute(
                "SELECT * FROM booklists WHERE owner_id = ? OR is_public = 1 ORDER BY created_at ASC",
                (str(user_id),),
            ).fetchall()
            d["booklists"] = [BooklistRecord(**{k: v for k, v in _row_to_booklist(r).items() if k in BooklistRecord.model_fields}).model_dump() for r in bl_rows]
            bl_ids = [b["booklist_id"] for b in d["booklists"]]
            if bl_ids:
                ph = ",".join("?" for _ in bl_ids)
                bi_rows = self._conn.execute(
                    f"SELECT * FROM booklist_items WHERE booklist_id IN ({ph}) ORDER BY display_order ASC, added_at ASC",
                    bl_ids,
                ).fetchall()
                d["booklist_items"] = [BooklistItemRecord(**dict(r)).model_dump() for r in bi_rows]
            else:
                d["booklist_items"] = []

        if scope in ("all", "personal", "collections"):
            rows = self._conn.execute(
                "SELECT * FROM user_collections WHERE user_id = ? ORDER BY created_at ASC", (str(user_id),)
            ).fetchall()
            d["user_collections"] = [UserCollectionRecord(**dict(r)).model_dump() for r in rows]

        if scope in ("all", "personal", "follows"):
            rows = self._conn.execute(
                "SELECT * FROM thread_follows WHERE user_id = ? ORDER BY followed_at ASC", (str(user_id),)
            ).fetchall()
            d["thread_follows"] = [ThreadFollowRecord(**dict(r)).model_dump() for r in rows]

        if scope in ("all", "personal", "preferences"):
            rows = self._conn.execute(
                "SELECT * FROM user_search_preferences WHERE user_id = ?", (str(user_id),)
            ).fetchall()
            d["user_search_preferences"] = [_row_to_prefs(r) for r in rows]
            urows = self._conn.execute(
                "SELECT * FROM user_update_preferences WHERE user_id = ?", (str(user_id),)
            ).fetchall()
            d["user_update_preferences"] = [
                {
                    "user_id": str(r["user_id"]),
                    "thread_id": str(r["thread_id"]),
                    "auto_sync": bool(r["auto_sync"]),
                    "no_remind": bool(r["no_remind"]),
                }
                for r in urows
            ]

        if scope in ("all", "personal", "banners"):
            rows = self._conn.execute("SELECT * FROM banner_items ORDER BY display_order ASC, created_at ASC").fetchall()
            d["banners"] = [BannerItemRecord(**dict(r)).model_dump() for r in rows]

        if scope in ("all", "index"):
            if _table_exists(self._conn, "channels"):
                d["channels"] = [dict(r) for r in self._conn.execute("SELECT * FROM channels ORDER BY channel_id ASC")]
            if _table_exists(self._conn, "authors"):
                d["authors"] = [dict(r) for r in self._conn.execute("SELECT * FROM authors ORDER BY author_id ASC")]
            if _table_exists(self._conn, "threads"):
                tlist = []
                for r in self._conn.execute("SELECT * FROM threads ORDER BY thread_id ASC"):
                    rd = dict(r)
                    rd["thumbnail_urls"] = json.loads(rd.pop("thumbnail_urls_json", "[]") or "[]")
                    rd["card_meta"] = json.loads(rd.pop("card_meta_json", "{}") or "{}")
                    rd["field_provenance"] = json.loads(rd.pop("field_provenance_json", "{}") or "{}")
                    rd["tags"] = [
                        {"tag_id": str(tr["tag_id"]), "name": str(tr["tag_name"])}
                        for tr in self._conn.execute("SELECT tag_id, tag_name FROM thread_tags WHERE thread_id = ?", (rd["thread_id"],))
                    ]
                    tlist.append(rd)
                d["threads"] = tlist

        if scope == "all":
            safe_cfg = self.get_sync_config()
            safe_cfg.pop("token_configured", None)
            d["sync_config"] = safe_cfg

        return payload

    def import_data(
        self,
        raw: dict[str, Any],
        *,
        user_id: str,
        mode: str = "merge",
        remap_owner: bool = True,
    ) -> dict[str, int]:
        owner_override = str(user_id) if remap_owner else None
        normalized = normalize_backup_payload(raw, owner_override=owner_override)
        counts = {k: 0 for k in normalized}

        self._conn.execute("BEGIN IMMEDIATE")
        try:
            if mode == "replace":
                if normalized["booklists"] or normalized["booklist_items"]:
                    self._conn.execute("DELETE FROM booklist_items WHERE booklist_id IN (SELECT booklist_id FROM booklists WHERE owner_id = ?)", (str(user_id),))
                    self._conn.execute("DELETE FROM booklists WHERE owner_id = ?", (str(user_id),))
                if normalized["user_collections"]:
                    self._conn.execute("DELETE FROM user_collections WHERE user_id = ?", (str(user_id),))
                if normalized["thread_follows"]:
                    self._conn.execute("DELETE FROM thread_follows WHERE user_id = ?", (str(user_id),))
                if normalized["user_search_preferences"]:
                    self._conn.execute("DELETE FROM user_search_preferences WHERE user_id = ?", (str(user_id),))
                if normalized["user_update_preferences"]:
                    self._conn.execute("DELETE FROM user_update_preferences WHERE user_id = ?", (str(user_id),))
                if normalized["banners"]:
                    self._conn.execute("DELETE FROM banner_items WHERE applicant_id = ?", (str(user_id),))

            for bl in normalized["booklists"]:
                self._conn.execute(
                    """
                    INSERT INTO booklists (
                        booklist_id, owner_id, title, description, cover_image_url,
                        is_public, display_type, item_count, collection_count, view_count,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(booklist_id) DO UPDATE SET
                        title = excluded.title,
                        description = excluded.description,
                        cover_image_url = excluded.cover_image_url,
                        is_public = excluded.is_public,
                        display_type = excluded.display_type,
                        updated_at = excluded.updated_at
                    """,
                    (
                        bl["booklist_id"], bl["owner_id"], bl["title"], bl["description"],
                        bl["cover_image_url"], int(bool(bl["is_public"])), int(bl["display_type"]),
                        int(bl["item_count"]), int(bl["collection_count"]), int(bl["view_count"]),
                        bl["created_at"], bl["updated_at"],
                    ),
                )
                counts["booklists"] += 1

            for bi in normalized["booklist_items"]:
                self._conn.execute(
                    """
                    INSERT INTO booklist_items (item_id, booklist_id, thread_id, comment, display_order, added_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(booklist_id, thread_id) DO UPDATE SET
                        comment = excluded.comment,
                        display_order = excluded.display_order
                    """,
                    (bi["item_id"], bi["booklist_id"], bi["thread_id"], bi["comment"], int(bi["display_order"]), bi["added_at"]),
                )
                counts["booklist_items"] += 1

            for col in normalized["user_collections"]:
                self._conn.execute(
                    """
                    INSERT INTO user_collections (user_id, target_type, target_id, note, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(user_id, target_type, target_id) DO UPDATE SET note = excluded.note
                    """,
                    (col["user_id"], int(col["target_type"]), col["target_id"], col["note"], col["created_at"]),
                )
                counts["user_collections"] += 1

            for fl in normalized["thread_follows"]:
                self._conn.execute(
                    """
                    INSERT INTO thread_follows (user_id, thread_id, followed_at, last_viewed_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(user_id, thread_id) DO UPDATE SET last_viewed_at = COALESCE(excluded.last_viewed_at, thread_follows.last_viewed_at)
                    """,
                    (fl["user_id"], fl["thread_id"], fl["followed_at"], fl["last_viewed_at"]),
                )
                counts["thread_follows"] += 1

            for pref in normalized["user_search_preferences"]:
                self._conn.execute(
                    """
                    INSERT INTO user_search_preferences (
                        user_id, guild_id, preferred_channels_json, include_authors_json, exclude_authors_json,
                        created_after, created_before, active_after, active_before,
                        include_tags_json, exclude_tags_json, include_keywords, exclude_keywords,
                        exclude_keyword_exemption_markers_json, preview_image_mode, results_per_page,
                        sort_method, custom_base_sort
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(user_id, guild_id) DO UPDATE SET
                        preferred_channels_json = excluded.preferred_channels_json,
                        include_authors_json = excluded.include_authors_json,
                        exclude_authors_json = excluded.exclude_authors_json,
                        created_after = excluded.created_after,
                        created_before = excluded.created_before,
                        active_after = excluded.active_after,
                        active_before = excluded.active_before,
                        include_tags_json = excluded.include_tags_json,
                        exclude_tags_json = excluded.exclude_tags_json,
                        include_keywords = excluded.include_keywords,
                        exclude_keywords = excluded.exclude_keywords,
                        exclude_keyword_exemption_markers_json = excluded.exclude_keyword_exemption_markers_json,
                        preview_image_mode = excluded.preview_image_mode,
                        results_per_page = excluded.results_per_page,
                        sort_method = excluded.sort_method,
                        custom_base_sort = excluded.custom_base_sort
                    """,
                    (
                        pref["user_id"], pref["guild_id"],
                        json.dumps(pref["preferred_channels"], ensure_ascii=False),
                        json.dumps(pref["include_authors"], ensure_ascii=False),
                        json.dumps(pref["exclude_authors"], ensure_ascii=False),
                        pref["created_after"], pref["created_before"], pref["active_after"], pref["active_before"],
                        json.dumps(pref["include_tags"], ensure_ascii=False),
                        json.dumps(pref["exclude_tags"], ensure_ascii=False),
                        pref["include_keywords"], pref["exclude_keywords"],
                        json.dumps(pref["exclude_keyword_exemption_markers"], ensure_ascii=False),
                        pref["preview_image_mode"], int(pref["results_per_page"]),
                        pref["sort_method"], pref["custom_base_sort"],
                    ),
                )
                counts["user_search_preferences"] += 1

            for up in normalized["user_update_preferences"]:
                self._conn.execute(
                    """
                    INSERT INTO user_update_preferences (user_id, thread_id, auto_sync, no_remind)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(user_id, thread_id) DO UPDATE SET
                        auto_sync = excluded.auto_sync, no_remind = excluded.no_remind
                    """,
                    (up["user_id"], up["thread_id"], int(bool(up["auto_sync"])), int(bool(up["no_remind"]))),
                )
                counts["user_update_preferences"] += 1

            for bn in normalized["banners"]:
                self._conn.execute(
                    """
                    INSERT INTO banner_items (banner_id, thread_id, title, cover_image_url, target_scope, applicant_id, status, display_order, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(banner_id) DO UPDATE SET
                        title = excluded.title, cover_image_url = excluded.cover_image_url,
                        target_scope = excluded.target_scope, status = excluded.status, display_order = excluded.display_order
                    """,
                    (bn["banner_id"], bn["thread_id"], bn["title"], bn["cover_image_url"], bn["target_scope"], bn["applicant_id"], bn["status"], int(bn["display_order"]), bn["created_at"]),
                )
                counts["banners"] += 1

            for bl in normalized["booklists"]:
                self._recalc_booklist_count(bl["booklist_id"])
                self._recalc_booklist_collections(bl["booklist_id"])

            self._conn.execute("COMMIT")
            raw_data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
            if isinstance(raw_data.get("sync_config"), dict):
                self.save_sync_config(raw_data["sync_config"])
                counts["sync_config"] = 1
            return counts
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def close(self) -> None:
        self._conn.close()
