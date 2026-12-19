"""Read-only SQLite repository supporting both Odysseia-Forum and snapshot schemas.

Never opens the database for writing: uses SQLite URI mode=ro&immutable=1 fallback
so read-only queries never leave dirty WAL/SHM sidecar files behind.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from shared.paths import normalize_relative_path


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    resolved = db_path.resolve()
    uri = f"file:{quote(str(resolved))}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def _table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table', 'view')"
    ).fetchall()
    return {str(r[0]) for r in rows}


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    return {str(r[1]) for r in rows}


class LocalIndexRepository:
    def __init__(self, db_path: Path, data_root: Path) -> None:
        self.db_path = db_path.resolve()
        self.data_root = data_root.resolve()
        if not self.db_path.is_file():
            raise FileNotFoundError(f"database not found: {self.db_path}")
        self.schema_kind = self._detect_schema()

    def _connect(self) -> sqlite3.Connection:
        return _open_readonly(self.db_path)

    def _detect_schema(self) -> str:
        conn = self._connect()
        try:
            tables = _table_names(conn)
            if "community_thread" in tables:
                return "community_snapshot"
            if "thread" in tables:
                return "odysseia_forum"
            return "unknown"
        finally:
            conn.close()

    def health(self) -> dict[str, Any]:
        conn = self._connect()
        try:
            tables = _table_names(conn)
            count = 0
            if self.schema_kind == "community_snapshot":
                count = int(conn.execute("SELECT COUNT(*) FROM community_thread").fetchone()[0])
            elif self.schema_kind == "odysseia_forum":
                count = int(conn.execute("SELECT COUNT(*) FROM thread").fetchone()[0])
            return {
                "status": "ok",
                "read_only": True,
                "bot_enabled": False,
                "schema_kind": self.schema_kind,
                "table_count": len(tables),
                "thread_count": count,
            }
        finally:
            conn.close()

    def list_channels(self) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            tables = _table_names(conn)
            if self.schema_kind == "community_snapshot":
                if "channel" in tables:
                    rows = conn.execute(
                        """
                        SELECT c.channel_id, c.name, COUNT(t.thread_id) AS thread_count
                        FROM channel c
                        LEFT JOIN community_thread t ON t.channel_id = c.channel_id
                        GROUP BY c.channel_id, c.name
                        ORDER BY thread_count DESC, c.name ASC
                        """
                    ).fetchall()
                    return [dict(r) for r in rows]
                rows = conn.execute(
                    """
                    SELECT channel_id, channel_id AS name, COUNT(*) AS thread_count
                    FROM community_thread
                    GROUP BY channel_id
                    ORDER BY thread_count DESC
                    """
                ).fetchall()
                return [dict(r) for r in rows]
            if self.schema_kind == "odysseia_forum":
                rows = conn.execute(
                    """
                    SELECT CAST(channel_id AS TEXT) AS channel_id,
                           CAST(channel_id AS TEXT) AS name,
                           COUNT(*) AS thread_count
                    FROM thread
                    GROUP BY channel_id
                    ORDER BY thread_count DESC
                    """
                ).fetchall()
                return [dict(r) for r in rows]
            return []
        finally:
            conn.close()

    def list_tags(self, limit: int = 200) -> list[dict[str, Any]]:
        conn = self._connect()
        try:
            tables = _table_names(conn)
            if self.schema_kind == "community_snapshot" and "thread_tag" in tables:
                tcols = _columns(conn, "thread_tag")
                tag_col = "tag" if "tag" in tcols else "tag_name"
                rows = conn.execute(
                    f"""
                    SELECT "{tag_col}" AS name, COUNT(*) AS thread_count
                    FROM thread_tag
                    GROUP BY "{tag_col}"
                    ORDER BY thread_count DESC, name ASC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                return [dict(r) for r in rows]
            if self.schema_kind == "odysseia_forum" and {"tag", "thread_tag_link"} <= tables:
                rows = conn.execute(
                    """
                    SELECT g.name, COUNT(l.thread_id) AS thread_count
                    FROM tag g
                    LEFT JOIN thread_tag_link l ON l.tag_id = g.id
                    GROUP BY g.id, g.name
                    ORDER BY thread_count DESC, g.name ASC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
                return [dict(r) for r in rows]
            return []
        finally:
            conn.close()

    def search_threads(
        self,
        *,
        q: str = "",
        channel_id: str = "",
        include_tags: list[str] | None = None,
        exclude_tags: list[str] | None = None,
        tag_mode: str = "and",
        author: str = "",
        has_card: bool = False,
        page: int = 1,
        page_size: int = 24,
    ) -> dict[str, Any]:
        inc = [t.strip() for t in (include_tags or []) if t.strip()]
        exc = [t.strip() for t in (exclude_tags or []) if t.strip()]
        mode = "or" if tag_mode.lower() == "or" else "and"
        page = max(1, int(page))
        page_size = max(1, min(100, int(page_size)))
        offset = (page - 1) * page_size

        conn = self._connect()
        try:
            if self.schema_kind == "community_snapshot":
                return self._search_community(conn, q, channel_id, inc, exc, mode, author, has_card, offset, page, page_size)
            if self.schema_kind == "odysseia_forum":
                return self._search_forum(conn, q, channel_id, inc, exc, mode, author, offset, page, page_size)
            return {"items": [], "total": 0, "page": page, "page_size": page_size, "schema_kind": self.schema_kind}
        finally:
            conn.close()

    def _search_community(
        self,
        conn: sqlite3.Connection,
        q: str,
        channel_id: str,
        inc: list[str],
        exc: list[str],
        mode: str,
        author: str,
        has_card: bool,
        offset: int,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        tables = _table_names(conn)
        tcols = _columns(conn, "community_thread")
        title_col = "title" if "title" in tcols else "name" if "name" in tcols else "thread_id"
        author_col = "author_name" if "author_name" in tcols else "author_id" if "author_id" in tcols else None
        created_col = "created_at" if "created_at" in tcols else None

        where: list[str] = ["1=1"]
        params: list[Any] = []

        if channel_id and "channel_id" in tcols:
            where.append("t.channel_id = ?")
            params.append(channel_id)
        if q:
            like = f"%{q}%"
            where.append(f't."{title_col}" LIKE ?')
            params.append(like)
        if author and author_col:
            where.append(f't."{author_col}" LIKE ?')
            params.append(f"%{author}%")
        if has_card and "card" in tables:
            where.append("EXISTS (SELECT 1 FROM card cd WHERE cd.thread_id = t.thread_id)")

        if "thread_tag" in tables:
            ttcols = _columns(conn, "thread_tag")
            tag_col = "tag" if "tag" in ttcols else "tag_name"
            if inc:
                placeholders = ",".join("?" for _ in inc)
                if mode == "and":
                    where.append(
                        f'(SELECT COUNT(DISTINCT tt."{tag_col}") FROM thread_tag tt '
                        f'WHERE tt.thread_id = t.thread_id AND tt."{tag_col}" IN ({placeholders})) = ?'
                    )
                    params.extend(inc)
                    params.append(len(set(inc)))
                else:
                    where.append(
                        f'EXISTS (SELECT 1 FROM thread_tag tt '
                        f'WHERE tt.thread_id = t.thread_id AND tt."{tag_col}" IN ({placeholders}))'
                    )
                    params.extend(inc)
            if exc:
                placeholders = ",".join("?" for _ in exc)
                where.append(
                    f'NOT EXISTS (SELECT 1 FROM thread_tag tt '
                    f'WHERE tt.thread_id = t.thread_id AND tt."{tag_col}" IN ({placeholders}))'
                )
                params.extend(exc)

        where_sql = " AND ".join(where)
        total = int(conn.execute(f"SELECT COUNT(*) FROM community_thread t WHERE {where_sql}", params).fetchone()[0])

        order_expr = f't."{created_col}" DESC' if created_col else "t.thread_id DESC"
        select_author = f't."{author_col}"' if author_col else "''"
        select_created = f't."{created_col}"' if created_col else "''"
        rows = conn.execute(
            f"""
            SELECT t.thread_id, t.channel_id, t."{title_col}" AS title,
                   {select_author} AS author, {select_created} AS created_at
            FROM community_thread t
            WHERE {where_sql}
            ORDER BY {order_expr}
            LIMIT ? OFFSET ?
            """,
            [*params, page_size, offset],
        ).fetchall()

        items: list[dict[str, Any]] = []
        for r in rows:
            tid = str(r["thread_id"])
            tags = self._community_tags(conn, tables, tid)
            card_flag = False
            if "card" in tables:
                card_flag = bool(conn.execute("SELECT 1 FROM card WHERE thread_id = ? LIMIT 1", (tid,)).fetchone())
            items.append(
                {
                    "thread_id": tid,
                    "channel_id": str(r["channel_id"] or ""),
                    "title": str(r["title"] or ""),
                    "author": str(r["author"] or ""),
                    "created_at": str(r["created_at"] or ""),
                    "tags": tags,
                    "has_card": card_flag,
                }
            )
        return {"items": items, "total": total, "page": page, "page_size": page_size, "schema_kind": self.schema_kind}

    def _community_tags(self, conn: sqlite3.Connection, tables: set[str], thread_id: str) -> list[str]:
        if "thread_tag" not in tables:
            return []
        ttcols = _columns(conn, "thread_tag")
        tag_col = "tag" if "tag" in ttcols else "tag_name"
        rows = conn.execute(
            f'SELECT "{tag_col}" FROM thread_tag WHERE thread_id = ? ORDER BY "{tag_col}" ASC',
            (thread_id,),
        ).fetchall()
        return [str(r[0]) for r in rows]

    def _search_forum(
        self,
        conn: sqlite3.Connection,
        q: str,
        channel_id: str,
        inc: list[str],
        exc: list[str],
        mode: str,
        author: str,
        offset: int,
        page: int,
        page_size: int,
    ) -> dict[str, Any]:
        tables = _table_names(conn)
        tcols = _columns(conn, "thread")
        where: list[str] = ["1=1"]
        params: list[Any] = []

        if channel_id:
            where.append("CAST(t.channel_id AS TEXT) = ?")
            params.append(channel_id)
        if q:
            like = f"%{q}%"
            if "first_message_excerpt" in tcols:
                where.append("(t.title LIKE ? OR t.first_message_excerpt LIKE ?)")
                params.extend([like, like])
            else:
                where.append("t.title LIKE ?")
                params.append(like)
        if author and "author" in tables:
            where.append(
                "EXISTS (SELECT 1 FROM author a WHERE a.id = t.author_id AND (a.name LIKE ? OR a.global_name LIKE ?))"
            )
            params.extend([f"%{author}%", f"%{author}%"])

        if {"tag", "thread_tag_link"} <= tables:
            if inc:
                placeholders = ",".join("?" for _ in inc)
                if mode == "and":
                    where.append(
                        f"(SELECT COUNT(DISTINCT g.name) FROM thread_tag_link l "
                        f"JOIN tag g ON g.id = l.tag_id "
                        f"WHERE l.thread_id = t.id AND g.name IN ({placeholders})) = ?"
                    )
                    params.extend(inc)
                    params.append(len(set(inc)))
                else:
                    where.append(
                        f"EXISTS (SELECT 1 FROM thread_tag_link l "
                        f"JOIN tag g ON g.id = l.tag_id "
                        f"WHERE l.thread_id = t.id AND g.name IN ({placeholders}))"
                    )
                    params.extend(inc)
            if exc:
                placeholders = ",".join("?" for _ in exc)
                where.append(
                    f"NOT EXISTS (SELECT 1 FROM thread_tag_link l "
                    f"JOIN tag g ON g.id = l.tag_id "
                    f"WHERE l.thread_id = t.id AND g.name IN ({placeholders}))"
                )
                params.extend(exc)

        where_sql = " AND ".join(where)
        total = int(conn.execute(f"SELECT COUNT(*) FROM thread t WHERE {where_sql}", params).fetchone()[0])
        tid_expr = "CAST(t.thread_id AS TEXT)" if "thread_id" in tcols else "CAST(t.id AS TEXT)"
        created_expr = "t.created_at" if "created_at" in tcols else "''"
        excerpt_expr = "t.first_message_excerpt" if "first_message_excerpt" in tcols else "''"

        rows = conn.execute(
            f"""
            SELECT t.id AS internal_id, {tid_expr} AS thread_id,
                   CAST(t.channel_id AS TEXT) AS channel_id,
                   t.title, {excerpt_expr} AS excerpt, {created_expr} AS created_at
            FROM thread t
            WHERE {where_sql}
            ORDER BY t.id DESC
            LIMIT ? OFFSET ?
            """,
            [*params, page_size, offset],
        ).fetchall()

        items: list[dict[str, Any]] = []
        for r in rows:
            tags: list[str] = []
            if {"tag", "thread_tag_link"} <= tables:
                trows = conn.execute(
                    """
                    SELECT g.name FROM thread_tag_link l
                    JOIN tag g ON g.id = l.tag_id
                    WHERE l.thread_id = ?
                    ORDER BY g.name ASC
                    """,
                    (r["internal_id"],),
                ).fetchall()
                tags = [str(tr[0]) for tr in trows]
            items.append(
                {
                    "thread_id": str(r["thread_id"]),
                    "channel_id": str(r["channel_id"] or ""),
                    "title": str(r["title"] or ""),
                    "excerpt": str(r["excerpt"] or ""),
                    "created_at": str(r["created_at"] or ""),
                    "tags": tags,
                    "has_card": False,
                }
            )
        return {"items": items, "total": total, "page": page, "page_size": page_size, "schema_kind": self.schema_kind}

    def get_thread_detail(self, thread_id: str) -> dict[str, Any] | None:
        conn = self._connect()
        try:
            tables = _table_names(conn)
            if self.schema_kind == "community_snapshot":
                row = conn.execute(
                    "SELECT * FROM community_thread WHERE thread_id = ?",
                    (thread_id,),
                ).fetchone()
                if not row:
                    return None
                info = dict(row)
                info["tags"] = self._community_tags(conn, tables, thread_id)
                attachments: list[dict[str, Any]] = []
                if "attachment" in tables and "attachment_local" in tables:
                    arows = conn.execute(
                        """
                        SELECT a.attachment_id, a.filename, al.local_path
                        FROM attachment a
                        LEFT JOIN attachment_local al ON al.attachment_id = a.attachment_id
                        WHERE a.thread_id = ?
                        ORDER BY a.attachment_id ASC
                        LIMIT 200
                        """,
                        (thread_id,),
                    ).fetchall()
                    for ar in arows:
                        rel = normalize_relative_path(str(ar["local_path"] or ""))
                        attachments.append(
                            {
                                "attachment_id": ar["attachment_id"],
                                "filename": str(ar["filename"] or ""),
                                "rel_path": rel,
                            }
                        )
                info["attachments"] = attachments
                messages: list[dict[str, Any]] = []
                if "community_message" in tables:
                    mcols = _columns(conn, "community_message")
                    body_col = "content" if "content" in mcols else "body" if "body" in mcols else None
                    if body_col:
                        mrows = conn.execute(
                            f'SELECT message_id, "{body_col}" AS content FROM community_message '
                            f"WHERE thread_id = ? ORDER BY message_id ASC LIMIT 100",
                            (thread_id,),
                        ).fetchall()
                        messages = [dict(mr) for mr in mrows]
                info["messages"] = messages
                return info

            if self.schema_kind == "odysseia_forum":
                tcols = _columns(conn, "thread")
                cond = "CAST(thread_id AS TEXT) = ?" if "thread_id" in tcols else "CAST(id AS TEXT) = ?"
                row = conn.execute(f"SELECT * FROM thread WHERE {cond}", (thread_id,)).fetchone()
                if not row:
                    return None
                info = dict(row)
                info["tags"] = []
                if {"tag", "thread_tag_link"} <= tables:
                    trows = conn.execute(
                        """
                        SELECT g.name FROM thread_tag_link l
                        JOIN tag g ON g.id = l.tag_id
                        WHERE l.thread_id = ?
                        ORDER BY g.name ASC
                        """,
                        (row["id"],),
                    ).fetchall()
                    info["tags"] = [str(tr[0]) for tr in trows]
                info["attachments"] = []
                info["messages"] = []
                return info

            return None
        finally:
            conn.close()
