"""End-to-end FastAPI integration test with real rjieba tokenizer and api_token auth."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from ody_adapters.storage.sqlite import SQLiteStorageAdapter
from ody_adapters.tokenizer.rjieba_tokenizer import RjiebaTokenizer
from ody_core.models import AuthorRecord, ChannelRecord, IngestEnvelope, TagRecord
from ody_core.settings import load_settings
from ody_runtime.api.app import create_app


class FastAPIIntegrationTests(unittest.TestCase):
    def test_readonly_api_end_to_end_with_rjieba(self) -> None:
        tok = RjiebaTokenizer()
        self.assertIn("酒馆", tok.tokenize("星际酒馆冒险记"))

        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "data"
            db_path = data_root / "db" / "odysseia.db"
            storage = SQLiteStorageAdapter(db_path)
            storage.migrate()
            storage.upsert_channel(
                ChannelRecord(
                    channel_id="10",
                    guild_id="1",
                    name="纯净区",
                    available_tags=[TagRecord(tag_id="t1", channel_id="10", name="奇幻")],
                )
            )
            storage.upsert_author(
                AuthorRecord(author_id="u1", name="alice", display_name="艾丽丝")
            )
            storage.upsert_thread_envelope(
                IngestEnvelope(
                    source="discord_rest",
                    observed_at="2026-06-01T00:00:00+00:00",
                    entity_type="thread",
                    payload={
                        "thread_id": "123456789012345678",
                        "guild_id": "1",
                        "channel_id": "10",
                        "author_id": "u1",
                        "title": "星际酒馆冒险记",
                        "first_message_excerpt": "完整的深空角色卡与世界书设定",
                        "reaction_count": 21,
                        "reply_count": 5,
                        "tags": [{"tag_id": "t1", "name": "奇幻"}],
                        "thumbnail_urls": ["https://cdn.example/cover.png"],
                    },
                ),
                tokenizer=tok,
            )
            storage.close()

            prev_tok = os.environ.get("ODY_API_TOKEN")
            os.environ["ODY_API_TOKEN"] = "test-secret"
            try:
                settings = load_settings(
                    profile="balanced",
                    env={
                        "ODY_DATA_ROOT": str(data_root),
                        "ODY_DB_PATH": str(db_path),
                        "ODY_API_TOKEN": "test-secret",
                    },
                )
                app = create_app(settings)
                client = TestClient(app)

                self.assertEqual(client.get("/v1/health").json()["counts"]["threads"], 1)
                self.assertEqual(client.get("/v1/auth/me").status_code, 401)

                headers = {"Authorization": "Bearer test-secret"}
                self.assertEqual(client.get("/v1/auth/me", headers=headers).status_code, 200)
                channels = client.get("/v1/meta/channels", headers=headers).json()
                self.assertEqual(channels[0]["name"], "纯净区")

                tags = client.get("/v1/meta/tags", headers=headers).json()["tags"]
                self.assertEqual(tags[0]["name"], "奇幻")

                search = client.post(
                    "/v1/search",
                    headers=headers,
                    json={"keywords": "酒馆 世界书", "include_tags": ["奇幻"]},
                )
                self.assertEqual(search.status_code, 200)
                body = search.json()
                self.assertEqual(body["total"], 1)
                self.assertEqual(body["results"][0]["thread_id"], "123456789012345678")

                detail = client.get("/v1/threads/123456789012345678", headers=headers)
                self.assertEqual(detail.status_code, 200)
                self.assertEqual(detail.json()["reaction_count"], 21)

                first_refresh = client.post(
                    "/v1/media/refresh",
                    headers=headers,
                    json={"items": [{"thread_id": "123456789012345678"}]},
                ).json()["results"][0]
                self.assertEqual(first_refresh["status"], "cached")

                second_refresh = client.post(
                    "/v1/media/refresh",
                    headers=headers,
                    json={"items": [{"thread_id": "123456789012345678"}]},
                ).json()["results"][0]
                self.assertEqual(second_refresh["status"], "cooldown")
                app.state.storage.close()
            finally:
                if prev_tok is None:
                    os.environ.pop("ODY_API_TOKEN", None)
                else:
                    os.environ["ODY_API_TOKEN"] = prev_tok


if __name__ == "__main__":
    unittest.main()
