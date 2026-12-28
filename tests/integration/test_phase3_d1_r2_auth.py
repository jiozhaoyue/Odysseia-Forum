"""Integration tests for Phase 3: D1 write-budget guard, R2 + WebP compression, and 3-mode auth."""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from PIL import Image

from ody_adapters.auth.cf_access import CloudflareAccessAuthProvider
from ody_adapters.auth.discord_oauth_cached import DiscordOAuthCachedAuthProvider
from ody_adapters.auth.local_auth import LocalAuthProvider, hash_password
from ody_adapters.media.cloudflare_r2 import CloudflareR2MediaCacheAdapter, compress_to_webp
from ody_adapters.storage.d1 import CloudflareD1SyncTarget
from ody_adapters.storage.sqlite import SQLiteStorageAdapter
from ody_adapters.tokenizer.rjieba_tokenizer import RjiebaTokenizer
from ody_core.models import IngestEnvelope
from ody_runtime.roles.sync_worker import push_delta_to_d1


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _make_hs256_jwt(payload: dict[str, Any], secret: str) -> str:
    hdr = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}).encode("utf-8"))
    pay = _b64url(json.dumps(payload).encode("utf-8"))
    sig = _b64url(hmac.new(secret.encode("utf-8"), f"{hdr}.{pay}".encode("ascii"), hashlib.sha256).digest())
    return f"{hdr}.{pay}.{sig}"


class _FakeS3Client:
    def __init__(self) -> None:
        self.store: dict[str, bytes] = {}

    def put_object(self, Bucket: str, Key: str, Body: bytes, ContentType: str) -> None:
        self.store[f"{Bucket}/{Key}"] = Body

    def get_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        key = f"{Bucket}/{Key}"
        if key not in self.store:
            raise KeyError(key)
        return {"Body": io.BytesIO(self.store[key])}

    def head_object(self, Bucket: str, Key: str) -> dict[str, Any]:
        key = f"{Bucket}/{Key}"
        if key not in self.store:
            raise KeyError(key)
        return {}


class Phase3IntegrationTests(unittest.TestCase):
    def test_d1_sync_respects_daily_budget_and_resumes(self) -> None:
        tok = RjiebaTokenizer()
        executed: list[tuple[str, list[Any]]] = []

        def fake_exec(sql: str, params: list[Any]) -> dict[str, Any]:
            executed.append((sql, params))
            return {"success": True, "result": []}

        target = CloudflareD1SyncTarget(executor=fake_exec)
        with tempfile.TemporaryDirectory() as tmp:
            storage = SQLiteStorageAdapter(Path(tmp) / "src.db")
            storage.migrate()
            for i in range(4):
                storage.upsert_thread_envelope(
                    IngestEnvelope(
                        source="discord_rest",
                        entity_type="thread",
                        payload={
                            "thread_id": f"900{i}",
                            "channel_id": "10",
                            "title": f"测试帖子 {i}",
                            "tags": [{"tag_id": f"t{i}", "name": "标签"}],
                        },
                    ),
                    tokenizer=tok,
                )

            # Each thread with 1 tag estimates 1 + 2 + 2 = 5 writes; budget 11 allows exactly 2 threads.
            run1 = push_delta_to_d1(
                storage=storage,
                target=target,
                daily_write_budget=11,
                batch_rows=10,
                quota_day_utc="2026-12-29",
            )
            self.assertTrue(run1["budget_hit"])
            self.assertEqual(run1["pushed_envelopes"], 2)
            self.assertEqual(run1["last_change_seq"], 2)

            # Same day re-run stops immediately (zero extra writes)
            run_same = push_delta_to_d1(
                storage=storage,
                target=target,
                daily_write_budget=11,
                batch_rows=10,
                quota_day_utc="2026-12-29",
            )
            self.assertTrue(run_same["budget_hit"])
            self.assertEqual(run_same["pushed_envelopes"], 0)

            # Next UTC day resumes seamlessly from seq 2
            run2 = push_delta_to_d1(
                storage=storage,
                target=target,
                daily_write_budget=20,
                batch_rows=10,
                quota_day_utc="2026-12-30",
            )
            self.assertFalse(run2["budget_hit"])
            self.assertEqual(run2["pushed_envelopes"], 2)
            self.assertEqual(run2["last_change_seq"], 4)
            storage.close()

    def test_r2_adapter_and_webp_compression(self) -> None:
        buf = io.BytesIO()
        Image.new("RGB", (1200, 800), color=(40, 120, 200)).save(buf, format="PNG")
        webp = compress_to_webp(buf.getvalue(), max_width=400, quality=75)
        self.assertGreater(len(webp), 0)
        with Image.open(io.BytesIO(webp)) as out_img:
            self.assertEqual(out_img.format, "WEBP")
            self.assertEqual(out_img.width, 400)

        r2 = CloudflareR2MediaCacheAdapter(bucket="ody-covers", s3_client=_FakeS3Client())
        key = r2.put_bytes("thread-1/cover", webp)
        self.assertTrue(key.endswith(".webp"))
        self.assertTrue(r2.exists("thread-1/cover"))
        self.assertEqual(r2.get_bytes("thread-1/cover"), webp)

    def test_three_auth_modes(self) -> None:
        now = int(time.time())
        # 1) CF Access JWT
        access_tok = _make_hs256_jwt(
            {"sub": "u1", "email": "owner@example.com", "aud": ["aud-1"], "iss": "https://team.cloudflareaccess.com", "exp": now + 300},
            "k",
        )
        cf = CloudflareAccessAuthProvider(
            expected_aud="aud-1",
            expected_iss="https://team.cloudflareaccess.com",
            signature_verifier=lambda tok, hdr: tok == access_tok,
        )
        self.assertIsNotNone(cf.authenticate({"CF-Access-Jwt-Assertion": access_tok}, {}))
        self.assertIsNone(cf.authenticate({"CF-Access-Jwt-Assertion": access_tok + "x"}, {}))
        # Fail-closed when no signature verifier provided
        self.assertIsNone(CloudflareAccessAuthProvider(expected_aud="aud-1").authenticate({"CF-Access-Jwt-Assertion": access_tok}, {}))

        # 2) Built-in local scrypt auth
        pw_hash = hash_password("correct-horse-battery")
        local = LocalAuthProvider(session_secret="super-secret", password_hash=pw_hash)
        self.assertIsNone(local.login("wrong"))
        sess = local.login("correct-horse-battery")
        assert sess is not None
        self.assertIsNotNone(local.authenticate({"Authorization": f"Bearer {sess}"}, {}))
        self.assertIsNone(local.authenticate({"Authorization": f"Bearer {sess}a"}, {}))

        # 3) Discord OAuth with TTL role cache (checks upstream ONLY ONCE)
        calls = {"n": 0}

        def role_check(uid: str) -> bool:
            calls["n"] += 1
            return uid == "42"

        disc_tok = _make_hs256_jwt({"id": "42", "username": "neo", "exp": now + 300}, "jwt-secret")
        oauth = DiscordOAuthCachedAuthProvider(jwt_secret="jwt-secret", role_checker=role_check, ttl_seconds=3600)
        self.assertIsNotNone(oauth.authenticate({"Authorization": f"Bearer {disc_tok}"}, {}))
        self.assertIsNotNone(oauth.authenticate({"Authorization": f"Bearer {disc_tok}"}, {}))
        self.assertEqual(calls["n"], 1)


if __name__ == "__main__":
    unittest.main()
