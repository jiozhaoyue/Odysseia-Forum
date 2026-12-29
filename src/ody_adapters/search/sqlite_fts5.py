"""SQLite FTS5 SearchAdapter using pre-tokenized columns and native unicode61."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from ody_core.models import (
    AuthorRecord,
    ChannelMappingRule,
    SearchQuery,
    SearchResult,
    ThreadSummary,
)
from ody_core.ports import TokenizerAdapter
from ody_core.query_dsl import (
    parse_keywords,
    parse_range_string,
    parse_time_string,
    resolve_virtual_tags,
)
from ody_core.ranking import compute_ucb1_score


def _fts_quote(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


class SQLiteFTS5SearchAdapter:
    name = "sqlite_fts5"

    def __init__(
        self,
        db_path: str | Path,
        tokenizer: TokenizerAdapter,
        *,
        busy_timeout_ms: int = 10000,
    ) -> None:
        self.db_path = Path(db_path).expanduser().resolve()
        self.tokenizer = tokenizer
        self.busy_timeout_ms = busy_timeout_ms

    def _connect_ro(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            f"file:{self.db_path}?mode=ro",
            uri=True,
            timeout=self.busy_timeout_ms / 1000.0,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={int(self.busy_timeout_ms)}")
        return conn

    def search(
        self,
        query: SearchQuery,
        *,
        channel_mappings: dict[str, list[ChannelMappingRule]] | None = None,
        total_display_count: int = 1,
        exploration_factor: float = 1.0,
        strength_weight: float = 1.0,
        ucb_pool_size: int | None = None,
        available_tags_limit: int = 100,
    ) -> SearchResult:
        eff_channels, real_inc, real_exc, virtual_tags, ch_to_virtual = resolve_virtual_tags(
            channel_ids=query.channel_ids,
            include_tags=query.include_tags,
            exclude_tags=query.exclude_tags,
            channel_mappings=channel_mappings,
        )

        # If virtual tag resolution yields an empty intersection, return empty immediately.
        if query.channel_ids and not eff_channels:
            return SearchResult(
                total=0,
                limit=query.limit,
                offset=query.offset,
                virtual_tags=virtual_tags,
            )

        author_from_kw, inc_phrases, exc_from_kw, remaining_kw = parse_keywords(query.keywords or "")
        author_name = query.author_name or author_from_kw

        exclude_parts = list(exc_from_kw)
        if query.exclude_keywords:
            exclude_parts.extend(p.strip() for p in query.exclude_keywords.replace(",", " ").split() if p.strip())

        where: list[str] = ["1=1"]
        params: list[Any] = []

        if not query.include_deleted:
            where.append("t.is_deleted = 0")
        if query.guild_id and not eff_channels:
            where.append("t.guild_id = ?")
            params.append(query.guild_id)
        if eff_channels:
            ph = ",".join("?" for _ in eff_channels)
            where.append(f"t.channel_id IN ({ph})")
            params.extend(eff_channels)
        if query.include_authors:
            ph = ",".join("?" for _ in query.include_authors)
            where.append(f"t.author_id IN ({ph})")
            params.extend(query.include_authors)
        if query.exclude_authors:
            ph = ",".join("?" for _ in query.exclude_authors)
            where.append(f"t.author_id NOT IN ({ph})")
            params.extend(query.exclude_authors)
        if author_name:
            where.append(
                "EXISTS (SELECT 1 FROM authors a WHERE a.author_id = t.author_id "
                "AND (a.name LIKE ? OR a.global_name LIKE ? OR a.display_name LIKE ?))"
            )
            like = f"%{author_name}%"
            params.extend([like, like, like])
        if query.has_card:
            where.append("t.has_card = 1")
        if query.exclude_thread_ids:
            ph = ",".join("?" for _ in query.exclude_thread_ids)
            where.append(f"t.thread_id NOT IN ({ph})")
            params.extend(query.exclude_thread_ids)

        for col, raw_val, op in (
            ("t.created_at", query.created_after, ">="),
            ("t.created_at", query.created_before, "<="),
            ("t.last_active_at", query.active_after, ">="),
            ("t.last_active_at", query.active_before, "<="),
        ):
            dt = parse_time_string(raw_val)
            if dt is not None:
                where.append(f"{col} {op} ?")
                params.append(dt.isoformat())

        for col, rng in (
            ("t.reaction_count", query.reaction_count_range),
            ("t.reply_count", query.reply_count_range),
        ):
            if rng:
                min_v, max_v, min_op, max_op = parse_range_string(rng)
                where.append(f"{col} {min_op} ? AND {col} {max_op} ?")
                params.extend([min_v, max_v])

        if real_inc:
            ph = ",".join("?" for _ in real_inc)
            if query.tag_logic == "and":
                where.append(
                    f"(SELECT COUNT(DISTINCT tt.tag_name) FROM thread_tags tt "
                    f"WHERE tt.thread_id = t.thread_id AND tt.tag_name IN ({ph})) = ?"
                )
                params.extend(real_inc)
                params.append(len(set(real_inc)))
            else:
                where.append(
                    f"EXISTS (SELECT 1 FROM thread_tags tt "
                    f"WHERE tt.thread_id = t.thread_id AND tt.tag_name IN ({ph}))"
                )
                params.extend(real_inc)

        if real_exc:
            ph = ",".join("?" for _ in real_exc)
            where.append(
                f"NOT EXISTS (SELECT 1 FROM thread_tags tt "
                f"WHERE tt.thread_id = t.thread_id AND tt.tag_name IN ({ph}))"
            )
            params.extend(real_exc)

        fts_terms: list[str] = []
        if remaining_kw:
            for tok in self.tokenizer.tokenize_query(remaining_kw):
                fts_terms.append(_fts_quote(tok))
        for phrase in inc_phrases:
            phrase_tokens = self.tokenizer.tokenize_query(phrase)
            if phrase_tokens:
                fts_terms.append(" ".join(_fts_quote(tok) for tok in phrase_tokens))
            else:
                where.append("(t.title LIKE ? OR t.first_message_excerpt LIKE ?)")
                like = f"%{phrase}%"
                params.extend([like, like])

        if fts_terms:
            match_expr = " AND ".join(fts_terms)
            where.append("t.rowid IN (SELECT rowid FROM thread_fts WHERE thread_fts MATCH ?)")
            params.append(match_expr)

        for exc_kw in exclude_parts:
            where.append("t.title NOT LIKE ? AND t.first_message_excerpt NOT LIKE ?")
            like = f"%{exc_kw}%"
            params.extend([like, like])

        where_sql = " AND ".join(where)
        conn = self._connect_ro()
        try:
            total = int(
                conn.execute(f"SELECT COUNT(*) FROM threads t WHERE {where_sql}", params).fetchone()[0]
            )
            order_dir = "ASC" if query.sort_order == "asc" else "DESC"
            if query.sort_method == "comprehensive":
                # Fetch bounded candidate set and apply exact pure-domain UCB1 score (portable across SQLite/D1).
                pool_sql = (
                    f"""
                    SELECT t.*, a.name AS a_name, a.global_name AS a_global_name,
                           a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
                    FROM threads t
                    LEFT JOIN authors a ON a.author_id = t.author_id
                    WHERE {where_sql}
                    ORDER BY t.reaction_count DESC, t.last_active_at DESC
                    LIMIT ?
                    """
                    if ucb_pool_size
                    else f"""
                    SELECT t.*, a.name AS a_name, a.global_name AS a_global_name,
                           a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
                    FROM threads t
                    LEFT JOIN authors a ON a.author_id = t.author_id
                    WHERE {where_sql}
                    """
                )
                pool_params = [*params, max(int(ucb_pool_size), query.limit + query.offset)] if ucb_pool_size else params
                rows = conn.execute(pool_sql, pool_params).fetchall()
                scored = [
                    (
                        compute_ucb1_score(
                            reaction_count=int(r["reaction_count"] or 0),
                            display_count=int(r["display_count"] or 0),
                            total_display_count=total_display_count,
                            exploration_factor=exploration_factor,
                            strength_weight=strength_weight,
                        ),
                        r,
                    )
                    for r in rows
                ]
                scored.sort(key=lambda pair: (pair[0], str(pair[1]["thread_id"])), reverse=(order_dir == "DESC"))
                selected_rows = [r for _, r in scored[query.offset : query.offset + query.limit]]
            else:
                col_map = {
                    "created_at": "t.created_at",
                    "last_active": "t.last_active_at",
                    "reaction_count": "t.reaction_count",
                    "reply_count": "t.reply_count",
                    "updated_at": "t.updated_at",
                }
                order_col = col_map[query.sort_method]
                selected_rows = conn.execute(
                    f"""
                    SELECT t.*, a.name AS a_name, a.global_name AS a_global_name,
                           a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
                    FROM threads t
                    LEFT JOIN authors a ON a.author_id = t.author_id
                    WHERE {where_sql}
                    ORDER BY {order_col} {order_dir}, t.thread_id DESC
                    LIMIT ? OFFSET ?
                    """,
                    [*params, query.limit, query.offset],
                ).fetchall()

            results: list[ThreadSummary] = []
            for r in selected_rows:
                tid = str(r["thread_id"])
                tags = [
                    str(tr[0])
                    for tr in conn.execute(
                        "SELECT tag_name FROM thread_tags WHERE thread_id = ? ORDER BY tag_name ASC",
                        (tid,),
                    ).fetchall()
                ]
                author = (
                    AuthorRecord(
                        author_id=str(r["author_id"]),
                        name=str(r["a_name"] or ""),
                        global_name=r["a_global_name"],
                        display_name=str(r["a_display_name"] or ""),
                        avatar_url=r["a_avatar_url"],
                    )
                    if r["author_id"] and (r["a_name"] is not None or r["a_display_name"] is not None)
                    else None
                )
                results.append(
                    ThreadSummary(
                        thread_id=tid,
                        guild_id=str(r["guild_id"] or ""),
                        channel_id=str(r["channel_id"] or ""),
                        title=str(r["title"] or ""),
                        author=author,
                        created_at=r["created_at"],
                        last_active_at=r["last_active_at"],
                        reaction_count=int(r["reaction_count"] or 0),
                        reply_count=int(r["reply_count"] or 0),
                        display_count=int(r["display_count"] or 0),
                        first_message_excerpt=str(r["first_message_excerpt"] or ""),
                        thumbnail_urls=json.loads(r["thumbnail_urls_json"] or "[]"),
                        cover_key=r["cover_key"],
                        tags=tags,
                        virtual_tags=ch_to_virtual.get(str(r["channel_id"] or ""), []),
                        has_card=bool(r["has_card"]),
                        is_rebuild=bool(r["is_rebuild"]),
                        rebuild_status=str(r["rebuild_status"] or "normal"),
                        is_deleted=bool(r["is_deleted"]),
                    )
                )

            available_tags: list[str] = list(virtual_tags)
            if eff_channels:
                ph = ",".join("?" for _ in eff_channels)
                trows = conn.execute(
                    f"""
                    SELECT DISTINCT tt.tag_name
                    FROM thread_tags tt
                    JOIN threads t ON t.thread_id = tt.thread_id
                    WHERE t.channel_id IN ({ph}) AND t.is_deleted = 0
                    ORDER BY tt.tag_name ASC
                    LIMIT ?
                    """,
                    [*eff_channels, max(1, int(available_tags_limit))],
                ).fetchall()
                seen = set(available_tags)
                for tr in trows:
                    name = str(tr[0])
                    if name not in seen:
                        seen.add(name)
                        available_tags.append(name)

            return SearchResult(
                total=total,
                limit=query.limit,
                offset=query.offset,
                results=results,
                available_tags=available_tags,
                virtual_tags=virtual_tags,
            )
        finally:
            conn.close()

    def get_detail(self, thread_id: str) -> dict[str, Any] | None:
        conn = self._connect_ro()
        try:
            row = conn.execute(
                """
                SELECT t.*, a.name AS a_name, a.global_name AS a_global_name,
                       a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
                FROM threads t
                LEFT JOIN authors a ON a.author_id = t.author_id
                WHERE t.thread_id = ?
                """,
                (str(thread_id),),
            ).fetchone()
            if not row:
                return None
            tags = [
                str(tr[0])
                for tr in conn.execute(
                    "SELECT tag_name FROM thread_tags WHERE thread_id = ? ORDER BY tag_name ASC",
                    (str(thread_id),),
                ).fetchall()
            ]
            attachments = [
                dict(ar)
                for ar in conn.execute(
                    "SELECT * FROM attachments_meta WHERE thread_id = ? ORDER BY attachment_id ASC",
                    (str(thread_id),),
                ).fetchall()
            ]
            return {
                "thread_id": str(row["thread_id"]),
                "guild_id": str(row["guild_id"] or ""),
                "channel_id": str(row["channel_id"] or ""),
                "title": str(row["title"] or ""),
                "author": {
                    "author_id": str(row["author_id"]),
                    "name": str(row["a_name"] or ""),
                    "global_name": row["a_global_name"],
                    "display_name": str(row["a_display_name"] or ""),
                    "avatar_url": row["a_avatar_url"],
                }
                if row["author_id"]
                else None,
                "first_message_content": str(row["first_message_content"] or ""),
                "first_message_excerpt": str(row["first_message_excerpt"] or ""),
                "created_at": row["created_at"],
                "last_active_at": row["last_active_at"],
                "reaction_count": int(row["reaction_count"] or 0),
                "reply_count": int(row["reply_count"] or 0),
                "display_count": int(row["display_count"] or 0),
                "thumbnail_urls": json.loads(row["thumbnail_urls_json"] or "[]"),
                "cover_key": row["cover_key"],
                "cover_status": row["cover_status"],
                "has_card": bool(row["has_card"]),
                "card_meta": json.loads(row["card_meta_json"] or "{}"),
                "is_rebuild": bool(row["is_rebuild"]),
                "rebuild_status": row["rebuild_status"],
                "is_deleted": bool(row["is_deleted"]),
                "tags": tags,
                "attachments": attachments,
            }
        finally:
            conn.close()
