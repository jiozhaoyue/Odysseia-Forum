"""Unit tests for full-archive migration, asset path normalization, Git export, and D1 SQL export."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from ody_adapters.storage.archive_sqlite import SQLiteArchiveStore
from ody_adapters.storage.d1 import export_sqlite_to_d1_sql
from ody_adapters.storage.sqlite import SQLiteStorageAdapter
from ody_core.archive import normalize_asset_path


def _build_mock_crawler_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT, updated_ms INTEGER);
        CREATE TABLE threads (
            thread_id TEXT PRIMARY KEY, guild_id TEXT, channel_id TEXT, channel_name TEXT,
            title TEXT, author_id TEXT, author_name TEXT, author_display TEXT,
            created_ms INTEGER, last_active_ms INTEGER, reaction_count INTEGER,
            reply_count INTEGER, collection_count INTEGER, display_count INTEGER,
            excerpt TEXT, tags_json TEXT, thumbnails_json TEXT, forum_fetched_ms INTEGER
        );
        CREATE TABLE messages (
            message_id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, channel_id TEXT,
            author_id TEXT, author_name TEXT, author_display TEXT, author_is_bot INTEGER,
            ts_ms INTEGER, edited_ms INTEGER, content TEXT, attachments_json TEXT,
            embeds_json TEXT, stickers_json TEXT, reactions_json TEXT, is_pinned INTEGER,
            msg_type INTEGER, ref_message_id TEXT, ref_channel_id TEXT,
            has_attachment INTEGER, has_embed INTEGER, raw_json TEXT, fetched_ms INTEGER,
            is_op INTEGER, author_tag TEXT
        );
        CREATE TABLE pins (
            thread_id TEXT NOT NULL, message_id TEXT NOT NULL, ts_ms INTEGER,
            author_name TEXT, content TEXT, fetched_ms INTEGER,
            PRIMARY KEY (thread_id, message_id)
        );
        CREATE TABLE cards (
            thread_id TEXT PRIMARY KEY, folder TEXT, card_name TEXT, status TEXT,
            png_path TEXT, json_path TEXT, json_bytes INTEGER, download_cmd TEXT,
            passwords TEXT, notes TEXT, updated_ms INTEGER
        );
        CREATE TABLE card_versions (
            thread_id TEXT NOT NULL, version_key TEXT NOT NULL, label TEXT, filename TEXT,
            url TEXT, sha256 TEXT, size INTEGER, is_latest INTEGER, state TEXT,
            saved_path TEXT, fetched_ms INTEGER, PRIMARY KEY (thread_id, version_key)
        );
        CREATE TABLE reviews (
            thread_id TEXT PRIMARY KEY, lane TEXT, rank_score REAL, verdict TEXT, reason TEXT,
            obtain TEXT, obtain_note TEXT, fit_original INTEGER, fit_nsfw INTEGER,
            fit_malelead INTEGER, fit_harem INTEGER, fit_score INTEGER,
            has_worldbook INTEGER, has_greeting INTEGER, has_frontend INTEGER, has_art INTEGER,
            substance INTEGER, floors_seen INTEGER, floors_total INTEGER, evidence TEXT,
            report_path TEXT, updated_ms INTEGER
        );
        CREATE TABLE shortlist (
            lane TEXT NOT NULL, rank INTEGER, thread_id TEXT NOT NULL, title TEXT,
            verdict TEXT, score REAL, note TEXT, updated_ms INTEGER,
            PRIMARY KEY (lane, thread_id)
        );
        CREATE TABLE jobs (
            job_id TEXT PRIMARY KEY, kind TEXT, target TEXT, state TEXT, cursor TEXT,
            pages INTEGER, fetched INTEGER, expected INTEGER, last_error TEXT,
            started_ms INTEGER, updated_ms INTEGER
        );
        CREATE TABLE ledger (
            target_key TEXT PRIMARY KEY, kind TEXT, path TEXT, status TEXT,
            learned TEXT, updated_ms INTEGER
        );
        CREATE TABLE run_log (
            id INTEGER PRIMARY KEY, ts_ms INTEGER, level TEXT, scope TEXT,
            target TEXT, message TEXT
        );
        INSERT INTO meta VALUES ("schema_ver", "2", 100);
        INSERT INTO threads VALUES ("t1", "g1", "c1", "forum", "Test Card", "a1", "alice", "Alice", 1000, 2000, 5, 2, 1, 10, "hello", "[]", "[]", 2000);
        INSERT INTO messages VALUES ("m1", "t1", "c1", "a1", "alice", "Alice", 0, 1000, 0, "first floor", "[]", "[]", "[]", "[]", 1, 0, NULL, NULL, 0, 0, "{}", 2000, 1, "op");
        INSERT INTO pins VALUES ("t1", "m1", 1000, "alice", "pinned note", 2000);
        INSERT INTO cards VALUES ("t1", "D:\\OneDrive\\Tavern\\cards\\demo__t1", "Demo Card", "downloaded", "D:\\OneDrive\\Tavern\\cards\\demo__t1\\card.png", "", 0, "/dl", "", "ok", 2000);
        INSERT INTO card_versions VALUES ("t1", "1|0", "v1.0", "demo.png", "https://example.invalid/demo.png", "abc", 123, 1, "saved", "D:\\OneDrive\\Tavern\\cards\\demo__t1\\demo.png", 2000);
        INSERT INTO reviews VALUES ("t1", "card", 9.5, "keep", "solid", "direct", "", 1, 0, 1, 0, 2, 1, 1, 0, 1, 3, 10, 10, "quote", "D:\\OneDrive\\reviews\\t1.md", 2000);
        INSERT INTO shortlist VALUES ("card", 1, "t1", "Test Card", "keep", 9.5, "top", 2000);
        INSERT INTO jobs VALUES ("j1", "discord_thread", "t1", "done", NULL, 1, 1, 1, NULL, 1000, 2000);
        INSERT INTO ledger VALUES ("card:t1", "card", "D:\\OneDrive\\cards\\demo", "read", "done", 2000);
        INSERT INTO run_log VALUES (1, 2000, "INFO", "crawl", "t1", "ok");
        """
    )
    conn.commit()
    conn.close()


