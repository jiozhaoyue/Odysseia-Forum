"""PostgreSQL tsvector/GIN SearchAdapter consuming pre-tokenized columns."""

from __future__ import annotations

import json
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


def _connect_pg(dsn: str) -> Any:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise RuntimeError(
            "postgres_fts adapter requires optional dependency: pip install 'odysseia-indexer[postgres]'"
        ) from exc
    return psycopg.connect(dsn, row_factory=dict_row, autocommit=True)


def _decode_json(val: Any, default: Any) -> Any:
    if val is None:
        return default
    if isinstance(val, (dict, list)):
        return val
    return json.loads(val)


def build_pg_tsquery_text(tokens: list[str]) -> str:
    """Safely join pre-tokenized terms into an AND tsquery expression."""
    cleaned = [t.replace("'", "").replace(":", "").replace("&", "").replace("|", "").replace("!", "") for t in tokens]
    cleaned = [t.strip() for t in cleaned if t.strip()]
    return " & ".join(cleaned)


class PostgresFTSSearchAdapter:
    name = "postgres_fts"

    def __init__(self, dsn: str, tokenizer: TokenizerAdapter, *, connection: Any = None) -> None:
        self.dsn = dsn
        self.tokenizer = tokenizer
        self._conn = connection if connection is not None else _connect_pg(dsn)

    def search(
        self,
        query: SearchQuery,
        *,
        channel_mappings: dict[str, list[ChannelMappingRule]] | None = None,
        total_display_count: int = 1,
        exploration_factor: float = 1.0,
        strength_weight: float = 1.0,
    ) -> SearchResult:
        eff_channels, real_inc, real_exc, virtual_tags, ch_to_virtual = resolve_virtual_tags(
            channel_ids=query.channel_ids,
            include_tags=query.include_tags,
            exclude_tags=query.exclude_tags,
            channel_mappings=channel_mappings,
        )
        if query.channel_ids and not eff_channels:
            return SearchResult(
                total=0, limit=query.limit, offset=query.offset, virtual_tags=virtual_tags
            )

        author_from_kw, inc_phrases, exc_from_kw, remaining_kw = parse_keywords(query.keywords or "")
        author_name = query.author_name or author_from_kw
        exclude_parts = list(exc_from_kw)
        if query.exclude_keywords:
            exclude_parts.extend(p.strip() for p in query.exclude_keywords.replace(",", " ").split() if p.strip())

        where: list[str] = ["1=1"]
        params: list[Any] = []

        if not query.include_deleted:
            where.append("t.is_deleted = FALSE")
        if query.guild_id and not eff_channels:
            where.append("t.guild_id = %s")
            params.append(query.guild_id)
        if eff_channels:
            where.append("t.channel_id = ANY(%s)")
            params.append(eff_channels)
        if query.include_authors:
            where.append("t.author_id = ANY(%s)")
            params.append(query.include_authors)
        if query.exclude_authors:
            where.append("NOT (t.author_id = ANY(%s))")
            params.append(query.exclude_authors)
        if author_name:
            where.append(
                "EXISTS (SELECT 1 FROM authors a WHERE a.author_id = t.author_id "
                "AND (a.name ILIKE %s OR a.global_name ILIKE %s OR a.display_name ILIKE %s))"
            )
            like = f"%{author_name}%"
            params.extend([like, like, like])
        if query.has_card:
            where.append("t.has_card = TRUE")
        if query.exclude_thread_ids:
            where.append("NOT (t.thread_id = ANY(%s))")
            params.append(query.exclude_thread_ids)

        for col, raw_val, op in (
            ("t.created_at", query.created_after, ">="),
            ("t.created_at", query.created_before, "<="),
            ("t.last_active_at", query.active_after, ">="),
            ("t.last_active_at", query.active_before, "<="),
        ):
            dt = parse_time_string(raw_val)
            if dt is not None:
                where.append(f"{col} {op} %s")
                params.append(dt.isoformat())

        for col, rng in (
            ("t.reaction_count", query.reaction_count_range),
            ("t.reply_count", query.reply_count_range),
        ):
            if rng:
                min_v, max_v, min_op, max_op = parse_range_string(rng)
                where.append(f"{col} {min_op} %s AND {col} {max_op} %s")
                params.extend([min_v, max_v])

        if real_inc:
            if query.tag_logic == "and":
                where.append(
                    "(SELECT COUNT(DISTINCT tt.tag_name) FROM thread_tags tt "
                    "WHERE tt.thread_id = t.thread_id AND tt.tag_name = ANY(%s)) = %s"
                )
                params.extend([real_inc, len(set(real_inc))])
            else:
                where.append(
                    "EXISTS (SELECT 1 FROM thread_tags tt "
                    "WHERE tt.thread_id = t.thread_id AND tt.tag_name = ANY(%s))"
                )
                params.append(real_inc)
        if real_exc:
            where.append(
                "NOT EXISTS (SELECT 1 FROM thread_tags tt "
                "WHERE tt.thread_id = t.thread_id AND tt.tag_name = ANY(%s))"
            )
            params.append(real_exc)

        query_tokens: list[str] = []
        if remaining_kw:
            query_tokens.extend(self.tokenizer.tokenize_query(remaining_kw))
        for phrase in inc_phrases:
            pt = self.tokenizer.tokenize_query(phrase)
            if pt:
                query_tokens.extend(pt)
            else:
                where.append("(t.title ILIKE %s OR t.first_message_excerpt ILIKE %s)")
                like = f"%{phrase}%"
                params.extend([like, like])

        tsq = build_pg_tsquery_text(query_tokens)
        if tsq:
            where.append("t.search_vec @@ to_tsquery('simple', %s)")
            params.append(tsq)

        for exc_kw in exclude_parts:
            where.append("t.title NOT ILIKE %s AND t.first_message_excerpt NOT ILIKE %s")
            like = f"%{exc_kw}%"
            params.extend([like, like])

        where_sql = " AND ".join(where)
        with self._conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) AS cnt FROM threads t WHERE {where_sql}", params)
            total = int(cur.fetchone()["cnt"])
            order_dir = "ASC" if query.sort_order == "asc" else "DESC"

            if query.sort_method == "comprehensive":
                cur.execute(
                    f"""
                    SELECT t.*, a.name AS a_name, a.global_name AS a_global_name,
                           a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
                    FROM threads t
                    LEFT JOIN authors a ON a.author_id = t.author_id
                    WHERE {where_sql}
                    """,
                    params,
                )
                rows = cur.fetchall()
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
                selected = [r for _, r in scored[query.offset : query.offset + query.limit]]
            else:
                col_map = {
                    "created_at": "t.created_at",
                    "last_active": "t.last_active_at",
                    "reaction_count": "t.reaction_count",
                    "reply_count": "t.reply_count",
                    "updated_at": "t.updated_at",
                }
                cur.execute(
                    f"""
                    SELECT t.*, a.name AS a_name, a.global_name AS a_global_name,
                           a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
                    FROM threads t
                    LEFT JOIN authors a ON a.author_id = t.author_id
                    WHERE {where_sql}
                    ORDER BY {col_map[query.sort_method]} {order_dir}, t.thread_id DESC
                    LIMIT %s OFFSET %s
                    """,
                    [*params, query.limit, query.offset],
                )
                selected = cur.fetchall()

            results: list[ThreadSummary] = []
            for r in selected:
                tid = str(r["thread_id"])
                cur.execute(
                    "SELECT tag_name FROM thread_tags WHERE thread_id = %s ORDER BY tag_name ASC",
                    (tid,),
                )
                tags = [str(tr["tag_name"]) for tr in cur.fetchall()]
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
                        thumbnail_urls=_decode_json(r["thumbnail_urls_json"], []),
                        cover_key=r["cover_key"],
                        tags=tags,
                        virtual_tags=ch_to_virtual.get(str(r["channel_id"] or ""), []),
                        has_card=bool(r["has_card"]),
                        is_rebuild=bool(r["is_rebuild"]),
                        rebuild_status=str(r["rebuild_status"] or "normal"),
                        is_deleted=bool(r["is_deleted"]),
                    )
                )

            available_tags = list(virtual_tags)
            if eff_channels:
                cur.execute(
                    """
                    SELECT DISTINCT tt.tag_name
                    FROM thread_tags tt
                    JOIN threads t ON t.thread_id = tt.thread_id
                    WHERE t.channel_id = ANY(%s) AND t.is_deleted = FALSE
                    ORDER BY tt.tag_name ASC
                    """,
                    (eff_channels,),
                )
                seen = set(available_tags)
                for tr in cur.fetchall():
                    name = str(tr["tag_name"])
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

    def get_detail(self, thread_id: str) -> dict[str, Any] | None:
        with self._conn.cursor() as cur:
            cur.execute(
                """
                SELECT t.*, a.name AS a_name, a.global_name AS a_global_name,
                       a.display_name AS a_display_name, a.avatar_url AS a_avatar_url
                FROM threads t
                LEFT JOIN authors a ON a.author_id = t.author_id
                WHERE t.thread_id = %s
                """,
                (str(thread_id),),
            )
            row = cur.fetchone()
            if not row:
                return None
            cur.execute(
                "SELECT tag_name FROM thread_tags WHERE thread_id = %s ORDER BY tag_name ASC",
                (str(thread_id),),
            )
            tags = [str(tr["tag_name"]) for tr in cur.fetchall()]
            cur.execute(
                "SELECT * FROM attachments_meta WHERE thread_id = %s ORDER BY attachment_id ASC",
                (str(thread_id),),
            )
            attachments = [dict(ar) for ar in cur.fetchall()]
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
            "thumbnail_urls": _decode_json(row["thumbnail_urls_json"], []),
            "cover_key": row["cover_key"],
            "cover_status": row["cover_status"],
            "has_card": bool(row["has_card"]),
            "card_meta": _decode_json(row["card_meta_json"], {}),
            "is_rebuild": bool(row["is_rebuild"]),
            "rebuild_status": row["rebuild_status"],
            "is_deleted": bool(row["is_deleted"]),
            "tags": tags,
            "attachments": attachments,
        }

    def close(self) -> None:
        self._conn.close()
