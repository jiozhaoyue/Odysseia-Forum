"""Canonical SQLite full-archive store (messages, pins, cards, versions, reviews, shortlist, jobs)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from ody_core.archive import normalize_asset_path, reconcile_counts
from ody_core.models import utc_now_iso

ARCHIVE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS archive_meta (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_ms INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS thread_messages (
    message_id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL,
    channel_id TEXT NOT NULL DEFAULT '',
    author_id TEXT NOT NULL DEFAULT '',
    author_name TEXT NOT NULL DEFAULT '',
    author_display TEXT NOT NULL DEFAULT '',
    author_is_bot INTEGER NOT NULL DEFAULT 0,
    ts_ms INTEGER NOT NULL DEFAULT 0,
    edited_ms INTEGER NOT NULL DEFAULT 0,
    content TEXT NOT NULL DEFAULT '',
    attachments_json TEXT NOT NULL DEFAULT '[]',
    embeds_json TEXT NOT NULL DEFAULT '[]',
    stickers_json TEXT NOT NULL DEFAULT '[]',
    reactions_json TEXT NOT NULL DEFAULT '[]',
    is_pinned INTEGER NOT NULL DEFAULT 0,
    msg_type INTEGER NOT NULL DEFAULT 0,
    ref_message_id TEXT,
    ref_channel_id TEXT,
    has_attachment INTEGER NOT NULL DEFAULT 0,
    has_embed INTEGER NOT NULL DEFAULT 0,
    raw_json TEXT,
    fetched_ms INTEGER NOT NULL DEFAULT 0,
    is_op INTEGER NOT NULL DEFAULT 0,
    author_tag TEXT
);
CREATE INDEX IF NOT EXISTS idx_tm_thread ON thread_messages(thread_id, message_id);
CREATE INDEX IF NOT EXISTS idx_tm_author ON thread_messages(author_id);
CREATE INDEX IF NOT EXISTS idx_tm_attach ON thread_messages(thread_id, has_attachment);

CREATE TABLE IF NOT EXISTS thread_pins (
    thread_id TEXT NOT NULL,
    message_id TEXT NOT NULL,
    ts_ms INTEGER NOT NULL DEFAULT 0,
    author_name TEXT NOT NULL DEFAULT '',
    content TEXT NOT NULL DEFAULT '',
    fetched_ms INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (thread_id, message_id)
);
CREATE INDEX IF NOT EXISTS idx_tp_thread ON thread_pins(thread_id);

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
CREATE INDEX IF NOT EXISTS idx_cards_status ON cards(status);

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
CREATE INDEX IF NOT EXISTS idx_cv_thread_latest ON card_versions(thread_id, is_latest);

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
CREATE INDEX IF NOT EXISTS idx_reviews_lane_verdict ON reviews(lane, verdict, rank_score DESC);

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

CREATE TABLE IF NOT EXISTS crawl_jobs (
    job_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'pending',
    cursor TEXT,
    pages INTEGER NOT NULL DEFAULT 0,
    fetched INTEGER NOT NULL DEFAULT 0,
    expected INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    started_ms INTEGER NOT NULL DEFAULT 0,
    updated_ms INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_crawl_jobs_state ON crawl_jobs(state, kind);

CREATE TABLE IF NOT EXISTS archive_ledger (
    target_key TEXT PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'unread',
    learned TEXT NOT NULL DEFAULT '',
    updated_ms INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS crawl_run_log (
    id INTEGER PRIMARY KEY,
    ts_ms INTEGER NOT NULL DEFAULT 0,
    level TEXT NOT NULL DEFAULT '',
    scope TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_crawl_run_log_ts ON crawl_run_log(ts_ms DESC);
"""


def _open_readonly(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(db_path.resolve()))}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


