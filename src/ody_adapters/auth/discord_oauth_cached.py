"""Cached Discord OAuth2 role-check AuthProvider (TTL cache eliminates checkauth 429 storms)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import threading
import time
from collections.abc import Callable

from ody_adapters.auth.roles import resolve_admin_roles
from ody_core.models import Principal

RoleChecker = Callable[[str], bool]


class DiscordOAuthCachedAuthProvider:
    name = "discord_oauth_cached"

    def __init__(
        self,
        *,
        jwt_secret: str | None = None,
        role_checker: RoleChecker | None = None,
        ttl_seconds: int = 6 * 3600,
        negative_ttl_seconds: int = 300,
    ) -> None:
        self._secret = (jwt_secret or os.environ.get("ODY_SESSION_SECRET", "")).encode("utf-8")
        self._role_checker = role_checker
        self.ttl_seconds = ttl_seconds
        self.negative_ttl_seconds = negative_ttl_seconds
        self._lock = threading.Lock()
        self._role_cache: dict[str, tuple[bool, float]] = {}

    def _verify_hs256(self, token: str) -> dict | None:
        if not self._secret or token.count(".") != 2:
            return None
        hdr_b64, pay_b64, sig_b64 = token.split(".")
        signed = f"{hdr_b64}.{pay_b64}".encode("ascii")
        expected = base64.urlsafe_b64encode(
            hmac.new(self._secret, signed, hashlib.sha256).digest()
        ).rstrip(b"=").decode("ascii")
        if not hmac.compare_digest(sig_b64, expected):
            return None
        pad = "=" * ((4 - len(pay_b64) % 4) % 4)
        try:
            payload = json.loads(base64.urlsafe_b64decode(pay_b64 + pad).decode("utf-8"))
        except (ValueError, json.JSONDecodeError):
            return None
        if int(payload.get("exp") or 0) <= int(time.time()):
            return None
        return payload

    def _has_role_cached(self, user_id: str) -> bool:
        if self._role_checker is None:
            return True
        now = time.monotonic()
        with self._lock:
            cached = self._role_cache.get(user_id)
            if cached and cached[1] > now:
                return cached[0]
        allowed = bool(self._role_checker(user_id))
        ttl = self.ttl_seconds if allowed else self.negative_ttl_seconds
        with self._lock:
            self._role_cache[user_id] = (allowed, now + ttl)
        return allowed

    def authenticate(self, headers: dict[str, str], cookies: dict[str, str]) -> Principal | None:
        lowered = {k.lower(): v for k, v in headers.items()}
        token = ""
        auth_hdr = lowered.get("authorization", "")
        if auth_hdr.lower().startswith("bearer "):
            token = auth_hdr[7:].strip()
        if not token:
            token = cookies.get("session", "").strip()
        if not token:
            return None
        payload = self._verify_hs256(token)
        if not payload:
            return None
        uid = str(payload.get("id") or payload.get("sub") or "")
        if not uid or not self._has_role_cached(uid):
            return None
        raw_roles = payload.get("roles") if isinstance(payload.get("roles"), list) else []
        return Principal(
            subject=uid,
            provider=self.name,
            display_name=str(payload.get("username") or uid),
            roles=resolve_admin_roles(subject=uid, discord_roles=[str(r) for r in raw_roles]),
        )
