"""PostgreSQL personal & community data store mirroring SqlitePersonalStore."""

from __future__ import annotations

import json
import uuid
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
    normalize_backup_payload,
)

PERSONAL_PG_SCHEMA = """
CREATE TABLE IF NOT EXISTS booklists (
    booklist_id TEXT PRIMARY KEY,
    owner_id TEXT NOT NULL,
    title TEXT NOT NULL,
    description TEXT,
    cover_image_url TEXT,
    is_public BOOLEAN NOT NULL DEFAULT FALSE,
    display_type INTEGER NOT NULL DEFAULT 1,
    item_count INTEGER NOT NULL DEFAULT 0,
    collection_count INTEGER NOT NULL DEFAULT 0,
    view_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_booklists_owner ON booklists(owner_id);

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
    preferred_channels_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    include_authors_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    exclude_authors_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_after TEXT,
    created_before TEXT,
    active_after TEXT,
    active_before TEXT,
    include_tags_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    exclude_tags_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    include_keywords TEXT NOT NULL DEFAULT '',
    exclude_keywords TEXT NOT NULL DEFAULT '',
    exclude_keyword_exemption_markers_json JSONB NOT NULL DEFAULT '["禁","🈲"]'::jsonb,
    preview_image_mode TEXT NOT NULL DEFAULT 'thumbnail',
    results_per_page INTEGER NOT NULL DEFAULT 20,
    sort_method TEXT NOT NULL DEFAULT 'comprehensive',
    custom_base_sort TEXT NOT NULL DEFAULT 'comprehensive',
    PRIMARY KEY (user_id, guild_id)
);

CREATE TABLE IF NOT EXISTS user_update_preferences (
    user_id TEXT NOT NULL,
    thread_id TEXT NOT NULL,
    auto_sync BOOLEAN NOT NULL DEFAULT FALSE,
    no_remind BOOLEAN NOT NULL DEFAULT FALSE,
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
"""


def _decode_list(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x) for x in val]
    if isinstance(val, str):
        return json.loads(val or "[]")
    return []


def _connect_pg(dsn: str) -> Any:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise RuntimeError(
            "postgres personal store requires optional dependency: pip install 'odysseia-indexer[postgres]'"
        ) from exc
    return psycopg.connect(dsn, row_factory=dict_row, autocommit=False)


