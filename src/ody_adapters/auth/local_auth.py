"""Built-in single-user local AuthProvider using scrypt password hash + HMAC session tokens."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time

from ody_adapters.auth.roles import resolve_admin_roles
from ody_core.models import Principal


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    salt_bytes = salt if salt is not None else os.urandom(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt_bytes, n=2**14, r=8, p=1, dklen=32)
    return f"scrypt${base64.b64encode(salt_bytes).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, salt_b64, digest_b64 = stored.split("$", 2)
        if scheme != "scrypt":
            return False
        salt_bytes = base64.b64decode(salt_b64)
        expected = base64.b64decode(digest_b64)
        actual = hashlib.scrypt(password.encode("utf-8"), salt=salt_bytes, n=2**14, r=8, p=1, dklen=32)
        return hmac.compare_digest(actual, expected)
    except ValueError:
        return False


class LocalAuthProvider:
    name = "local_auth"

    def __init__(
        self,
        *,
        session_secret: str | None = None,
        password_hash: str | None = None,
        ttl_seconds: int = 7 * 24 * 3600,
    ) -> None:
        self._secret = (session_secret or os.environ.get("ODY_SESSION_SECRET", "")).encode("utf-8")
        self._password_hash = (password_hash or os.environ.get("ODY_LOCAL_PASSWORD_HASH", "")).strip()
        self.ttl_seconds = ttl_seconds

    def issue_token(self, subject: str = "owner", display_name: str = "Owner") -> str:
        if not self._secret:
            raise RuntimeError("ODY_SESSION_SECRET must be set to issue local auth tokens")
        payload = {"sub": subject, "name": display_name, "exp": int(time.time()) + self.ttl_seconds}
        body = base64.urlsafe_b64encode(json.dumps(payload).encode("utf-8")).rstrip(b"=").decode("ascii")
        sig = hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).digest()
        sig_b64 = base64.urlsafe_b64encode(sig).rstrip(b"=").decode("ascii")
        return f"{body}.{sig_b64}"

    def login(self, password: str, *, subject: str = "owner") -> str | None:
        if not self._password_hash or not verify_password(password, self._password_hash):
            return None
        return self.issue_token(subject=subject)

    def authenticate(self, headers: dict[str, str], cookies: dict[str, str]) -> Principal | None:
        if not self._secret:
            return None
        lowered = {k.lower(): v for k, v in headers.items()}
        token = ""
        auth_hdr = lowered.get("authorization", "")
        if auth_hdr.lower().startswith("bearer "):
            token = auth_hdr[7:].strip()
        if not token:
            token = cookies.get("ody_session", "").strip()
        if not token or token.count(".") != 1:
            return None
        body, sig_b64 = token.split(".", 1)
        expected_sig = base64.urlsafe_b64encode(
            hmac.new(self._secret, body.encode("ascii"), hashlib.sha256).digest()
        ).rstrip(b"=").decode("ascii")
        if not hmac.compare_digest(sig_b64, expected_sig):
            return None
        pad = "=" * ((4 - len(body) % 4) % 4)
        try:
            payload = json.loads(base64.urlsafe_b64decode(body + pad).decode("utf-8"))
        except (ValueError, json.JSONDecodeError):
            return None
        if int(payload.get("exp") or 0) <= int(time.time()):
            return None
        sub = str(payload.get("sub") or "owner")
        roles = resolve_admin_roles(subject=sub)
        if not roles and sub == "owner" and os.environ.get("ODY_LOCAL_OWNER_IS_ADMIN", "true").lower() == "true":
            roles = ["admin"]
        return Principal(
            subject=sub,
            provider=self.name,
            display_name=str(payload.get("name") or "Owner"),
            roles=roles,
        )