class SQLiteArchiveStore:
    """Manages full local archive tables alongside canonical Odysseia index tables."""

    def __init__(self, db_path: str | Path, *, read_only: bool = False) -> None:
        self.db_path = Path(db_path).expanduser().resolve()
        self.read_only = read_only
        if read_only:
            uri = f"file:{quote(str(self.db_path))}?mode=ro"
            self._conn = sqlite3.connect(uri, uri=True, check_same_thread=False)
        else:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.db_path), timeout=60.0, check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA temp_store=MEMORY")
        self._conn.row_factory = sqlite3.Row

    def close(self) -> None:
        self._conn.close()

    def migrate(self) -> None:
        if self.read_only:
            raise RuntimeError("Cannot migrate read-only archive connection")
        self._conn.executescript(ARCHIVE_SCHEMA_SQL)
        self._conn.commit()

    def summary(self) -> dict[str, int]:
        tables = [
            "archive_meta",
            "thread_messages",
            "thread_pins",
            "cards",
            "card_versions",
            "reviews",
            "shortlist",
            "crawl_jobs",
            "archive_ledger",
            "crawl_run_log",
        ]
        out: dict[str, int] = {}
        for tbl in tables:
            if _table_exists(self._conn, tbl):
                row = self._conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()
                out[tbl] = int(row[0]) if row else 0
            else:
                out[tbl] = 0
        return out

    def upsert_messages(self, messages: list[dict[str, Any]]) -> int:
        if not messages:
            return 0
        sql = """
            INSERT OR REPLACE INTO thread_messages (
                message_id, thread_id, channel_id, author_id, author_name, author_display,
                author_is_bot, ts_ms, edited_ms, content, attachments_json, embeds_json,
                stickers_json, reactions_json, is_pinned, msg_type, ref_message_id,
                ref_channel_id, has_attachment, has_embed, raw_json, fetched_ms, is_op, author_tag
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """
        rows = [
            (
                str(m["message_id"]),
                str(m["thread_id"]),
                str(m.get("channel_id") or ""),
                str(m.get("author_id") or ""),
                str(m.get("author_name") or ""),
                str(m.get("author_display") or ""),
                int(bool(m.get("author_is_bot", 0))),
                int(m.get("ts_ms") or 0),
                int(m.get("edited_ms") or 0),
                str(m.get("content") or ""),
                str(m.get("attachments_json") or "[]"),
                str(m.get("embeds_json") or "[]"),
                str(m.get("stickers_json") or "[]"),
                str(m.get("reactions_json") or "[]"),
                int(bool(m.get("is_pinned", 0))),
                int(m.get("msg_type") or 0),
                m.get("ref_message_id"),
                m.get("ref_channel_id"),
                int(bool(m.get("has_attachment", 0))),
                int(bool(m.get("has_embed", 0))),
                m.get("raw_json"),
                int(m.get("fetched_ms") or 0),
                int(bool(m.get("is_op", 0))),
                m.get("author_tag"),
            )
            for m in messages
        ]
        with self._conn:
            self._conn.executemany(sql, rows)
        return len(rows)

    def upsert_pins(self, pins: list[dict[str, Any]]) -> int:
        if not pins:
            return 0
        sql = """
            INSERT OR REPLACE INTO thread_pins (
                thread_id, message_id, ts_ms, author_name, content, fetched_ms
            ) VALUES (?, ?, ?, ?, ?, ?)
        """
        rows = [
            (
                str(p["thread_id"]),
                str(p["message_id"]),
                int(p.get("ts_ms") or 0),
                str(p.get("author_name") or ""),
                str(p.get("content") or ""),
                int(p.get("fetched_ms") or 0),
            )
            for p in pins
        ]
        with self._conn:
            self._conn.executemany(sql, rows)
        return len(rows)

    def import_from_crawler_db(
        self, source_db: str | Path, *, batch_size: int = 10_000
    ) -> dict[str, Any]:
        """Stream all 10 full-archive tables from ody.sqlite3 with 1:1 count verification."""
        self.migrate()
        src_path = Path(source_db).expanduser().resolve()
        if not src_path.is_file():
            raise FileNotFoundError(f"Source crawler DB not found: {src_path}")

        src = _open_readonly(src_path)
        source_counts: dict[str, int] = {}
        try:
            def _count(tbl: str) -> int:
                if not _table_exists(src, tbl):
                    return 0
                return int(src.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])

            # 1. meta -> archive_meta
            source_counts["archive_meta"] = _count("meta")
            if source_counts["archive_meta"]:
                rows = [
                    (str(r["key"]), str(r["value"] or ""), int(r["updated_ms"] or 0))
                    for r in src.execute("SELECT key, value, updated_ms FROM meta")
                ]
                with self._conn:
                    self._conn.executemany(
                        "INSERT OR REPLACE INTO archive_meta (key, value, updated_ms) VALUES (?, ?, ?)",
                        rows,
                    )

            # 2. pins -> thread_pins
            source_counts["thread_pins"] = _count("pins")
            if source_counts["thread_pins"]:
                rows = [
                    (
                        str(r["thread_id"]),
                        str(r["message_id"]),
                        int(r["ts_ms"] or 0),
                        str(r["author_name"] or ""),
                        str(r["content"] or ""),
                        int(r["fetched_ms"] or 0),
                    )
                    for r in src.execute(
                        "SELECT thread_id, message_id, ts_ms, author_name, content, fetched_ms FROM pins"
                    )
                ]
                with self._conn:
                    self._conn.executemany(
                        "INSERT OR REPLACE INTO thread_pins (thread_id, message_id, ts_ms, author_name, content, fetched_ms) VALUES (?, ?, ?, ?, ?, ?)",
                        rows,
                    )

            # 3. cards -> cards (with normalized POSIX asset_rel_path)
            source_counts["cards"] = _count("cards")
            if source_counts["cards"]:
                rows = [
                    (
                        str(r["thread_id"]),
                        str(r["folder"] or ""),
                        normalize_asset_path(str(r["folder"] or "")),
                        str(r["card_name"] or ""),
                        str(r["status"] or "pending"),
                        normalize_asset_path(str(r["png_path"] or "")),
                        normalize_asset_path(str(r["json_path"] or "")),
                        int(r["json_bytes"] or 0),
                        str(r["download_cmd"] or ""),
                        str(r["passwords"] or ""),
                        str(r["notes"] or ""),
                        int(r["updated_ms"] or 0),
                    )
                    for r in src.execute("SELECT * FROM cards")
                ]
                with self._conn:
                    self._conn.executemany(
                        """INSERT OR REPLACE INTO cards (
                            thread_id, folder, asset_rel_path, card_name, status, png_path,
                            json_path, json_bytes, download_cmd, passwords, notes, updated_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        rows,
                    )

            # 4. card_versions -> card_versions
            source_counts["card_versions"] = _count("card_versions")
            if source_counts["card_versions"]:
                rows = [
                    (
                        str(r["thread_id"]),
                        str(r["version_key"]),
                        str(r["label"] or ""),
                        str(r["filename"] or ""),
                        str(r["url"] or ""),
                        str(r["sha256"] or ""),
                        int(r["size"] or 0),
                        int(r["is_latest"] or 0),
                        str(r["state"] or "known"),
                        normalize_asset_path(str(r["saved_path"] or "")),
                        int(r["fetched_ms"] or 0),
                    )
                    for r in src.execute("SELECT * FROM card_versions")
                ]
                with self._conn:
                    self._conn.executemany(
                        """INSERT OR REPLACE INTO card_versions (
                            thread_id, version_key, label, filename, url, sha256,
                            size, is_latest, state, saved_path, fetched_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        rows,
                    )

            # 5. reviews -> reviews
            source_counts["reviews"] = _count("reviews")
            if source_counts["reviews"]:
                rows = [
                    (
                        str(r["thread_id"]),
                        str(r["lane"] or ""),
                        float(r["rank_score"] or 0.0),
                        str(r["verdict"] or ""),
                        str(r["reason"] or ""),
                        str(r["obtain"] or ""),
                        str(r["obtain_note"] or ""),
                        int(r["fit_original"] or 0),
                        int(r["fit_nsfw"] or 0),
                        int(r["fit_malelead"] or 0),
                        int(r["fit_harem"] or 0),
                        int(r["fit_score"] or 0),
                        int(r["has_worldbook"] or 0),
                        int(r["has_greeting"] or 0),
                        int(r["has_frontend"] or 0),
                        int(r["has_art"] or 0),
                        int(r["substance"] or 0),
                        int(r["floors_seen"] or 0),
                        int(r["floors_total"] or 0),
                        str(r["evidence"] or ""),
                        normalize_asset_path(str(r["report_path"] or "")),
                        int(r["updated_ms"] or 0),
                    )
                    for r in src.execute("SELECT * FROM reviews")
                ]
                with self._conn:
                    self._conn.executemany(
                        """INSERT OR REPLACE INTO reviews (
                            thread_id, lane, rank_score, verdict, reason, obtain, obtain_note,
                            fit_original, fit_nsfw, fit_malelead, fit_harem, fit_score,
                            has_worldbook, has_greeting, has_frontend, has_art, substance,
                            floors_seen, floors_total, evidence, report_path, updated_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        rows,
                    )

            # 6. shortlist -> shortlist
            source_counts["shortlist"] = _count("shortlist")
            if source_counts["shortlist"]:
                rows = [
                    (
                        str(r["lane"]),
                        int(r["rank"] or 0),
                        str(r["thread_id"]),
                        str(r["title"] or ""),
                        str(r["verdict"] or ""),
                        float(r["score"] or 0.0),
                        str(r["note"] or ""),
                        int(r["updated_ms"] or 0),
                    )
                    for r in src.execute("SELECT * FROM shortlist")
                ]
                with self._conn:
                    self._conn.executemany(
                        """INSERT OR REPLACE INTO shortlist (
                            lane, rank, thread_id, title, verdict, score, note, updated_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        rows,
                    )

            # 7. jobs -> crawl_jobs
            source_counts["crawl_jobs"] = _count("jobs")
            if source_counts["crawl_jobs"]:
                rows = [
                    (
                        str(r["job_id"]),
                        str(r["kind"] or ""),
                        str(r["target"] or ""),
                        str(r["state"] or "pending"),
                        r["cursor"],
                        int(r["pages"] or 0),
                        int(r["fetched"] or 0),
                        int(r["expected"] or 0),
                        r["last_error"],
                        int(r["started_ms"] or 0),
                        int(r["updated_ms"] or 0),
                    )
                    for r in src.execute("SELECT * FROM jobs")
                ]
                with self._conn:
                    self._conn.executemany(
                        """INSERT OR REPLACE INTO crawl_jobs (
                            job_id, kind, target, state, cursor, pages, fetched, expected,
                            last_error, started_ms, updated_ms
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        rows,
                    )

            # 8. ledger -> archive_ledger
            source_counts["archive_ledger"] = _count("ledger")
            if source_counts["archive_ledger"]:
                rows = [
                    (
                        str(r["target_key"]),
                        str(r["kind"] or ""),
                        normalize_asset_path(str(r["path"] or "")),
                        str(r["status"] or "unread"),
                        str(r["learned"] or ""),
                        int(r["updated_ms"] or 0),
                    )
                    for r in src.execute("SELECT * FROM ledger")
                ]
                with self._conn:
                    self._conn.executemany(
                        """INSERT OR REPLACE INTO archive_ledger (
                            target_key, kind, path, status, learned, updated_ms
                        ) VALUES (?, ?, ?, ?, ?, ?)""",
                        rows,
                    )

            # 9. run_log -> crawl_run_log
            source_counts["crawl_run_log"] = _count("run_log")
            if source_counts["crawl_run_log"]:
                rows = [
                    (
                        int(r["id"]),
                        int(r["ts_ms"] or 0),
                        str(r["level"] or ""),
                        str(r["scope"] or ""),
                        str(r["target"] or ""),
                        str(r["message"] or ""),
                    )
                    for r in src.execute("SELECT id, ts_ms, level, scope, target, message FROM run_log")
                ]
                with self._conn:
                    self._conn.executemany(
                        """INSERT OR REPLACE INTO crawl_run_log (
                            id, ts_ms, level, scope, target, message
                        ) VALUES (?, ?, ?, ?, ?, ?)""",
                        rows,
                    )

            # 10. messages -> thread_messages (streamed in batches for 1.55M rows)
            source_counts["thread_messages"] = _count("messages")
            if source_counts["thread_messages"]:
                msg_sql = """
                    INSERT OR REPLACE INTO thread_messages (
                        message_id, thread_id, channel_id, author_id, author_name, author_display,
                        author_is_bot, ts_ms, edited_ms, content, attachments_json, embeds_json,
                        stickers_json, reactions_json, is_pinned, msg_type, ref_message_id,
                        ref_channel_id, has_attachment, has_embed, raw_json, fetched_ms, is_op, author_tag
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """
                cur = src.execute(
                    """SELECT message_id, thread_id, channel_id, author_id, author_name, author_display,
                              author_is_bot, ts_ms, edited_ms, content, attachments_json, embeds_json,
                              stickers_json, reactions_json, is_pinned, msg_type, ref_message_id,
                              ref_channel_id, has_attachment, has_embed, raw_json, fetched_ms, is_op, author_tag
                       FROM messages"""
                )
                while True:
                    chunk = cur.fetchmany(batch_size)
                    if not chunk:
                        break
                    batch = [
                        (
                            str(r[0]),
                            str(r[1]),
                            str(r[2] or ""),
                            str(r[3] or ""),
                            str(r[4] or ""),
                            str(r[5] or ""),
                            int(r[6] or 0),
                            int(r[7] or 0),
                            int(r[8] or 0),
                            str(r[9] or ""),
                            str(r[10] or "[]"),
                            str(r[11] or "[]"),
                            str(r[12] or "[]"),
                            str(r[13] or "[]"),
                            int(r[14] or 0),
                            int(r[15] or 0),
                            r[16],
                            r[17],
                            int(r[18] or 0),
                            int(r[19] or 0),
                            r[20],
                            int(r[21] or 0),
                            int(r[22] or 0),
                            r[23],
                        )
                        for r in chunk
                    ]
                    with self._conn:
                        self._conn.executemany(msg_sql, batch)
        finally:
            src.close()

        target_counts = self.summary()
        return reconcile_counts(source_counts, target_counts)

    def export_git_archive(self, output_dir: str | Path) -> dict[str, int]:
        """Export deterministic, diffable pure-text JSON files for Git and Google Drive sync."""
        out = Path(output_dir).expanduser().resolve()
        out.mkdir(parents=True, exist_ok=True)
        exports: list[tuple[str, str, str]] = [
            ("cards", "cards.json", "SELECT * FROM cards ORDER BY thread_id ASC"),
            ("card_versions", "card_versions.json", "SELECT * FROM card_versions ORDER BY thread_id ASC, version_key ASC"),
            ("reviews", "reviews.json", "SELECT * FROM reviews ORDER BY lane ASC, rank_score DESC, thread_id ASC"),
            ("shortlist", "shortlist.json", "SELECT * FROM shortlist ORDER BY lane ASC, rank ASC, thread_id ASC"),
            ("thread_pins", "pins.json", "SELECT * FROM thread_pins ORDER BY thread_id ASC, ts_ms ASC, message_id ASC"),
            ("archive_ledger", "ledger.json", "SELECT * FROM archive_ledger ORDER BY target_key ASC"),
        ]
        counts: dict[str, int] = {}
        for key, filename, query in exports:
            if not _table_exists(self._conn, key):
                counts[key] = 0
                continue
            rows = [dict(r) for r in self._conn.execute(query)]
            (out / filename).write_text(
                json.dumps(rows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            counts[key] = len(rows)

        if _table_exists(self._conn, "threads"):
            trows = [
                dict(r)
                for r in self._conn.execute(
                    """SELECT thread_id, guild_id, channel_id, author_id, title,
                              first_message_excerpt, created_at, last_active_at,
                              reaction_count, reply_count, has_card, is_deleted
                       FROM threads ORDER BY thread_id ASC"""
                )
            ]
            (out / "threads_index.json").write_text(
                json.dumps(trows, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            counts["threads"] = len(trows)

        summary = self.summary()
        manifest = {
            "schema": "odysseia-git-archive-v1",
            "exported_at": utc_now_iso(),
            "exported_counts": counts,
            "local_full_db_counts": summary,
        }
        (out / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return counts

    def _safe_count(self, table: str, where_sql: str = "", params: list[Any] | None = None) -> int:
        if not _table_exists(self._conn, table):
            return 0
        row = self._conn.execute(f"SELECT COUNT(*) FROM {table} {where_sql}", params or []).fetchone()
        return int(row[0]) if row else 0

    def api_summary(self) -> dict[str, int]:
        return {
            "threads": self._safe_count("threads", "WHERE is_deleted = 0"),
            "cards": self._safe_count("cards"),
            "card_versions": self._safe_count("card_versions"),
            "reviews": self._safe_count("reviews"),
            "shortlist": self._safe_count("shortlist"),
            "pins": self._safe_count("thread_pins"),
        }

    def list_cards(
        self, *, status: str | None = None, q: str | None = None, limit: int = 100, offset: int = 0
    ) -> dict[str, Any]:
        lim = max(1, min(500, int(limit)))
        off = max(0, int(offset))
        if not _table_exists(self._conn, "cards"):
            return {"items": [], "total": 0, "limit": lim, "offset": off}
        where: list[str] = []
        params: list[Any] = []
        if status:
            where.append("status = ?")
            params.append(status.strip())
        if q:
            like = f"%{q.strip()}%"
            where.append("(card_name LIKE ? OR notes LIKE ? OR asset_rel_path LIKE ?)")
            params.extend([like, like, like])
        where_sql = f"WHERE {' AND '.join(where)}" if where else ""
        total = self._safe_count("cards", where_sql, params)
        rows = self._conn.execute(
            f"SELECT * FROM cards {where_sql} ORDER BY updated_ms DESC LIMIT ? OFFSET ?",
            [*params, lim, off],
        ).fetchall()
        return {"items": [dict(r) for r in rows], "total": total, "limit": lim, "offset": off}

    def list_reviews(
        self, *, lane: str | None = None, verdict: str | None = None, limit: int = 100, offset: int = 0
    ) -> dict[str, Any]:
        lim = max(1, min(500, int(limit)))
        off = max(0, int(offset))
        if not _table_exists(self._conn, "reviews"):
            return {"items": [], "total": 0, "limit": lim, "offset": off}
        where: list[str] = []
        params: list[Any] = []
        if lane:
            where.append("lane = ?")
            params.append(lane.strip())
        if verdict:
            where.append("verdict = ?")
            params.append(verdict.strip())
        where_sql = f"WHERE {' AND '.join(where)}" if where else ""
        total = self._safe_count("reviews", where_sql, params)
        rows = self._conn.execute(
            f"SELECT * FROM reviews {where_sql} ORDER BY rank_score DESC LIMIT ? OFFSET ?",
            [*params, lim, off],
        ).fetchall()
        return {"items": [dict(r) for r in rows], "total": total, "limit": lim, "offset": off}

    def list_shortlist(
        self, *, lane: str | None = None, limit: int = 100, offset: int = 0
    ) -> dict[str, Any]:
        lim = max(1, min(500, int(limit)))
        off = max(0, int(offset))
        if not _table_exists(self._conn, "shortlist"):
            return {"items": [], "total": 0, "limit": lim, "offset": off}
        if lane:
            total = self._safe_count("shortlist", "WHERE lane = ?", [lane.strip()])
            rows = self._conn.execute(
                "SELECT * FROM shortlist WHERE lane = ? ORDER BY rank ASC LIMIT ? OFFSET ?",
                (lane.strip(), lim, off),
            ).fetchall()
        else:
            total = self._safe_count("shortlist")
            rows = self._conn.execute(
                "SELECT * FROM shortlist ORDER BY lane ASC, rank ASC LIMIT ? OFFSET ?",
                (lim, off),
            ).fetchall()
        return {"items": [dict(r) for r in rows], "total": total, "limit": lim, "offset": off}

    def get_thread_archive(self, thread_id: str) -> dict[str, Any]:
        tid = str(thread_id)
        card = (
            self._conn.execute("SELECT * FROM cards WHERE thread_id = ?", (tid,)).fetchone()
            if _table_exists(self._conn, "cards")
            else None
        )
        versions = (
            self._conn.execute(
                "SELECT * FROM card_versions WHERE thread_id = ? ORDER BY is_latest DESC, version_key DESC",
                (tid,),
            ).fetchall()
            if _table_exists(self._conn, "card_versions")
            else []
        )
        review = (
            self._conn.execute("SELECT * FROM reviews WHERE thread_id = ?", (tid,)).fetchone()
            if _table_exists(self._conn, "reviews")
            else None
        )
        shortlist_rows = (
            self._conn.execute(
                "SELECT * FROM shortlist WHERE thread_id = ? ORDER BY lane ASC, rank ASC",
                (tid,),
            ).fetchall()
            if _table_exists(self._conn, "shortlist")
            else []
        )
        pins = (
            self._conn.execute(
                "SELECT * FROM thread_pins WHERE thread_id = ? ORDER BY ts_ms ASC",
                (tid,),
            ).fetchall()
            if _table_exists(self._conn, "thread_pins")
            else []
        )
        return {
            "thread_id": tid,
            "card": dict(card) if card else None,
            "card_versions": [dict(r) for r in versions],
            "review": dict(review) if review else None,
            "shortlist": [dict(r) for r in shortlist_rows],
            "pins": [dict(r) for r in pins],
        }


    def upsert_thread_messages_targeted(
        self,
        thread_id: str,
        channel_id: str,
        items: list[tuple[dict[str, Any], str]],
        *,
        fetched_ms: int | None = None,
    ) -> int:
        """Upsert filtered op/pin/bot/linked messages into local thread_messages."""
        if not items:
            return 0
        import time
        from datetime import datetime

        now_ms = int(fetched_ms or time.time() * 1000)

        def _iso_ms(raw: Any) -> int:
            if not raw:
                return 0
            try:
                return int(datetime.fromisoformat(str(raw)).timestamp() * 1000)
            except ValueError:
                return 0

        self._conn.execute("BEGIN IMMEDIATE")
        try:
            written = 0
            for msg, tag in items:
                mid = str(msg.get("id") or msg.get("message_id") or "")
                if not mid:
                    continue
                author = msg.get("author") or {}
                aid = str(msg.get("author_id") or author.get("id") or "")
                aname = str(author.get("username") or author.get("name") or msg.get("author_name") or "")
                adisplay = str(author.get("global_name") or aname or msg.get("author_display") or "")
                is_bot = 1 if (author.get("bot") or msg.get("author_is_bot")) else 0
                atts = msg.get("attachments") or []
                embs = msg.get("embeds") or []
                stks = msg.get("sticker_items") or msg.get("stickers") or []
                rxns = msg.get("reactions") or []
                ref = msg.get("message_reference") or {}
                self._conn.execute(
                    """
                    INSERT INTO thread_messages (
                        message_id, thread_id, channel_id, author_id, author_name, author_display,
                        author_is_bot, ts_ms, edited_ms, content, attachments_json, embeds_json,
                        stickers_json, reactions_json, is_pinned, msg_type, ref_message_id, ref_channel_id,
                        has_attachment, has_embed, raw_json, fetched_ms, is_op, author_tag
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(message_id) DO UPDATE SET
                        edited_ms = MAX(thread_messages.edited_ms, excluded.edited_ms),
                        content = CASE WHEN excluded.content != '' THEN excluded.content ELSE thread_messages.content END,
                        attachments_json = excluded.attachments_json,
                        embeds_json = excluded.embeds_json,
                        reactions_json = excluded.reactions_json,
                        is_pinned = MAX(thread_messages.is_pinned, excluded.is_pinned),
                        fetched_ms = excluded.fetched_ms,
                        is_op = MAX(thread_messages.is_op, excluded.is_op),
                        author_tag = excluded.author_tag
                    """,
                    (
                        mid,
                        str(thread_id),
                        str(channel_id),
                        aid,
                        aname,
                        adisplay,
                        is_bot,
                        _iso_ms(msg.get("timestamp")),
                        _iso_ms(msg.get("edited_timestamp")),
                        str(msg.get("content") or ""),
                        json.dumps(atts, ensure_ascii=False),
                        json.dumps(embs, ensure_ascii=False),
                        json.dumps(stks, ensure_ascii=False),
                        json.dumps(rxns, ensure_ascii=False),
                        1 if (tag == "pin" or msg.get("pinned")) else 0,
                        int(msg.get("type") or 0),
                        str(ref.get("message_id")) if ref.get("message_id") else None,
                        str(ref.get("channel_id")) if ref.get("channel_id") else None,
                        1 if atts else 0,
                        1 if embs else 0,
                        json.dumps(msg, ensure_ascii=False),
                        now_ms,
                        1 if tag == "op" else 0,
                        str(tag),
                    ),
                )
                written += 1
            self._conn.execute("COMMIT")
            return written
        except Exception:
            self._conn.execute("ROLLBACK")
            raise

    def upsert_thread_pins(self, thread_id: str, pins: list[dict[str, Any]]) -> int:
        if not pins:
            return 0
        import time
        from datetime import datetime

        now_ms = int(time.time() * 1000)

        def _iso_ms(raw: Any) -> int:
            if not raw:
                return 0
            try:
                return int(datetime.fromisoformat(str(raw)).timestamp() * 1000)
            except ValueError:
                return 0

        self._conn.execute("BEGIN IMMEDIATE")
        try:
            written = 0
            for msg in pins:
                mid = str(msg.get("id") or msg.get("message_id") or "")
                if not mid:
                    continue
                author = msg.get("author") or {}
                aname = str(author.get("global_name") or author.get("username") or msg.get("author_name") or "")
                self._conn.execute(
                    """
                    INSERT INTO thread_pins (thread_id, message_id, ts_ms, author_name, content, fetched_ms)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(thread_id, message_id) DO UPDATE SET
                        author_name = CASE WHEN excluded.author_name != '' THEN excluded.author_name ELSE thread_pins.author_name END,
                        content = CASE WHEN excluded.content != '' THEN excluded.content ELSE thread_pins.content END,
                        fetched_ms = excluded.fetched_ms
                    """,
                    (
                        str(thread_id),
                        mid,
                        _iso_ms(msg.get("timestamp")),
                        aname,
                        str(msg.get("content") or ""),
                        now_ms,
                    ),
                )
                written += 1
            self._conn.execute("COMMIT")
            return written
        except Exception:
            self._conn.execute("ROLLBACK")
            raise