class PostgresPersonalStore:
    def __init__(self, dsn: str, *, connection: Any = None) -> None:
        self._conn = connection if connection is not None else _connect_pg(dsn)
        self.ensure_schema()

    def ensure_schema(self) -> None:
        with self._conn.cursor() as cur:
            cur.execute(PERSONAL_PG_SCHEMA)
        self._conn.commit()

    def _row_to_booklist(self, row: dict[str, Any], *, collected: bool = False) -> dict[str, Any]:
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

    def create_booklist(self, *, owner_id: str, title: str, description: str | None = None, cover_image_url: str | None = None, is_public: bool = False, display_type: int = 1, booklist_id: str | None = None) -> dict[str, Any]:
        now = utc_now_iso()
        bid = str(booklist_id or f"bl-{uuid.uuid4().hex[:12]}")
        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO booklists (
                    booklist_id, owner_id, title, description, cover_image_url,
                    is_public, display_type, item_count, collection_count, view_count,
                    created_at, updated_at
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,0,0,0,%s,%s)
                """,
                (bid, str(owner_id), title.strip(), description, cover_image_url, bool(is_public), int(display_type), now, now),
            )
        self._conn.commit()
        return self.get_booklist(bid, user_id=owner_id) or {}

    def get_booklist(self, booklist_id: str, *, user_id: str, increment_view: bool = False) -> dict[str, Any] | None:
        with self._conn.cursor() as cur:
            cur.execute("SELECT * FROM booklists WHERE booklist_id = %s", (str(booklist_id),))
            row = cur.fetchone()
            if not row or (not bool(row["is_public"]) and str(row["owner_id"]) != str(user_id)):
                return None
            if increment_view:
                cur.execute("UPDATE booklists SET view_count = view_count + 1 WHERE booklist_id = %s", (str(booklist_id),))
                self._conn.commit()
                cur.execute("SELECT * FROM booklists WHERE booklist_id = %s", (str(booklist_id),))
                row = cur.fetchone()
            cur.execute(
                "SELECT 1 FROM user_collections WHERE user_id = %s AND target_type = %s AND target_id = %s",
                (str(user_id), COLLECTION_TYPE_BOOKLIST, str(booklist_id)),
            )
            collected = cur.fetchone() is not None
        return self._row_to_booklist(row, collected=collected)

    def list_booklists(self, *, user_id: str, only_public: bool = False, only_mine: bool = False, search_by_collect: bool = False, keywords: str | None = None, included_thread_id: str | None = None, sort_method: int = 4, sort_order: str = "desc", limit: int = 50, offset: int = 0) -> dict[str, Any]:
        where: list[str] = []
        params: list[Any] = []
        if only_public:
            where.append("b.is_public = TRUE")
        if only_mine:
            where.append("b.owner_id = %s")
            params.append(str(user_id))
        if search_by_collect:
            where.append("EXISTS (SELECT 1 FROM user_collections c WHERE c.user_id = %s AND c.target_type = %s AND c.target_id = b.booklist_id)")
            params.extend([str(user_id), COLLECTION_TYPE_BOOKLIST])
        if keywords:
            like = f"%{keywords.strip()}%"
            where.append("(b.title ILIKE %s OR COALESCE(b.description,'') ILIKE %s)")
            params.extend([like, like])
        if included_thread_id:
            where.append("EXISTS (SELECT 1 FROM booklist_items bi WHERE bi.booklist_id = b.booklist_id AND bi.thread_id = %s)")
            params.append(str(included_thread_id))
        where_sql = f"WHERE {' AND '.join(where)}" if where else ""
        sort_map = {1: "b.item_count", 2: "b.view_count", 3: "b.collection_count", 4: "b.created_at", 5: "b.updated_at"}
        col = sort_map.get(int(sort_method), "b.updated_at")
        direction = "ASC" if sort_order.lower() == "asc" else "DESC"
        with self._conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) AS cnt FROM booklists b {where_sql}", params)
            total = int(cur.fetchone()["cnt"])
            cur.execute(
                f"SELECT b.* FROM booklists b {where_sql} ORDER BY {col} {direction}, b.booklist_id DESC LIMIT %s OFFSET %s",
                [*params, max(1, min(100, int(limit))), max(0, int(offset))],
            )
            rows = cur.fetchall()
            cur.execute("SELECT target_id FROM user_collections WHERE user_id = %s AND target_type = %s", (str(user_id), COLLECTION_TYPE_BOOKLIST))
            collected = {str(r["target_id"]) for r in cur.fetchall()}
        return {"total": total, "limit": limit, "offset": offset, "items": [self._row_to_booklist(r, collected=str(r["booklist_id"]) in collected) for r in rows]}

    def update_booklist(self, booklist_id: str, *, owner_id: str, updates: dict[str, Any]) -> dict[str, Any] | None:
        with self._conn.cursor() as cur:
            cur.execute("SELECT owner_id FROM booklists WHERE booklist_id = %s", (str(booklist_id),))
            row = cur.fetchone()
            if not row or str(row["owner_id"]) != str(owner_id):
                return None
            allowed = {"title", "description", "cover_image_url", "is_public", "display_type"}
            sets = ["updated_at = %s"]
            params: list[Any] = [utc_now_iso()]
            for k, v in updates.items():
                if k in allowed:
                    sets.append(f"{k} = %s")
                    params.append(bool(v) if k == "is_public" else v)
            params.append(str(booklist_id))
            cur.execute(f"UPDATE booklists SET {', '.join(sets)} WHERE booklist_id = %s", params)
        self._conn.commit()
        return self.get_booklist(booklist_id, user_id=owner_id)

    def delete_booklist(self, booklist_id: str, *, owner_id: str) -> bool:
        with self._conn.cursor() as cur:
            cur.execute("SELECT owner_id FROM booklists WHERE booklist_id = %s", (str(booklist_id),))
            row = cur.fetchone()
            if not row or str(row["owner_id"]) != str(owner_id):
                return False
            cur.execute("DELETE FROM booklist_items WHERE booklist_id = %s", (str(booklist_id),))
            cur.execute("DELETE FROM user_collections WHERE target_type = %s AND target_id = %s", (COLLECTION_TYPE_BOOKLIST, str(booklist_id)))
            cur.execute("DELETE FROM booklists WHERE booklist_id = %s", (str(booklist_id),))
        self._conn.commit()
        return True

    def add_booklist_items(self, booklist_id: str, *, owner_id: str, items: list[dict[str, Any]]) -> dict[str, int] | None:
        now = utc_now_iso()
        with self._conn.cursor() as cur:
            cur.execute("SELECT owner_id FROM booklists WHERE booklist_id = %s", (str(booklist_id),))
            row = cur.fetchone()
            if not row or str(row["owner_id"]) != str(owner_id):
                return None
            added = 0
            updated = 0
            for idx, item in enumerate(items):
                tid = str(item.get("thread_id") or "").strip()
                if not tid:
                    continue
                cur.execute("SELECT item_id FROM booklist_items WHERE booklist_id = %s AND thread_id = %s", (str(booklist_id), tid))
                existing = cur.fetchone()
                if existing:
                    cur.execute("UPDATE booklist_items SET comment = COALESCE(%s, comment), display_order = COALESCE(%s, display_order) WHERE item_id = %s", (item.get("comment"), item.get("display_order"), str(existing["item_id"])))
                    updated += 1
                else:
                    cur.execute("INSERT INTO booklist_items (item_id, booklist_id, thread_id, comment, display_order, added_at) VALUES (%s,%s,%s,%s,%s,%s)", (str(item.get("item_id") or f"bi-{uuid.uuid4().hex[:12]}"), str(booklist_id), tid, item.get("comment"), int(item.get("display_order") or idx), now))
                    added += 1
            cur.execute("UPDATE booklists SET item_count = (SELECT COUNT(*) FROM booklist_items WHERE booklist_id = %s), updated_at = %s WHERE booklist_id = %s", (str(booklist_id), now, str(booklist_id)))
        self._conn.commit()
        return {"added": added, "updated": updated}

    def remove_booklist_items(self, booklist_id: str, *, owner_id: str, thread_ids: list[str]) -> int | None:
        with self._conn.cursor() as cur:
            cur.execute("SELECT owner_id FROM booklists WHERE booklist_id = %s", (str(booklist_id),))
            row = cur.fetchone()
            if not row or str(row["owner_id"]) != str(owner_id):
                return None
            cur.execute("DELETE FROM booklist_items WHERE booklist_id = %s AND thread_id = ANY(%s)", (str(booklist_id), [str(t) for t in thread_ids]))
            removed = cur.rowcount
            cur.execute("UPDATE booklists SET item_count = (SELECT COUNT(*) FROM booklist_items WHERE booklist_id = %s), updated_at = %s WHERE booklist_id = %s", (str(booklist_id), utc_now_iso(), str(booklist_id)))
        self._conn.commit()
        return removed

    def update_booklist_item(self, item_id: str, *, owner_id: str, comment: str | None = None, display_order: int | None = None) -> dict[str, Any] | None:
        with self._conn.cursor() as cur:
            cur.execute("SELECT bi.*, b.owner_id FROM booklist_items bi JOIN booklists b ON b.booklist_id = bi.booklist_id WHERE bi.item_id = %s", (str(item_id),))
            row = cur.fetchone()
            if not row or str(row["owner_id"]) != str(owner_id):
                return None
            sets: list[str] = []
            params: list[Any] = []
            if comment is not None:
                sets.append("comment = %s")
                params.append(comment)
            if display_order is not None:
                sets.append("display_order = %s")
                params.append(int(display_order))
            if sets:
                params.append(str(item_id))
                cur.execute(f"UPDATE booklist_items SET {', '.join(sets)} WHERE item_id = %s", params)
            cur.execute("SELECT * FROM booklist_items WHERE item_id = %s", (str(item_id),))
            out = cur.fetchone()
        self._conn.commit()
        return dict(out) if out else None

    def get_booklist_items(self, booklist_id: str, *, user_id: str, limit: int = 50, offset: int = 0) -> dict[str, Any] | None:
        bl = self.get_booklist(booklist_id, user_id=user_id)
        if not bl:
            return None
        order_sql = "bi.display_order ASC, bi.added_at DESC" if int(bl["display_type"]) == 2 else "bi.added_at DESC"
        with self._conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM booklist_items WHERE booklist_id = %s", (str(booklist_id),))
            total = int(cur.fetchone()["cnt"])
            cur.execute(f"SELECT * FROM booklist_items bi WHERE bi.booklist_id = %s ORDER BY {order_sql} LIMIT %s OFFSET %s", (str(booklist_id), limit, offset))
            rows = cur.fetchall()
        return {"total": total, "limit": limit, "offset": offset, "items": [dict(r) for r in rows], "booklist": bl}

    def list_collections(self, *, user_id: str, target_type: int | None = None) -> list[dict[str, Any]]:
        with self._conn.cursor() as cur:
            if target_type in (COLLECTION_TYPE_THREAD, COLLECTION_TYPE_BOOKLIST):
                cur.execute("SELECT * FROM user_collections WHERE user_id = %s AND target_type = %s ORDER BY created_at DESC", (str(user_id), int(target_type)))
            else:
                cur.execute("SELECT * FROM user_collections WHERE user_id = %s ORDER BY created_at DESC", (str(user_id),))
            return [dict(r) for r in cur.fetchall()]

    def upsert_collection(self, *, user_id: str, target_type: int, target_id: str, note: str | None = None) -> dict[str, Any]:
        ttype = COLLECTION_TYPE_BOOKLIST if int(target_type) == COLLECTION_TYPE_BOOKLIST else COLLECTION_TYPE_THREAD
        now = utc_now_iso()
        with self._conn.cursor() as cur:
            cur.execute("INSERT INTO user_collections (user_id, target_type, target_id, note, created_at) VALUES (%s,%s,%s,%s,%s) ON CONFLICT(user_id, target_type, target_id) DO UPDATE SET note = excluded.note", (str(user_id), ttype, str(target_id), note, now))
            if ttype == COLLECTION_TYPE_BOOKLIST:
                cur.execute("UPDATE booklists SET collection_count = (SELECT COUNT(*) FROM user_collections WHERE target_type = %s AND target_id = %s) WHERE booklist_id = %s", (COLLECTION_TYPE_BOOKLIST, str(target_id), str(target_id)))
        self._conn.commit()
        return {"user_id": str(user_id), "target_type": ttype, "target_id": str(target_id), "note": note, "created_at": now}

    def remove_collection(self, *, user_id: str, target_type: int, target_id: str) -> bool:
        ttype = COLLECTION_TYPE_BOOKLIST if int(target_type) == COLLECTION_TYPE_BOOKLIST else COLLECTION_TYPE_THREAD
        with self._conn.cursor() as cur:
            cur.execute("DELETE FROM user_collections WHERE user_id = %s AND target_type = %s AND target_id = %s", (str(user_id), ttype, str(target_id)))
            deleted = cur.rowcount > 0
            if ttype == COLLECTION_TYPE_BOOKLIST:
                cur.execute("UPDATE booklists SET collection_count = (SELECT COUNT(*) FROM user_collections WHERE target_type = %s AND target_id = %s) WHERE booklist_id = %s", (COLLECTION_TYPE_BOOKLIST, str(target_id), str(target_id)))
        self._conn.commit()
        return deleted

    def list_follows(self, *, user_id: str, limit: int = 1000, offset: int = 0) -> dict[str, Any]:
        with self._conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS cnt FROM thread_follows WHERE user_id = %s", (str(user_id),))
            total = int(cur.fetchone()["cnt"])
            cur.execute("SELECT * FROM thread_follows WHERE user_id = %s ORDER BY followed_at DESC LIMIT %s OFFSET %s", (str(user_id), limit, offset))
            return {"total": total, "threads": [dict(r) for r in cur.fetchall()]}

    def unread_follow_count(self, *, user_id: str) -> int:
        return 0

    def add_follow(self, *, user_id: str, thread_id: str) -> dict[str, Any]:
        now = utc_now_iso()
        with self._conn.cursor() as cur:
            cur.execute("INSERT INTO thread_follows (user_id, thread_id, followed_at, last_viewed_at) VALUES (%s,%s,%s,%s) ON CONFLICT(user_id, thread_id) DO NOTHING", (str(user_id), str(thread_id), now, now))
        self._conn.commit()
        return {"user_id": str(user_id), "thread_id": str(thread_id), "followed_at": now, "last_viewed_at": now}

    def remove_follow(self, *, user_id: str, thread_id: str) -> bool:
        with self._conn.cursor() as cur:
            cur.execute("DELETE FROM thread_follows WHERE user_id = %s AND thread_id = %s", (str(user_id), str(thread_id)))
            ok = cur.rowcount > 0
        self._conn.commit()
        return ok

    def mark_follows_viewed(self, *, user_id: str) -> int:
        with self._conn.cursor() as cur:
            cur.execute("UPDATE thread_follows SET last_viewed_at = %s WHERE user_id = %s", (utc_now_iso(), str(user_id)))
            cnt = cur.rowcount
        self._conn.commit()
        return cnt

    def get_preferences(self, *, user_id: str, guild_id: str = "0") -> dict[str, Any]:
        with self._conn.cursor() as cur:
            cur.execute("SELECT * FROM user_search_preferences WHERE user_id = %s AND guild_id = %s", (str(user_id), str(guild_id)))
            row = cur.fetchone()
        if not row:
            return UserSearchPreferencesRecord(user_id=str(user_id), guild_id=str(guild_id)).model_dump()
        return {
            "user_id": str(row["user_id"]),
            "guild_id": str(row["guild_id"]),
            "preferred_channels": _decode_list(row["preferred_channels_json"]),
            "include_authors": _decode_list(row["include_authors_json"]),
            "exclude_authors": _decode_list(row["exclude_authors_json"]),
            "created_after": row["created_after"],
            "created_before": row["created_before"],
            "active_after": row["active_after"],
            "active_before": row["active_before"],
            "include_tags": _decode_list(row["include_tags_json"]),
            "exclude_tags": _decode_list(row["exclude_tags_json"]),
            "include_keywords": str(row["include_keywords"] or ""),
            "exclude_keywords": str(row["exclude_keywords"] or ""),
            "exclude_keyword_exemption_markers": _decode_list(row["exclude_keyword_exemption_markers_json"]),
            "preview_image_mode": str(row["preview_image_mode"] or "thumbnail"),
            "results_per_page": int(row["results_per_page"] or 20),
            "sort_method": str(row["sort_method"] or "comprehensive"),
            "custom_base_sort": str(row["custom_base_sort"] or "comprehensive"),
        }

    def save_preferences(self, *, user_id: str, guild_id: str = "0", data: dict[str, Any]) -> dict[str, Any]:
        rec = UserSearchPreferencesRecord.model_validate({**self.get_preferences(user_id=user_id, guild_id=guild_id), **data, "user_id": str(user_id), "guild_id": str(guild_id)})
        with self._conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO user_search_preferences (
                    user_id, guild_id, preferred_channels_json, include_authors_json, exclude_authors_json,
                    created_after, created_before, active_after, active_before,
                    include_tags_json, exclude_tags_json, include_keywords, exclude_keywords,
                    exclude_keyword_exemption_markers_json, preview_image_mode, results_per_page,
                    sort_method, custom_base_sort
                ) VALUES (%s,%s,%s::jsonb,%s::jsonb,%s::jsonb,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s::jsonb,%s,%s,%s,%s)
                ON CONFLICT(user_id, guild_id) DO UPDATE SET
                    preferred_channels_json = excluded.preferred_channels_json,
                    include_authors_json = excluded.include_authors_json,
                    exclude_authors_json = excluded.exclude_authors_json,
                    created_after = excluded.created_after, created_before = excluded.created_before,
                    active_after = excluded.active_after, active_before = excluded.active_before,
                    include_tags_json = excluded.include_tags_json, exclude_tags_json = excluded.exclude_tags_json,
                    include_keywords = excluded.include_keywords, exclude_keywords = excluded.exclude_keywords,
                    exclude_keyword_exemption_markers_json = excluded.exclude_keyword_exemption_markers_json,
                    preview_image_mode = excluded.preview_image_mode, results_per_page = excluded.results_per_page,
                    sort_method = excluded.sort_method, custom_base_sort = excluded.custom_base_sort
                """,
                (
                    rec.user_id, rec.guild_id, json.dumps(rec.preferred_channels), json.dumps(rec.include_authors),
                    json.dumps(rec.exclude_authors), rec.created_after, rec.created_before, rec.active_after,
                    rec.active_before, json.dumps(rec.include_tags), json.dumps(rec.exclude_tags),
                    rec.include_keywords, rec.exclude_keywords, json.dumps(rec.exclude_keyword_exemption_markers),
                    rec.preview_image_mode, rec.results_per_page, rec.sort_method, rec.custom_base_sort,
                ),
            )
        self._conn.commit()
        return rec.model_dump()

    def list_update_preferences(self, *, user_id: str) -> list[dict[str, Any]]:
        with self._conn.cursor() as cur:
            cur.execute("SELECT * FROM user_update_preferences WHERE user_id = %s", (str(user_id),))
            return [dict(r) for r in cur.fetchall()]

    def save_update_preference(self, *, user_id: str, thread_id: str, auto_sync: bool, no_remind: bool) -> dict[str, Any]:
        with self._conn.cursor() as cur:
            cur.execute("INSERT INTO user_update_preferences (user_id, thread_id, auto_sync, no_remind) VALUES (%s,%s,%s,%s) ON CONFLICT(user_id, thread_id) DO UPDATE SET auto_sync = excluded.auto_sync, no_remind = excluded.no_remind", (str(user_id), str(thread_id), bool(auto_sync), bool(no_remind)))
        self._conn.commit()
        return {"user_id": str(user_id), "thread_id": str(thread_id), "auto_sync": bool(auto_sync), "no_remind": bool(no_remind)}

    def list_banners(self, *, scope: str | None = None) -> list[dict[str, Any]]:
        with self._conn.cursor() as cur:
            if scope and scope != "global":
                cur.execute("SELECT * FROM banner_items WHERE status = 'approved' AND (target_scope = 'global' OR target_scope = %s) ORDER BY display_order ASC, created_at DESC", (str(scope),))
            else:
                cur.execute("SELECT * FROM banner_items WHERE status = 'approved' ORDER BY display_order ASC, created_at DESC")
            return [dict(r) for r in cur.fetchall()]

    def add_banner(self, *, thread_id: str, cover_image_url: str, target_scope: str, applicant_id: str, title: str = "", status: str = "pending") -> dict[str, Any]:
        bid = f"bn-{uuid.uuid4().hex[:12]}"
        with self._conn.cursor() as cur:
            cur.execute("INSERT INTO banner_items (banner_id, thread_id, title, cover_image_url, target_scope, applicant_id, status, display_order, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,0,%s)", (bid, str(thread_id), title, cover_image_url, str(target_scope or "global"), str(applicant_id), status, utc_now_iso()))
        self._conn.commit()
        return {"success": True, "message": "已提交 Banner 申请", "application_id": bid, "banner_id": bid}

    def export_data(self, *, user_id: str, scope: str = "personal") -> dict[str, Any]:
        d: dict[str, Any] = {}
        with self._conn.cursor() as cur:
            if scope in ("all", "personal", "booklists"):
                cur.execute("SELECT * FROM booklists WHERE owner_id = %s OR is_public = TRUE", (str(user_id),))
                bls = cur.fetchall()
                d["booklists"] = [BooklistRecord(**{k: v for k, v in self._row_to_booklist(r).items() if k in BooklistRecord.model_fields}).model_dump() for r in bls]
                bl_ids = [b["booklist_id"] for b in d["booklists"]]
                if bl_ids:
                    cur.execute("SELECT * FROM booklist_items WHERE booklist_id = ANY(%s)", (bl_ids,))
                    d["booklist_items"] = [BooklistItemRecord(**dict(r)).model_dump() for r in cur.fetchall()]
                else:
                    d["booklist_items"] = []
            if scope in ("all", "personal", "collections"):
                cur.execute("SELECT * FROM user_collections WHERE user_id = %s", (str(user_id),))
                d["user_collections"] = [UserCollectionRecord(**dict(r)).model_dump() for r in cur.fetchall()]
            if scope in ("all", "personal", "follows"):
                cur.execute("SELECT * FROM thread_follows WHERE user_id = %s", (str(user_id),))
                d["thread_follows"] = [ThreadFollowRecord(**dict(r)).model_dump() for r in cur.fetchall()]
            if scope in ("all", "personal", "preferences"):
                d["user_search_preferences"] = [self.get_preferences(user_id=user_id)]
                d["user_update_preferences"] = self.list_update_preferences(user_id=user_id)
            if scope in ("all", "personal", "banners"):
                cur.execute("SELECT * FROM banner_items ORDER BY display_order ASC")
                d["banners"] = [BannerItemRecord(**dict(r)).model_dump() for r in cur.fetchall()]
        return {"format": BACKUP_FORMAT, "compatible_with": COMPATIBLE_FORMATS, "exported_at": utc_now_iso(), "scope": scope, "data": d}

    def import_data(self, raw: dict[str, Any], *, user_id: str, mode: str = "merge", remap_owner: bool = True) -> dict[str, int]:
        normalized = normalize_backup_payload(raw, owner_override=str(user_id) if remap_owner else None)
        counts = {k: 0 for k in normalized}
        with self._conn.cursor() as cur:
            if mode == "replace":
                if normalized["booklists"] or normalized["booklist_items"]:
                    cur.execute("DELETE FROM booklist_items WHERE booklist_id IN (SELECT booklist_id FROM booklists WHERE owner_id = %s)", (str(user_id),))
                    cur.execute("DELETE FROM booklists WHERE owner_id = %s", (str(user_id),))
                if normalized["user_collections"]:
                    cur.execute("DELETE FROM user_collections WHERE user_id = %s", (str(user_id),))
                if normalized["thread_follows"]:
                    cur.execute("DELETE FROM thread_follows WHERE user_id = %s", (str(user_id),))
                if normalized["user_search_preferences"]:
                    cur.execute("DELETE FROM user_search_preferences WHERE user_id = %s", (str(user_id),))
                if normalized["user_update_preferences"]:
                    cur.execute("DELETE FROM user_update_preferences WHERE user_id = %s", (str(user_id),))
                if normalized["banners"]:
                    cur.execute("DELETE FROM banner_items WHERE applicant_id = %s", (str(user_id),))
            for bl in normalized["booklists"]:
                cur.execute("INSERT INTO booklists (booklist_id, owner_id, title, description, cover_image_url, is_public, display_type, item_count, collection_count, view_count, created_at, updated_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(booklist_id) DO UPDATE SET title=excluded.title, description=excluded.description, cover_image_url=excluded.cover_image_url, is_public=excluded.is_public, display_type=excluded.display_type, updated_at=excluded.updated_at", (bl["booklist_id"], bl["owner_id"], bl["title"], bl["description"], bl["cover_image_url"], bool(bl["is_public"]), int(bl["display_type"]), int(bl["item_count"]), int(bl["collection_count"]), int(bl["view_count"]), bl["created_at"], bl["updated_at"]))
                counts["booklists"] += 1
            for bi in normalized["booklist_items"]:
                cur.execute("INSERT INTO booklist_items (item_id, booklist_id, thread_id, comment, display_order, added_at) VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(booklist_id, thread_id) DO UPDATE SET comment=excluded.comment, display_order=excluded.display_order", (bi["item_id"], bi["booklist_id"], bi["thread_id"], bi["comment"], int(bi["display_order"]), bi["added_at"]))
                counts["booklist_items"] += 1
            for col in normalized["user_collections"]:
                cur.execute("INSERT INTO user_collections (user_id, target_type, target_id, note, created_at) VALUES (%s,%s,%s,%s,%s) ON CONFLICT(user_id, target_type, target_id) DO UPDATE SET note=excluded.note", (col["user_id"], int(col["target_type"]), col["target_id"], col["note"], col["created_at"]))
                counts["user_collections"] += 1
            for fl in normalized["thread_follows"]:
                cur.execute("INSERT INTO thread_follows (user_id, thread_id, followed_at, last_viewed_at) VALUES (%s,%s,%s,%s) ON CONFLICT(user_id, thread_id) DO UPDATE SET last_viewed_at=COALESCE(excluded.last_viewed_at, thread_follows.last_viewed_at)", (fl["user_id"], fl["thread_id"], fl["followed_at"], fl["last_viewed_at"]))
                counts["thread_follows"] += 1
            for bn in normalized["banners"]:
                cur.execute("INSERT INTO banner_items (banner_id, thread_id, title, cover_image_url, target_scope, applicant_id, status, display_order, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(banner_id) DO UPDATE SET title=excluded.title, cover_image_url=excluded.cover_image_url, target_scope=excluded.target_scope, status=excluded.status, display_order=excluded.display_order", (bn["banner_id"], bn["thread_id"], bn["title"], bn["cover_image_url"], bn["target_scope"], bn["applicant_id"], bn["status"], int(bn["display_order"]), bn["created_at"]))
                counts["banners"] += 1
        self._conn.commit()
        for pref in normalized["user_search_preferences"]:
            self.save_preferences(user_id=pref["user_id"], guild_id=pref["guild_id"], data=pref)
            counts["user_search_preferences"] += 1
        for up in normalized["user_update_preferences"]:
            self.save_update_preference(user_id=up["user_id"], thread_id=up["thread_id"], auto_sync=bool(up["auto_sync"]), no_remind=bool(up["no_remind"]))
            counts["user_update_preferences"] += 1
        return counts

    def close(self) -> None:
        self._conn.close()
