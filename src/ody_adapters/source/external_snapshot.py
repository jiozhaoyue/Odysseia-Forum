"""Read-only external snapshot SQLite importer (compatible with odysseia-crawler schema)."""

from __future__ import annotations

import sqlite3
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ody_core.models import IngestEnvelope, utc_now_iso
from ody_core.paths import normalize_relative_path, resolve_under_data_root
from ody_core.pngcard import card_summary, parse_png_file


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
            elif "thread" in tables:
                async for env in self._iter_legacy_forum(conn, tables, now):
                    yield env
            else:
                raise ValueError(f"Unsupported snapshot schema in {self.snapshot_db_path}")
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
