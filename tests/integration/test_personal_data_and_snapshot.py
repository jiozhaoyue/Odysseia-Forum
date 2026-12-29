"""Integration tests for crawler snapshot import, personal data CRUD, and backup compatibility."""

from __future__ import annotations

import asyncio
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from ody_adapters.source.external_snapshot import ExternalSnapshotSource
from ody_adapters.storage.d1 import export_sqlite_to_d1_sql
from ody_adapters.storage.personal_sqlite import SqlitePersonalStore
from ody_adapters.storage.sqlite import SQLiteStorageAdapter
from ody_adapters.tokenizer.cjk_bigram import CjkBigramTokenizer
from ody_core.settings import load_settings
from ody_runtime.api.app import create_app
from ody_runtime.roles.exporter import import_snapshot_to_storage


class PersonalDataAndSnapshotTests(unittest.TestCase):
    def test_crawler_schema_import_and_personal_api_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_db = root / "crawler.sqlite3"
            conn = sqlite3.connect(str(src_db))
            conn.executescript(
                """
                CREATE TABLE threads (
                    thread_id TEXT PRIMARY KEY,
                    guild_id TEXT, channel_id TEXT, channel_name TEXT,
                    title TEXT, author_id TEXT, author_name TEXT, author_display TEXT,
                    created_ms INTEGER, last_active_ms INTEGER,
                    reaction_count INTEGER, reply_count INTEGER,
                    collection_count INTEGER, display_count INTEGER,
                    excerpt TEXT, tags_json TEXT, thumbnails_json TEXT,
                    forum_fetched_ms INTEGER
                );
                CREATE TABLE messages (
                    message_id TEXT PRIMARY KEY, thread_id TEXT, ts_ms INTEGER, content TEXT
                );
                CREATE TABLE cards (
                    thread_id TEXT PRIMARY KEY, card_name TEXT, status TEXT,
                    png_path TEXT, json_path TEXT, json_bytes INTEGER
                );
                INSERT INTO threads VALUES (
                    '1001', '9001', '8001', '角色卡区',
                    '奇幻冒险世界书', '7001', 'alice', 'Alice',
                    1700000000000, 1700086400000,
                    42, 18, 5, 300,
                    '首楼介绍：一个完整的可游玩角色卡', '["奇幻","冒险"]', '[]', 1700090000000
                );
                INSERT INTO messages VALUES ('m1', '1001', 1700000000000, '首楼完整正文');
                INSERT INTO cards VALUES ('1001', '奇幻卡', 'downloaded', 'cards/a.png', 'cards/a.json', 2048);
                """
            )
            conn.commit()
            conn.close()

            data_root = root / "data"
            target_db = data_root / "db" / "odysseia.db"
            storage = SQLiteStorageAdapter(target_db)
            storage.migrate()
            tok = CjkBigramTokenizer()
            stats = asyncio.run(
                import_snapshot_to_storage(source_db=src_db, storage=storage, tokenizer=tok, data_root=data_root)
            )
            self.assertEqual(stats["threads_changed"], 1)
            self.assertEqual(stats["channels"], 1)
            self.assertEqual(stats["authors"], 1)
            rec = storage.get_thread("1001")
            assert rec is not None
            self.assertTrue(rec.has_card)
            self.assertEqual(rec.reaction_count, 42)
            self.assertEqual(rec.collection_count, 5)
            self.assertEqual([t.name for t in rec.tags], ["冒险", "奇幻"])
            storage.close()

            old_tok = os.environ.get("ODY_API_TOKEN")
            old_admin_flag = os.environ.get("ODY_API_TOKEN_IS_ADMIN")
            os.environ["ODY_API_TOKEN"] = "secret-test"
            os.environ["ODY_API_TOKEN_IS_ADMIN"] = "true"
            try:
                settings = load_settings(
                    profile="balanced",
                    env={
                        "ODY_DATA_ROOT": str(data_root),
                        "ODY_TOKENIZER__ADAPTER": "cjk_bigram",
                        "ODY_AUTH__ADAPTER": "api_token",
                    },
                )
                client = TestClient(create_app(settings))
                hdr = {"Authorization": "Bearer secret-test"}

                sr = client.post("/v1/search", json={"keywords": "奇幻"}, headers=hdr)
                self.assertEqual(sr.status_code, 200)
                self.assertEqual(sr.json()["total"], 1)
                self.assertTrue(sr.json()["results"][0]["has_card"])

                bl = client.post(
                    "/v1/booklist/save",
                    json={"title": "我的收藏单", "description": "精选", "is_public": True, "display_type": 2},
                    headers=hdr,
                )
                self.assertEqual(bl.status_code, 200)
                bid = bl.json()["booklist_id"]

                add = client.post(
                    f"/v1/booklist/item/save/{bid}",
                    json={"items": [{"thread_id": "1001", "comment": "很棒", "display_order": 10}]},
                    headers=hdr,
                )
                self.assertEqual(add.status_code, 200)
                items = client.get(f"/v1/booklist/item/page/{bid}", headers=hdr).json()
                self.assertEqual(items["total"], 1)
                self.assertEqual(items["items"][0]["comment"], "很棒")

                self.assertEqual(
                    client.post("/v1/collections", json={"target_type": 1, "target_id": "1001", "note": "待读"}, headers=hdr).status_code,
                    200,
                )
                self.assertEqual(client.post("/v1/follows", json={"thread_id": "1001"}, headers=hdr).status_code, 200)
                self.assertEqual(
                    client.put("/v1/preferences", json={"sort_method": "reaction_count", "include_tags": ["奇幻"]}, headers=hdr).status_code,
                    200,
                )
                self.assertEqual(
                    client.post("/v1/banner/apply", json={"thread_id": "1001", "cover_image_url": "https://example.com/c.webp", "target_scope": "global"}, headers=hdr).status_code,
                    200,
                )

                exported = client.get("/v1/data/export?scope=all", headers=hdr).json()
                self.assertEqual(exported["format"], "odysseia-backup-v2")
                self.assertEqual(len(exported["data"]["booklists"]), 1)
                self.assertEqual(len(exported["data"]["booklist_items"]), 1)
                self.assertEqual(len(exported["data"]["user_collections"]), 1)
                self.assertEqual(len(exported["data"]["thread_follows"]), 1)
                self.assertEqual(len(exported["data"]["threads"]), 1)

                fresh_store = SqlitePersonalStore(root / "fresh.db")
                counts = fresh_store.import_data(exported, user_id="new-user@example.com", mode="replace", remap_owner=True)
                self.assertEqual(counts["booklists"], 1)
                self.assertEqual(counts["booklist_items"], 1)
                self.assertEqual(fresh_store.list_booklists(user_id="new-user@example.com", only_mine=True)["total"], 1)
                fresh_store.close()

                sql_out = root / "seed.sql"
                sql_counts = export_sqlite_to_d1_sql(str(target_db), str(sql_out))
                self.assertEqual(sql_counts["threads"], 1)
                self.assertEqual(sql_counts["booklists"], 1)
                self.assertTrue(sql_out.read_text(encoding="utf-8").find("INSERT OR REPLACE INTO threads") >= 0)
            finally:
                if old_tok is None:
                    os.environ.pop("ODY_API_TOKEN", None)
                else:
                    os.environ["ODY_API_TOKEN"] = old_tok
                if old_admin_flag is None:
                    os.environ.pop("ODY_API_TOKEN_IS_ADMIN", None)
                else:
                    os.environ["ODY_API_TOKEN_IS_ADMIN"] = old_admin_flag

    def test_original_sqlite_personal_tables_import(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orig_db = root / "orig_forum.db"
            conn = sqlite3.connect(str(orig_db))
            conn.executescript(
                """
                CREATE TABLE booklist (
                    id INTEGER PRIMARY KEY, owner_id INTEGER, title TEXT,
                    description TEXT, is_public INTEGER, display_type INTEGER,
                    item_count INTEGER, collection_count INTEGER, view_count INTEGER,
                    created_at TEXT, updated_at TEXT
                );
                CREATE TABLE booklist_item (
                    id INTEGER PRIMARY KEY, booklist_id INTEGER, thread_id INTEGER,
                    comment TEXT, display_order INTEGER, added_at TEXT
                );
                CREATE TABLE user_collection (
                    id INTEGER PRIMARY KEY, user_id INTEGER, target_type INTEGER,
                    target_id INTEGER, note TEXT, created_at TEXT
                );
                CREATE TABLE thread_follow (
                    id INTEGER PRIMARY KEY, user_id INTEGER, thread_id INTEGER,
                    followed_at TEXT, last_viewed_at TEXT
                );
                INSERT INTO booklist VALUES (7, 123456789012345678, '原版书单', 'desc', 1, 1, 1, 0, 3, '2026-01-01T00:00:00Z', '2026-01-02T00:00:00Z');
                INSERT INTO booklist_item VALUES (11, 7, 987654321098765432, '好帖', 0, '2026-01-01T00:00:00Z');
                INSERT INTO user_collection VALUES (1, 123456789012345678, 1, 987654321098765432, '原版备注', '2026-01-01T00:00:00Z');
                INSERT INTO thread_follow VALUES (1, 123456789012345678, 987654321098765432, '2026-01-01T00:00:00Z', '2026-01-02T00:00:00Z');
                """
            )
            conn.commit()
            conn.close()

            raw = ExternalSnapshotSource(orig_db).read_personal_tables()
            store = SqlitePersonalStore(root / "target.db")
            counts = store.import_data(raw, user_id="owner@example.com", mode="merge", remap_owner=True)
            self.assertEqual(counts["booklists"], 1)
            self.assertEqual(counts["booklist_items"], 1)
            self.assertEqual(counts["user_collections"], 1)
            self.assertEqual(counts["thread_follows"], 1)
            bls = store.list_booklists(user_id="owner@example.com", only_mine=True)["items"]
            self.assertEqual(bls[0]["booklist_id"], "7")
            self.assertEqual(bls[0]["owner_id"], "owner@example.com")
            items = store.get_booklist_items("7", user_id="owner@example.com")["items"]
            self.assertEqual(items[0]["thread_id"], "987654321098765432")
            store.close()


if __name__ == "__main__":
    unittest.main()
