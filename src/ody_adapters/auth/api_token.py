"""Constant-time Bearer token / X-API-Key AuthProvider."""

from __future__ import annotations

import hmac
import os

from ody_core.models import Principal


class ApiTokenAuthProvider:
    name = "api_token"

    def __init__(self, expected_token: str | None = None, *, env_var: str = "ODY_API_TOKEN") -> None:
        token = expected_token if expected_token is not None else os.environ.get(env_var, "")
        self._expected = token.strip()

    def authenticate(self, headers: dict[str, str], cookies: dict[str, str]) -> Principal | None:
        if not self._expected:
            return None
        lowered = {k.lower(): v for k, v in headers.items()}
        candidate = ""
        auth_hdr = lowered.get("authorization", "")
        if auth_hdr.lower().startswith("bearer "):
            candidate = auth_hdr[7:].strip()
        if not candidate:
            candidate = lowered.get("x-api-key", "").strip()
        if not candidate:
            candidate = cookies.get("ody_token", "").strip()
        if not candidate:
            return None
        if hmac.compare_digest(candidate, self._expected):
            return Principal(subject="api-token-user", provider=self.name, display_name="Token User")
        return None
