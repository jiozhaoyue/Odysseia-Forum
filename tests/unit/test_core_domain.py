"""Unit tests for pure ody_core domain logic."""

from __future__ import annotations

import base64
import json
import struct
import tempfile
import unittest
import zlib
from datetime import UTC, datetime
from pathlib import Path

from ody_core.merge import merge_thread, record_missing_404
from ody_core.models import ChannelMappingRule, IngestEnvelope
from ody_core.paths import normalize_relative_path, resolve_under_data_root
from ody_core.pngcard import card_summary, parse_png_bytes
from ody_core.query_dsl import (
    InvalidRangeFormat,
    parse_keywords,
    parse_range_string,
    parse_time_string,
    resolve_virtual_tags,
)
from ody_core.ranking import compute_ucb1_score
from ody_core.rebuild_parser import (
    detect_rebuild_header,
    extract_media_from_message,
    parse_discord_expiry_iso,
    parse_rebuild_second_message,
)
from ody_core.settings import load_settings


def _png_with_chara(payload: dict) -> bytes:
    raw = json.dumps(payload).encode("utf-8")
    b64 = base64.b64encode(raw)
    data = b"chara\x00" + b64
    crc = zlib.crc32(b"tEXt" + data) & 0xFFFFFFFF
    chunk = struct.pack(">I", len(data)) + b"tEXt" + data + struct.pack(">I", crc)
    return b"\x89PNG\r\n\x1a\n" + chunk


