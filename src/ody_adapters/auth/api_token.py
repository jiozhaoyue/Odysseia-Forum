"""Constant-time Bearer token / X-API-Key AuthProvider."""

from __future__ import annotations

import hmac
import os

from ody_core.models import Principal


class ApiTokenAuthProvider:
    name = "api_token"

    def __init__(
        self,
        expected_token: str | None = None,
        *,
        env_var: str = "ODY_API_TOKEN",
        admin_token: str | None = None,
        admin_env_var: str = "ODY_ADMIN_API_TOKEN",
        api_token_is_admin: bool | None = None,
    ) -> None:
        token = expected_token if expected_token is not None else os.environ.get(env_var, "")
        self._expected = token.strip()
        admin_tok = admin_token if admin_token is not None else os.environ.get(admin_env_var, "")
        self._admin_expected = admin_tok.strip()
        self._api_token_is_admin = (
            api_token_is_admin
            if api_token_is_admin is not None
            else os.environ.get("ODY_API_TOKEN_IS_ADMIN", "").lower() == "true"
        )

    def authenticate(self, headers: dict[str, str], cookies: dict[str, str]) -> Principal | None:
        if not self._expected and not self._admin_expected:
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
        if self._admin_expected and hmac.compare_digest(candidate, self._admin_expected):
            return Principal(subject="admin", provider=self.name, display_name="Admin", roles=["admin"])
        if self._expected and hmac.compare_digest(candidate, self._expected):
            is_admin = (not self._admin_expected) and self._api_token_is_admin
            return Principal(
                subject="admin" if is_admin else "api-token-user",
                provider=self.name,
                display_name="Admin" if is_admin else "Token User",
                roles=["admin"] if is_admin else [],
            )
        return None
