"""Cloudflare Access (Zero Trust) JWT AuthProvider (zero Discord OAuth, zero 429)."""

from __future__ import annotations

import base64
import json
import os
import time
from collections.abc import Callable
from typing import Any

from ody_adapters.auth.roles import resolve_admin_roles
from ody_core.models import Principal


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode(segment + pad)


JwtSignatureVerifier = Callable[[str, dict[str, Any]], bool]


class CloudflareAccessAuthProvider:
    """Validates `CF-Access-Jwt-Assertion` issued by Cloudflare Zero Trust Access.

    In production behind Cloudflare Access, pass a JWKS RSA verifier callback (or
    deploy behind the CF Worker / Tunnel origin check that validates signatures).
    """

    name = "cf_access"

    def __init__(
        self,
        *,
        expected_aud: str | None = None,
        expected_iss: str | None = None,
        signature_verifier: JwtSignatureVerifier | None = None,
        require_signature_verifier: bool = True,
    ) -> None:
        self.expected_aud = (expected_aud or os.environ.get("ODY_CF_ACCESS_AUD", "")).strip()
        self.expected_iss = (expected_iss or os.environ.get("ODY_CF_ACCESS_ISS", "")).strip().rstrip("/")
        self._verifier = signature_verifier
        self._require_verifier = require_signature_verifier

    def authenticate(self, headers: dict[str, str], cookies: dict[str, str]) -> Principal | None:
        lowered = {k.lower(): v for k, v in headers.items()}
        token = lowered.get("cf-access-jwt-assertion", "").strip() or cookies.get("CF_Authorization", "").strip()
        if not token or token.count(".") != 2:
            return None
        if self._require_verifier and self._verifier is None:
            return None

        try:
            header_b64, payload_b64, _sig = token.split(".")
            header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
            payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        except (ValueError, json.JSONDecodeError):
            return None

        if self._verifier is not None and not self._verifier(token, header):
            return None

        now = int(time.time())
        if int(payload.get("exp") or 0) <= now:
            return None
        if self.expected_aud:
            aud = payload.get("aud")
            aud_list = aud if isinstance(aud, list) else [aud]
            if self.expected_aud not in aud_list:
                return None
        if self.expected_iss and str(payload.get("iss") or "").rstrip("/") != self.expected_iss:
            return None

        subject = str(payload.get("sub") or payload.get("email") or "")
        if not subject:
            return None
        email = str(payload.get("email") or "")
        return Principal(
            subject=subject,
            provider=self.name,
            display_name=email or subject,
            roles=resolve_admin_roles(subject=subject, email=email),
        )
