"""Contract tests for StorageAdapter, SearchAdapter, JSONL replay, and ExternalSnapshotSource."""

from __future__ import annotations

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path

from ody_adapters.search.sqlite_fts5 import SQLiteFTS5SearchAdapter
from ody_adapters.storage.sqlite import SQLiteStorageAdapter
from ody_adapters.tokenizer.cjk_bigram import CjkBigramTokenizer
from ody_core.models import (
    AuthorRecord,
    ChannelMappingRule,
    ChannelRecord,
    IngestEnvelope,
    SearchQuery,
    TagRecord,
)
from ody_runtime.roles.exporter import (
    export_delta_jsonl,
    import_snapshot_to_storage,
    replay_jsonl_to_storage,
)


class StorageAndSearchContractTests(unittest.TestCase):
    def test_sqlite_fts5_delta_replay_and_soft_delete(self) -> None:
        tok = CjkBigramTokenizer()
        with tempfile.TemporaryDirectory() as tmp:
            db1 = Path(tmp) / "primary.db"
            db2 = Path(tmp) / "replica.db"
            delta_file = Path(tmp) / "delta.jsonl"

            storage = SQLiteStorageAdapter(db1)
            storage.migrate()
            storage.upsert_channel(
                ChannelRecord(
                    channel_id="10",
                    guild_id="1",
                    name="主频道",
                    available_tags=[TagRecord(tag_id="t1", channel_id="10", name="奇幻")],
                )
            )
            storage.upsert_author(
                AuthorRecord(author_id="u1", name="alice", global_name="Alice", display_name="艾丽丝")
            )

            env1 = IngestEnvelope(
                source="discord_rest",
                observed_at="2026-05-01T00:00:00+00:00",
                entity_type="thread",
                payload={
                    "thread_id": "90071992547409931",
                    "guild_id": "1",
                    "channel_id": "10",
                    "author_id": "u1",
                    "title": "星际酒馆冒险记",
                    "first_message_excerpt": "一段关于深空角色卡的世界书",
                    "created_at": "2026-05-01T00:00:00+00:00",
                    "last_active_at": "2026-05-02T00:00:00+00:00",
                    "reaction_count": 35,
                    "reply_count": 12,
                    "tags": [{"tag_id": "t1", "name": "奇幻"}, {"tag_id": "t2", "name": "长篇"}],
                    "thumbnail_urls": ["https://cdn.example/cover.png"],
                },
            )
            env2 = IngestEnvelope(
                source="discord_rest",
                observed_at="2026-05-03T00:00:00+00:00",
                entity_type="thread",
                payload={
                    "thread_id": "90071992547409932",
                    "guild_id": "1",
                    "channel_id": "20",
                    "author_id": "u1",
                    "title": "日常咖啡馆指南",
                    "first_message_excerpt": "轻松治愈剧本",
                    "created_at": "2026-05-03T00:00:00+00:00",
                    "last_active_at": "2026-05-03T00:00:00+00:00",
                    "reaction_count": 5,
                    "reply_count": 1,
                    "tags": [{"tag_id": "t3", "name": "日常"}],
                },
            )

            changed1, seq1 = storage.upsert_thread_envelope(env1, tokenizer=tok)
            self.assertTrue(changed1)
            self.assertEqual(seq1, 1)
            # Identical re-upsert skips write & keeps change_seq flat
            changed_dup, seq_dup = storage.upsert_thread_envelope(env1, tokenizer=tok)
            self.assertFalse(changed_dup)
            self.assertEqual(seq_dup, 1)

            changed2, seq2 = storage.upsert_thread_envelope(env2, tokenizer=tok)
            self.assertTrue(changed2)
            self.assertEqual(seq2, 2)

            search = SQLiteFTS5SearchAdapter(db1, tok)
            res = search.search(
                SearchQuery(
                    keywords="酒馆 世界书",
                    include_tags=["奇幻"],
                    exclude_tags=["恐怖"],
                    reaction_count_range="[10, 100]",
                    author_name="艾丽丝",
                    sort_method="comprehensive",
                )
            )
            self.assertEqual(res.total, 1)
            self.assertEqual(res.results[0].thread_id, "90071992547409931")

            # Virtual tag mapping spans channel 20 from channel 10
            vres = search.search(
                SearchQuery(channel_ids=["10"], include_tags=["跨区日常"]),
                channel_mappings={"10": [ChannelMappingRule(tag_name="跨区日常", source_channel_ids=["20"])]},
            )
            self.assertEqual(vres.total, 1)
            self.assertEqual(vres.results[0].virtual_tags, ["跨区日常"])

            # Soft delete hides from default search without physically deleting data
            self.assertFalse(storage.record_thread_missing("90071992547409932", soft_delete_threshold=2, recheck_after_hours=6))
            self.assertTrue(storage.record_thread_missing("90071992547409932", soft_delete_threshold=2, recheck_after_hours=6))
            self.assertEqual(search.search(SearchQuery(keywords="咖啡馆")).total, 0)
            self.assertEqual(search.search(SearchQuery(keywords="咖啡馆", include_deleted=True)).total, 1)

            # Export neutral JSONL delta and replay into clean replica DB
            exp = export_delta_jsonl(storage=storage, output_path=delta_file, since_seq=0)
            self.assertEqual(exp["exported"], 2)
            storage.close()

            replica = SQLiteStorageAdapter(db2)
            replica.migrate()
            rep = replay_jsonl_to_storage(input_path=delta_file, storage=replica, tokenizer=tok)
            self.assertEqual(rep["changed"], 2)
            self.assertEqual(replica.reindex_fts(tok), 2)
            replica.close()

            rsearch = SQLiteFTS5SearchAdapter(db2, tok)
            self.assertEqual(rsearch.search(SearchQuery(keywords="酒馆")).total, 1)

    def test_external_snapshot_import_and_lossless_merge(self) -> None:
        tok = CjkBigramTokenizer()
        with tempfile.TemporaryDirectory() as tmp:
            snap = Path(tmp) / "snapshot.db"
            conn = sqlite3.connect(snap)
            conn.executescript(
                """
                CREATE TABLE channel (channel_id TEXT, name TEXT);
                CREATE TABLE community_thread (
                    thread_id TEXT, channel_id TEXT, title TEXT,
                    author_id TEXT, author_name TEXT, created_at TEXT
                );
                CREATE TABLE thread_tag (thread_id TEXT, tag TEXT);
                CREATE TABLE community_message (message_id TEXT, thread_id TEXT, content TEXT);
                CREATE TABLE card (thread_id TEXT);
                INSERT INTO channel VALUES ('500', '快照频道');
                INSERT INTO community_thread VALUES ('777', '500', '遗迹探索录', 'a1', 'Bob', '2026-01-01T00:00:00+00:00');
                INSERT INTO thread_tag VALUES ('777', '冒险');
                INSERT INTO community_message VALUES ('777', '777', '这是一个带有世界书设定的完整首楼正文');
                INSERT INTO card VALUES ('777');
                """
            )
            conn.commit()
            conn.close()

            dest_db = Path(tmp) / "dest.db"
            storage = SQLiteStorageAdapter(dest_db)
            storage.migrate()
            stats = asyncio.run(
                import_snapshot_to_storage(source_db=snap, storage=storage, tokenizer=tok)
            )
            self.assertEqual(stats["threads_changed"], 1)
            self.assertEqual(stats["channels"], 1)

            # Newer bot update updates reaction_count without losing snapshot excerpt or has_card!
            bot_env = IngestEnvelope(
                source="discord_rest",
                observed_at="2026-02-01T00:00:00+00:00",
                entity_type="thread",
                payload={
                    "thread_id": "777",
                    "channel_id": "500",
                    "title": "遗迹探索录",
                    "reaction_count": 99,
                    "first_message_excerpt": "",
                },
            )
            changed, _ = storage.upsert_thread_envelope(bot_env, tokenizer=tok)
            self.assertTrue(changed)
            rec = storage.get_thread("777")
            assert rec is not None
            self.assertEqual(rec.reaction_count, 99)
            self.assertTrue(rec.has_card)
            self.assertIn("世界书设定", rec.first_message_excerpt)
            storage.close()


if __name__ == "__main__":
    unittest.main()
