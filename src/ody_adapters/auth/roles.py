"""Shared fail-closed RBAC role resolution helper across Python AuthProviders."""

from __future__ import annotations

import os
from collections.abc import Iterable


def _split_csv(raw: str) -> set[str]:
    return {part.strip() for part in str(raw or "").split(",") if part.strip()}


def resolve_admin_roles(
    *,
    subject: str = "",
    email: str = "",
    discord_roles: Iterable[str] = (),
    admin_emails: str | None = None,
    admin_user_ids: str | None = None,
    admin_role_ids: str | None = None,
) -> list[str]:
    """Return ['admin'] iff principal matches an explicit admin allowlist; else []."""
    emails_cfg = _split_csv(os.environ.get("ODY_ADMIN_EMAILS", "") if admin_emails is None else admin_emails)
    emails_lower = {e.lower() for e in emails_cfg}
    users_cfg = _split_csv(os.environ.get("ODY_ADMIN_USER_IDS", "") if admin_user_ids is None else admin_user_ids)
    roles_cfg = _split_csv(os.environ.get("ODY_ADMIN_ROLE_IDS", "") if admin_role_ids is None else admin_role_ids)

    clean_email = str(email or "").strip().lower()
    clean_sub = str(subject or "").strip()
    matched = (
        (bool(clean_email) and clean_email in emails_lower)
        or (bool(clean_sub) and clean_sub in users_cfg)
        or (bool(roles_cfg) and any(str(r) in roles_cfg for r in discord_roles))
    )
    return ["admin"] if matched else []