class CoreDomainTests(unittest.TestCase):
    def test_merge_is_lossless_and_skips_unchanged_hash(self) -> None:
        env1 = IngestEnvelope(
            source="external_snapshot",
            observed_at="2026-01-01T00:00:00+00:00",
            entity_type="thread",
            payload={
                "thread_id": "100",
                "channel_id": "10",
                "title": "测试卡",
                "first_message_excerpt": "完整正文内容",
                "reaction_count": 12,
                "reply_count": 3,
                "thumbnail_urls": ["https://cdn.example/a.png"],
                "tags": [{"tag_id": "t1", "name": "奇幻"}],
                "has_card": True,
                "card_meta": {"name": "Alice"},
            },
        )
        rec1, changed1 = merge_thread(None, env1)
        self.assertTrue(changed1)
        self.assertTrue(rec1.has_card)

        # Exact duplicate skips write
        rec_dup, changed_dup = merge_thread(rec1, env1)
        self.assertFalse(changed_dup)
        self.assertEqual(rec_dup.content_hash, rec1.content_hash)

        # Newer bot update with empty excerpt/thumbs must NOT wipe snapshot values!
        env2 = IngestEnvelope(
            source="discord_rest",
            observed_at="2026-01-02T00:00:00+00:00",
            entity_type="thread",
            payload={
                "thread_id": "100",
                "channel_id": "10",
                "title": "测试卡",
                "first_message_excerpt": "",
                "reaction_count": 40,
                "reply_count": 8,
                "thumbnail_urls": [],
            },
        )
        rec2, changed2 = merge_thread(rec1, env2)
        self.assertTrue(changed2)
        self.assertEqual(rec2.reaction_count, 40)
        self.assertEqual(rec2.reply_count, 8)
        self.assertEqual(rec2.first_message_excerpt, "完整正文内容")
        self.assertEqual(rec2.thumbnail_urls, ["https://cdn.example/a.png"])
        self.assertEqual(rec2.card_meta, {"name": "Alice"})

        # Older snapshot must NOT regress newer bot stats
        rec3, changed3 = merge_thread(rec2, env1)
        self.assertFalse(changed3)
        self.assertEqual(rec3.reaction_count, 40)

    def test_soft_delete_and_recovery(self) -> None:
        env = IngestEnvelope(
            source="discord_rest",
            observed_at="2026-01-01T00:00:00+00:00",
            entity_type="thread",
            payload={"thread_id": "200", "title": "Alive"},
        )
        rec, _ = merge_thread(None, env)
        rec = record_missing_404(rec, soft_delete_threshold=2, recheck_after_hours=6)
        self.assertFalse(rec.is_deleted)
        self.assertEqual(rec.missing_count, 1)
        rec = record_missing_404(rec, soft_delete_threshold=2, recheck_after_hours=6)
        self.assertTrue(rec.is_deleted)
        self.assertEqual(rec.missing_count, 2)

        # Seeing the thread alive again clears soft-delete state.
        recovered, changed = merge_thread(rec, env)
        self.assertTrue(changed)
        self.assertFalse(recovered.is_deleted)
        self.assertEqual(recovered.missing_count, 0)

    def test_ucb1_ranking(self) -> None:
        low_display = compute_ucb1_score(
            reaction_count=10, display_count=1, total_display_count=1000
        )
        high_display = compute_ucb1_score(
            reaction_count=10, display_count=100, total_display_count=1000
        )
        self.assertGreater(low_display, high_display)

    def test_rebuild_parser_and_media_expiry(self) -> None:
        header = (
            "发帖人: <@123456>\n"
            "原始创建时间: 2025 年 5 月 1 日 12:30\n"
            "补档: 1. [原帖](https://discord.com/channels/1/2/3)"
        )
        det = detect_rebuild_header(header)
        self.assertTrue(det.is_rebuild)
        self.assertEqual(det.author_id, "123456")
        self.assertEqual(det.created_at_iso, "2025-05-01T04:30:00+00:00")
        assert det.repair_ref is not None
        self.assertEqual(det.repair_ref.message_id, "3")

        cleaned, react = parse_rebuild_second_message("正文第一行\n-# 👍 42\n-# (已编辑)")
        self.assertEqual(cleaned, "正文第一行")
        self.assertEqual(react, 42)

        exp = parse_discord_expiry_iso("https://cdn.discordapp.com/a/b.png?ex=67f00000&hm=abc")
        self.assertIsNotNone(exp)
        media = extract_media_from_message(
            {
                "content": "look https://example.com/inline.webp?ex=67f00000",
                "attachments": [],
                "embeds": [],
            }
        )
        self.assertEqual(len(media.thumbnail_urls), 1)
        self.assertIsNotNone(media.earliest_expiry_iso)

    def test_query_dsl(self) -> None:
        author, inc, exc, rem = parse_keywords('author:"Alice Smith" "龙与地下城" -nsfw 冒险')
        self.assertEqual(author, "Alice Smith")
        self.assertEqual(inc, ["龙与地下城"])
        self.assertEqual(exc, ["nsfw"])
        self.assertEqual(rem, "冒险")

        self.assertEqual(parse_range_string("【10，200)"), (10, 200, ">=", "<"))
        with self.assertRaises(InvalidRangeFormat):
            parse_range_string("[200, 10]")

        now = datetime(2026, 6, 10, 12, 0, tzinfo=UTC)
        self.assertEqual(
            parse_time_string("-7d", now=now), datetime(2026, 6, 3, 0, 0, tzinfo=UTC)
        )

        eff_ch, real_inc, real_exc, vtags, ch2v = resolve_virtual_tags(
            channel_ids=["10"],
            include_tags=["镜像A", "剧情"],
            exclude_tags=["镜像B"],
            channel_mappings={
                "10": [
                    ChannelMappingRule(tag_name="镜像A", source_channel_ids=["20", "30"]),
                    ChannelMappingRule(tag_name="镜像B", source_channel_ids=["30"]),
                ]
            },
        )
        self.assertEqual(eff_ch, ["20"])
        self.assertEqual(real_inc, ["剧情"])
        self.assertEqual(real_exc, [])
        self.assertEqual(vtags, ["镜像A", "镜像B"])
        self.assertIn("镜像A", ch2v["20"])

    def test_pngcard_and_paths(self) -> None:
        raw = _png_with_chara({"spec": "chara_card_v2", "data": {"name": "Miku", "tags": ["music"]}})
        card, note = parse_png_bytes(raw)
        self.assertIsNotNone(card)
        self.assertEqual(note, "chara:base64")
        self.assertEqual(card_summary(card or {})["name"], "Miku")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "data"
            root.mkdir()
            safe = root / "ok.png"
            safe.write_bytes(b"123")
            self.assertEqual(resolve_under_data_root("ok.png", root), safe.resolve())
            with self.assertRaises(ValueError):
                resolve_under_data_root("../escape.png", root)
            with self.assertRaises(ValueError):
                resolve_under_data_root("/etc/passwd", root)
            outside = Path(tmp) / "secret.txt"
            outside.write_text("x", encoding="utf-8")
            link = root / "sym.txt"
            link.symlink_to(outside)
            with self.assertRaises(ValueError):
                resolve_under_data_root("sym.txt", root)

        self.assertEqual(normalize_relative_path("a\\b\\c.png"), "a/b/c.png")

    def test_settings_profiles_and_fail_closed_safety(self) -> None:
        for name in ("stealth", "balanced", "fast"):
            s = load_settings(profile=name, env={})
            self.assertEqual(s.validate_runtime_safety(), [])

        unsafe = load_settings(
            profile="balanced",
            env={"ODY_WORKER__PROCS": "3", "ODY_RATELIMIT__ADAPTER": "inprocess"},
        )
        errs = unsafe.validate_runtime_safety()
        self.assertTrue(any("inprocess" in e for e in errs))
        self.assertTrue(any("daemon" in e for e in errs))

        unsafe_auth = load_settings(
            profile="balanced",
            env={"ODY_AUTH__ADAPTER": "none", "ODY_API__HOST": "0.0.0.0"},
        )
        self.assertTrue(any("loopback" in e for e in unsafe_auth.validate_runtime_safety()))

        unsafe_pg = load_settings(
            profile="balanced",
            env={"ODY_STORAGE__ADAPTER": "postgres", "ODY_RATELIMIT__ADAPTER": "http_egress_proxy"},
        )
        pg_errs = unsafe_pg.validate_runtime_safety()
        self.assertTrue(any("storage.dsn" in e for e in pg_errs))
        self.assertTrue(any("egress_proxy_url" in e for e in pg_errs))


if __name__ == "__main__":
    unittest.main()
