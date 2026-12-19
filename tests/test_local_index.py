"""Unit tests for offline, bot-free, data-separated local index mode."""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zlib
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from local_index.pngcard import card_summary, parse_png_bytes
from local_index.repository import LocalIndexRepository
from local_index.server import create_server
from shared.paths import normalize_relative_path, resolve_under_data_root


def _make_png_with_chara(card_obj: dict) -> bytes:
    def chunk(ctype: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)

    encoded = base64.b64encode(json.dumps(card_obj).encode("utf-8"))
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    idat = zlib.compress(b"\x00\xff\x00\x00")
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"tEXt", b"chara\x00" + encoded)
        + chunk(b"IDAT", idat)
        + chunk(b"IEND", b"")
    )


def _create_community_db(db_path: Path) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE channel (channel_id TEXT PRIMARY KEY, name TEXT);
        CREATE TABLE community_thread (
            thread_id TEXT PRIMARY KEY,
            channel_id TEXT,
            title TEXT,
            author_name TEXT,
            created_at TEXT
        );
        CREATE TABLE thread_tag (thread_id TEXT, tag TEXT);
        CREATE TABLE card (thread_id TEXT, sha256 TEXT);
        CREATE TABLE community_message (message_id TEXT PRIMARY KEY, thread_id TEXT, content TEXT);
        CREATE TABLE attachment (attachment_id INTEGER PRIMARY KEY, thread_id TEXT, filename TEXT);
        CREATE TABLE attachment_local (attachment_id INTEGER PRIMARY KEY, local_path TEXT);

        INSERT INTO channel VALUES ('c1', 'Cards'), ('c2', 'Tutorials');
        INSERT INTO community_thread VALUES
            ('t1', 'c1', 'Alpha Card', 'alice', '2026-01-01'),
            ('t2', 'c1', 'Beta Card', 'bob', '2026-01-02'),
            ('t3', 'c2', 'Worldbook Guide', 'alice', '2026-01-03');
        INSERT INTO thread_tag VALUES
            ('t1', 'pure'), ('t1', 'mvu'),
            ('t2', 'pure'), ('t2', 'ntr'),
            ('t3', 'guide');
        INSERT INTO card VALUES ('t1', 'abc123');
        INSERT INTO community_message VALUES ('m1', 't1', 'hello world');
        INSERT INTO attachment VALUES (1, 't1', 'sample.png');
        INSERT INTO attachment_local VALUES (1, 'assets/sample.png');
        """
    )
    conn.commit()
    conn.close()


class LocalIndexTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_root = Path(self.tmp.name) / "external_data"
        self.db_path = self.data_root / "db" / "project.db"
        _create_community_db(self.db_path)

        assets = self.data_root / "assets"
        assets.mkdir(parents=True, exist_ok=True)
        card = {
            "spec": "chara_card_v3",
            "spec_version": "3.0",
            "data": {
                "name": "Demo",
                "creator": "tester",
                "tags": ["test"],
                "description": "hello",
                "first_mes": "hi",
                "character_book": {"entries": [{"id": 1}]},
                "extensions": {"regex_scripts": []},
            },
        }
        (assets / "sample.png").write_bytes(_make_png_with_chara(card))
        (assets / "note.md").write_text("# Note\nOK\n", encoding="utf-8")

        outside = Path(self.tmp.name) / "secret.txt"
        outside.write_text("TOP_SECRET", encoding="utf-8")
        link = assets / "escape.txt"
        link.symlink_to(outside)

        self.repo = LocalIndexRepository(self.db_path, self.data_root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_png_card_extraction(self) -> None:
        card, note = parse_png_bytes((self.data_root / "assets" / "sample.png").read_bytes())
        self.assertIsNotNone(card)
        self.assertEqual(note, "chara:base64")
        summary = card_summary(card or {})
        self.assertEqual(summary["name"], "Demo")
        self.assertEqual(summary["worldbook_entries_count"], 1)

    def test_path_separation_and_traversal_block(self) -> None:
        with self.assertRaises(ValueError):
            resolve_under_data_root("../secret.txt", self.data_root)
        with self.assertRaises(ValueError):
            resolve_under_data_root("/etc/passwd", self.data_root)
        with self.assertRaises(ValueError):
            resolve_under_data_root("assets/escape.txt", self.data_root)
        ok = resolve_under_data_root("assets/sample.png", self.data_root)
        self.assertTrue(ok.is_file())

    def test_legacy_prefix_normalization(self) -> None:
        old = os.environ.get("ODY_LEGACY_PREFIX")
        os.environ["ODY_LEGACY_PREFIX"] = "X:\\Legacy\\Root"
        try:
            self.assertEqual(
                normalize_relative_path("X:\\Legacy\\Root\\assets\\sample.png"),
                "assets/sample.png",
            )
        finally:
            if old is None:
                os.environ.pop("ODY_LEGACY_PREFIX", None)
            else:
                os.environ["ODY_LEGACY_PREFIX"] = old

    def test_search_and_tag_logic(self) -> None:
        and_res = self.repo.search_threads(include_tags=["pure", "mvu"], tag_mode="and")
        self.assertEqual([i["thread_id"] for i in and_res["items"]], ["t1"])

        or_res = self.repo.search_threads(include_tags=["mvu", "guide"], tag_mode="or")
        self.assertEqual(sorted(i["thread_id"] for i in or_res["items"]), ["t1", "t3"])

        exc_res = self.repo.search_threads(include_tags=["pure"], exclude_tags=["ntr"])
        self.assertEqual([i["thread_id"] for i in exc_res["items"]], ["t1"])

        card_res = self.repo.search_threads(has_card=True)
        self.assertEqual([i["thread_id"] for i in card_res["items"]], ["t1"])

    def test_http_server_endpoints_and_security(self) -> None:
        server = create_server(self.repo, host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health") as resp:
                health = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(health["read_only"])
                self.assertFalse(health["bot_enabled"])
                self.assertEqual(health["thread_count"], 3)

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/preview/assets/sample.png") as resp:
                prev = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(prev["kind"], "png_card")
                self.assertEqual(prev["summary"]["name"], "Demo")

            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/download/assets/note.md") as resp:
                self.assertIn(b"# Note", resp.read())

            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/download/assets/escape.txt")
            self.assertEqual(ctx.exception.code, 403)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