def test_normalize_asset_path_strips_windows_prefix() -> None:
    assert normalize_asset_path(r"D:\OneDrive\Locally\Document\Tavern\cards\foo__123") == "cards/foo__123"
    assert normalize_asset_path(r"C:\Temp\reviews\r1.md") == "reviews/r1.md"
    assert normalize_asset_path("") == ""


def test_full_archive_import_git_export_and_d1_sql(tmp_path: Path) -> None:
    src_db = tmp_path / "src.sqlite3"
    dst_db = tmp_path / "canonical.db"
    _build_mock_crawler_db(src_db)

    storage = SQLiteStorageAdapter(dst_db)
    storage.migrate()
    storage.close()

    archive = SQLiteArchiveStore(dst_db)
    rec = archive.import_from_crawler_db(src_db)
    assert rec["all_matched"] is True

    git_out = tmp_path / "git_archive"
    counts = archive.export_git_archive(git_out)
    assert counts["cards"] == 1
    assert counts["card_versions"] == 1
    assert counts["reviews"] == 1
    assert counts["shortlist"] == 1
    assert counts["thread_pins"] == 1
    cards_data = json.loads((git_out / "cards.json").read_text(encoding="utf-8"))
    assert cards_data[0]["asset_rel_path"] == "cards/demo__t1"
    archive.close()

    d1_sql = tmp_path / "seed.sql"
    d1_counts = export_sqlite_to_d1_sql(str(dst_db), str(d1_sql))
    assert d1_counts["cards"] == 1
    assert d1_counts["card_versions"] == 1
    assert d1_counts["reviews"] == 1
    assert d1_counts["shortlist"] == 1
    assert d1_counts["thread_pins"] == 1
    assert "thread_messages" not in d1_counts
