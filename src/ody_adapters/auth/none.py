"""Loopback-only anonymous AuthProvider for local single-user debugging."""

from __future__ import annotations

from ody_core.models import Principal


class AnonymousAuthProvider:
    name = "none"

    def authenticate(self, headers: dict[str, str], cookies: dict[str, str]) -> Principal | None:
        return Principal(subject="local-loopback", provider=self.name, display_name="Local User")
