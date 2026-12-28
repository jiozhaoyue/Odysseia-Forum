"""Read-only external snapshot SQLite importer (compatible with odysseia-crawler schema)."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ody_core.models import IngestEnvelope, utc_now_iso
from ody_core.paths import normalize_relative_path, resolve_under_data_root
from ody_core.pngcard import card_summary, parse_png_file


def _ms_to_iso(value: Any) -> str | None:
    if value is None or value == "" or value == 0:
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        return datetime.fromtimestamp(ts, tz=UTC).isoformat()
    return str(value)


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(db_path.resolve()))}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {
        str(r[0])
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")
    }


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(r[1]) for r in conn.execute(f'PRAGMA table_info("{table}")')}


class ExternalSnapshotSource:
    """Streams normalized IngestEnvelope items from a read-only external snapshot DB."""

    name = "external_snapshot"

    def __init__(self, snapshot_db_path: str | Path, *, data_root: Path | None = None) -> None:
        self.snapshot_db_path = Path(snapshot_db_path).expanduser().resolve()
        self.data_root = data_root.resolve() if data_root else None
        if not self.snapshot_db_path.is_file():
            raise FileNotFoundError(f"Snapshot database not found: {self.snapshot_db_path}")

    async def iter_envelopes(self) -> AsyncIterator[IngestEnvelope]:
        conn = _open_readonly(self.snapshot_db_path)
        try:
            tables = _table_names(conn)
            now = utc_now_iso()
            if "community_thread" in tables:
                async for env in self._iter_community(conn, tables, now):
                    yield env
            elif "threads" in tables:
                async for env in self._iter_crawler_v2(conn, tables, now):
                    yield env
            elif "thread" in tables:
                async for env in self._iter_legacy_forum(conn, tables, now):
                    yield env
            else:
                raise ValueError(f"Unsupported snapshot schema in {self.snapshot_db_path}")
        finally:
            conn.close()

    async def _iter_crawler_v2(
        self, conn: sqlite3.Connection, tables: set[str], now: str
    ) -> AsyncIterator[IngestEnvelope]:
        """Support odysseia-crawler SQLite v2 schema (`threads`, `messages`, `cards`)."""
        import json

        seen_channels: set[str] = set()
        seen_authors: set[str] = set()
        card_map: dict[str, dict[str, Any]] = {}
        if "cards" in tables:
            for cr in conn.execute("SELECT thread_id, card_name, status, png_path, json_path, json_bytes FROM cards"):
                tid_c = str(cr["thread_id"])
                card_map[tid_c] = {
                    "card_name": str(cr["card_name"] or ""),
                    "status": str(cr["status"] or ""),
                    "png_path": normalize_relative_path(str(cr["png_path"] or "")),
                    "json_path": normalize_relative_path(str(cr["json_path"] or "")),
                    "json_bytes": int(cr["json_bytes"] or 0),
                }

        has_messages = "messages" in tables
        msg_cols = _columns(conn, "messages") if has_messages else set()

        tcols = _columns(conn, "threads")
        for row in conn.execute("SELECT * FROM threads"):
            rdict = dict(row)
            tid = str(rdict["thread_id"])
            cid = str(rdict.get("channel_id") or "")
            gid = str(rdict.get("guild_id") or "")
            cname = str(rdict.get("channel_name") or cid)

            if cid and cid not in seen_channels:
                seen_channels.add(cid)
                yield IngestEnvelope(
                    source=self.name,
                    observed_at=now,
                    entity_type="channel",
                    payload={
                        "channel_id": cid,
                        "guild_id": gid,
                        "name": cname,
                        "kind": "forum",
                    },
                )

            aid = str(rdict.get("author_id") or "")
            aname = str(rdict.get("author_name") or "")
            adisplay = str(rdict.get("author_display") or aname)
            if aid and aid not in seen_authors:
                seen_authors.add(aid)
                yield IngestEnvelope(
                    source=self.name,
                    observed_at=now,
                    entity_type="author",
                    payload={
                        "author_id": aid,
                        "name": aname,
                        "global_name": adisplay or None,
                        "display_name": adisplay,
                    },
                )

            raw_tags = rdict.get("tags_json") or "[]"
            parsed_tags = json.loads(raw_tags) if isinstance(raw_tags, str) else list(raw_tags)
            tags: list[dict[str, str]] = []
            for t in parsed_tags:
                tname = str(t).strip()
                if tname:
                    tags.append({"tag_id": f"{cid}:{tname}", "channel_id": cid, "name": tname})

            raw_thumbs = rdict.get("thumbnails_json") or "[]"
            parsed_thumbs = json.loads(raw_thumbs) if isinstance(raw_thumbs, str) else list(raw_thumbs)
            thumbs = [str(u) for u in parsed_thumbs if u]

            excerpt = str(rdict.get("excerpt") or "")
            first_msg = excerpt
            if not first_msg and has_messages and "content" in msg_cols:
                order_col = "ts_ms" if "ts_ms" in msg_cols else "message_id"
                mrow = conn.execute(
                    f'SELECT content FROM messages WHERE thread_id = ? AND content != "" ORDER BY "{order_col}" ASC LIMIT 1',
                    (tid,),
                ).fetchone()
                if mrow and mrow[0]:
                    first_msg = str(mrow[0])
                    excerpt = first_msg[:400]

            c_meta = card_map.get(tid, {})
            has_card = tid in card_map
            created_iso = _ms_to_iso(rdict.get("created_ms")) if "created_ms" in tcols else rdict.get("created_at")
            active_iso = _ms_to_iso(rdict.get("last_active_ms")) if "last_active_ms" in tcols else rdict.get("last_active_at")
            updated_iso = _ms_to_iso(rdict.get("forum_fetched_ms")) or active_iso or created_iso or now

            yield IngestEnvelope(
                source=self.name,
                observed_at=updated_iso,
                entity_type="thread",
                payload={
                    "thread_id": tid,
                    "guild_id": gid,
                    "channel_id": cid,
                    "author_id": aid,
                    "title": str(rdict.get("title") or ""),
                    "first_message_content": first_msg,
                    "first_message_excerpt": excerpt or first_msg[:400],
                    "created_at": created_iso,
                    "last_active_at": active_iso or created_iso,
                    "reaction_count": int(rdict.get("reaction_count") or 0),
                    "reply_count": int(rdict.get("reply_count") or 0),
                    "display_count": int(rdict.get("display_count") or 0),
                    "collection_count": int(rdict.get("collection_count") or 0),
                    "thumbnail_urls": thumbs,
                    "tags": tags,
                    "has_card": has_card,
                    "card_meta": c_meta,
                },
            )

    def read_personal_tables(self) -> dict[str, list[dict[str, Any]]]:
        """Read optional original personal/community tables from a snapshot DB (read-only)."""
        conn = _open_readonly(self.snapshot_db_path)
        try:
            tables = _table_names(conn)
            result: dict[str, list[dict[str, Any]]] = {}
            for name in (
                "booklists",
                "booklist",
                "booklist_items",
                "booklist_item",
                "user_collection",
                "user_collections",
                "thread_follow",
                "thread_follows",
                "user_search_preferences",
                "user_update_preference",
                "user_update_preferences",
                "banner_carousel",
                "banner_items",
            ):
                if name in tables:
                    result[name] = [dict(r) for r in conn.execute(f'SELECT * FROM "{name}"')]
            return result
        finally:
            conn.close()

    async def _iter_community(
        self, conn: sqlite3.Connection, tables: set[str], now: str
    ) -> AsyncIterator[IngestEnvelope]:
        if "channel" in tables:
            ccols = _columns(conn, "channel")
            guild_expr = "guild_id" if "guild_id" in ccols else "''"
            for row in conn.execute(f"SELECT channel_id, name, {guild_expr} AS guild_id FROM channel"):
                yield IngestEnvelope(
                    source=self.name,
                    observed_at=now,
                    entity_type="channel",
                    payload={
                        "channel_id": str(row["channel_id"]),
                        "guild_id": str(row["guild_id"] or ""),
                        "name": str(row["name"] or ""),
                        "kind": "forum",
                    },
                )

        tcols = _columns(conn, "community_thread")
        title_col = "title" if "title" in tcols else "name" if "name" in tcols else "thread_id"
        author_id_col = "author_id" if "author_id" in tcols else None
        author_name_col = "author_name" if "author_name" in tcols else None

        tag_col = None
        if "thread_tag" in tables:
            ttcols = _columns(conn, "thread_tag")
            tag_col = "tag" if "tag" in ttcols else "tag_name"

        card_tids: set[str] = set()
        if "card" in tables:
            card_tids = {str(r[0]) for r in conn.execute("SELECT DISTINCT thread_id FROM card")}

        for row in conn.execute("SELECT * FROM community_thread"):
            rdict = dict(row)
            tid = str(rdict["thread_id"])
            cid = str(rdict.get("channel_id") or "")
            author_id = str(rdict.get(author_id_col) or "") if author_id_col else ""
            author_name = str(rdict.get(author_name_col) or "") if author_name_col else ""

            if author_id and author_name:
                yield IngestEnvelope(
                    source=self.name,
                    observed_at=now,
                    entity_type="author",
                    payload={
                        "author_id": author_id,
                        "name": author_name,
                        "display_name": author_name,
                    },
                )

            tags: list[dict[str, str]] = []
            if tag_col:
                for tr in conn.execute(
                    f'SELECT "{tag_col}" FROM thread_tag WHERE thread_id = ? ORDER BY "{tag_col}" ASC',
                    (tid,),
                ):
                    tname = str(tr[0] or "").strip()
                    if tname:
                        tags.append({"tag_id": f"{cid}:{tname}", "channel_id": cid, "name": tname})

            first_msg = str(rdict.get("first_message_content") or rdict.get("content") or "")
            if not first_msg and "community_message" in tables:
                mcols = _columns(conn, "community_message")
                body_col = "content" if "content" in mcols else "body" if "body" in mcols else None
                if body_col:
                    mrow = conn.execute(
                        f'SELECT "{body_col}" FROM community_message WHERE thread_id = ? ORDER BY message_id ASC LIMIT 1',
                        (tid,),
                    ).fetchone()
                    if mrow and mrow[0]:
                        first_msg = str(mrow[0])

            card_meta: dict[str, Any] = {}
            has_card = tid in card_tids
            if "attachment" in tables and "attachment_local" in tables:
                arows = conn.execute(
                    """
                    SELECT a.attachment_id, a.filename, al.local_path
                    FROM attachment a
                    LEFT JOIN attachment_local al ON al.attachment_id = a.attachment_id
                    WHERE a.thread_id = ?
                    ORDER BY a.attachment_id ASC
                    """,
                    (tid,),
                ).fetchall()
                for ar in arows:
                    rel = normalize_relative_path(str(ar["local_path"] or ""))
                    yield IngestEnvelope(
                        source=self.name,
                        observed_at=now,
                        entity_type="attachment",
                        payload={
                            "attachment_id": str(ar["attachment_id"]),
                            "thread_id": tid,
                            "filename": str(ar["filename"] or ""),
                            "local_rel_path": rel or None,
                        },
                    )
                    if self.data_root and rel and rel.lower().endswith(".png") and not card_meta:
                        try:
                            target = resolve_under_data_root(rel, self.data_root)
                            if target.is_file():
                                card, _ = parse_png_file(target)
                                if card:
                                    has_card = True
                                    card_meta = card_summary(card)
                        except ValueError:
                            pass

            yield IngestEnvelope(
                source=self.name,
                observed_at=str(rdict.get("updated_at") or rdict.get("created_at") or now),
                entity_type="thread",
                payload={
                    "thread_id": tid,
                    "guild_id": str(rdict.get("guild_id") or ""),
                    "channel_id": cid,
                    "author_id": author_id,
                    "title": str(rdict.get(title_col) or ""),
                    "first_message_content": first_msg,
                    "first_message_excerpt": str(rdict.get("first_message_excerpt") or first_msg[:400]),
                    "created_at": rdict.get("created_at"),
                    "last_active_at": rdict.get("last_active_at") or rdict.get("created_at"),
                    "reaction_count": int(rdict.get("reaction_count") or 0),
                    "reply_count": int(rdict.get("reply_count") or 0),
                    "tags": tags,
                    "has_card": has_card,
                    "card_meta": card_meta,
                },
            )

    async def _iter_legacy_forum(
        self, conn: sqlite3.Connection, tables: set[str], now: str
    ) -> AsyncIterator[IngestEnvelope]:
        import json

        if "author" in tables:
            for row in conn.execute("SELECT * FROM author"):
                ad = dict(row)
                yield IngestEnvelope(
                    source=self.name,
                    observed_at=now,
                    entity_type="author",
                    payload={
                        "author_id": str(ad["id"]),
                        "name": str(ad.get("name") or ""),
                        "global_name": ad.get("global_name"),
                        "display_name": str(ad.get("display_name") or ad.get("name") or ""),
                        "avatar_url": ad.get("avatar_url"),
                    },
                )

        for row in conn.execute("SELECT * FROM thread"):
            rd = dict(row)
            internal_id = rd.get("id")
            tid = str(rd.get("thread_id") or internal_id)
            cid = str(rd.get("channel_id") or "")
            tags: list[dict[str, str]] = []
            if {"tag", "thread_tag_link"} <= tables and internal_id is not None:
                for tr in conn.execute(
                    """
                    SELECT g.id, g.name FROM thread_tag_link l
                    JOIN tag g ON g.id = l.tag_id
                    WHERE l.thread_id = ?
                    ORDER BY g.name ASC
                    """,
                    (internal_id,),
                ):
                    tags.append({"tag_id": str(tr["id"]), "channel_id": cid, "name": str(tr["name"])})
            raw_thumbs = rd.get("thumbnail_urls") or "[]"
            thumbs = json.loads(raw_thumbs) if isinstance(raw_thumbs, str) else list(raw_thumbs)
            excerpt = str(rd.get("first_message_excerpt") or "")
            yield IngestEnvelope(
                source=self.name,
                observed_at=str(rd.get("last_active_at") or rd.get("created_at") or now),
                entity_type="thread",
                payload={
                    "thread_id": tid,
                    "guild_id": str(rd.get("guild_id") or ""),
                    "channel_id": cid,
                    "author_id": str(rd.get("author_id") or ""),
                    "title": str(rd.get("title") or ""),
                    "first_message_content": excerpt,
                    "first_message_excerpt": excerpt,
                    "created_at": rd.get("created_at"),
                    "last_active_at": rd.get("last_active_at"),
                    "reaction_count": int(rd.get("reaction_count") or 0),
                    "reply_count": int(rd.get("reply_count") or 0),
                    "latest_update_at": rd.get("latest_update_at"),
                    "latest_update_link": rd.get("latest_update_link"),
                    "display_count": int(rd.get("display_count") or 0),
                    "collection_count": int(rd.get("collection_count") or 0),
                    "thumbnail_urls": [str(u) for u in thumbs if u],
                    "tags": tags,
                },
            )
