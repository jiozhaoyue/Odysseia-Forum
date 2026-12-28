"""Pure domain DTOs and normalization helpers for personal/community data and backups.

Compatible with:
- odysseia-backup-v2 (native full-site export/import envelope)
- odysseia-forum-v1 (original SQLModel DB tables: booklist, booklist_item,
  user_collection, thread_follow, user_search_preferences,
  user_update_preference, banner_carousel)
- odysseia-crawler (booklists, booklist_items tables)
"""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ody_core.models import utc_now_iso

COLLECTION_TYPE_THREAD = 1
COLLECTION_TYPE_BOOKLIST = 2

BACKUP_FORMAT = "odysseia-backup-v2"
COMPATIBLE_FORMATS = ["odysseia-backup-v2", "odysseia-forum-v1", "odysseia-crawler-v2"]


class BooklistRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    booklist_id: str
    owner_id: str
    title: str
    description: str | None = None
    cover_image_url: str | None = None
    is_public: bool = False
    display_type: int = 1
    item_count: int = 0
    collection_count: int = 0
    view_count: int = 0
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class BooklistItemRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_id: str
    booklist_id: str
    thread_id: str
    comment: str | None = None
    display_order: int = 0
    added_at: str = Field(default_factory=utc_now_iso)


class UserCollectionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str
    target_type: Literal[1, 2] = COLLECTION_TYPE_THREAD
    target_id: str
    note: str | None = None
    created_at: str = Field(default_factory=utc_now_iso)


class ThreadFollowRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str
    thread_id: str
    followed_at: str = Field(default_factory=utc_now_iso)
    last_viewed_at: str | None = None


class UserSearchPreferencesRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str
    guild_id: str = "0"
    preferred_channels: list[str] = Field(default_factory=list)
    include_authors: list[str] = Field(default_factory=list)
    exclude_authors: list[str] = Field(default_factory=list)
    created_after: str | None = None
    created_before: str | None = None
    active_after: str | None = None
    active_before: str | None = None
    include_tags: list[str] = Field(default_factory=list)
    exclude_tags: list[str] = Field(default_factory=list)
    include_keywords: str = ""
    exclude_keywords: str = ""
    exclude_keyword_exemption_markers: list[str] = Field(default_factory=lambda: ["禁", "🈲"])
    preview_image_mode: str = "thumbnail"
    results_per_page: int = 20
    sort_method: str = "comprehensive"
    custom_base_sort: str = "comprehensive"


class UserUpdatePreferenceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str
    thread_id: str
    auto_sync: bool = False
    no_remind: bool = False


class BannerItemRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    banner_id: str
    thread_id: str
    title: str = ""
    cover_image_url: str
    target_scope: str = "global"
    applicant_id: str = ""
    status: str = "approved"
    display_order: int = 0
    created_at: str = Field(default_factory=utc_now_iso)


def _as_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return []
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, list):
                return [str(x) for x in parsed if x is not None and str(x) != ""]
        except json.JSONDecodeError:
            return [s.strip() for s in stripped.split(",") if s.strip()]
    if isinstance(value, (list, tuple, set)):
        return [str(x) for x in value if x is not None and str(x) != ""]
    return []


def _as_iso(value: Any, fallback: str) -> str:
    if value is None or value == "":
        return fallback
    if isinstance(value, (int, float)):
        from datetime import UTC, datetime

        ts = float(value)
        if ts > 1e12:
            ts /= 1000.0
        return datetime.fromtimestamp(ts, tz=UTC).isoformat()
    return str(value)


def normalize_backup_payload(
    raw: dict[str, Any],
    *,
    owner_override: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Normalize v2, v1 SQLModel, or crawler JSON dumps into canonical entity lists."""
    now = utc_now_iso()
    out: dict[str, list[dict[str, Any]]] = {
        "booklists": [],
        "booklist_items": [],
        "user_collections": [],
        "thread_follows": [],
        "user_search_preferences": [],
        "user_update_preferences": [],
        "banners": [],
    }

    data = raw.get("data") if isinstance(raw.get("data"), dict) else raw

    # Accept both plural v2 keys and singular original v1 table names.
    raw_booklists = data.get("booklists") or data.get("booklist") or []
    for idx, item in enumerate(raw_booklists):
        if not isinstance(item, dict):
            continue
        bid = str(item.get("booklist_id") or item.get("id") or f"imp-bl-{idx + 1}")
        owner = owner_override if owner_override else str(item.get("owner_id") or "owner")
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        rec = BooklistRecord(
            booklist_id=bid,
            owner_id=owner,
            title=title,
            description=item.get("description"),
            cover_image_url=item.get("cover_image_url"),
            is_public=bool(item.get("is_public", False)),
            display_type=int(item.get("display_type") or 1),
            item_count=int(item.get("item_count") or 0),
            collection_count=int(item.get("collection_count") or 0),
            view_count=int(item.get("view_count") or 0),
            created_at=_as_iso(item.get("created_at") or item.get("synced_ms"), now),
            updated_at=_as_iso(item.get("updated_at") or item.get("created_at") or item.get("synced_ms"), now),
        )
        out["booklists"].append(rec.model_dump())

    raw_items = data.get("booklist_items") or data.get("booklist_item") or []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            continue
        bid = str(item.get("booklist_id") or "")
        tid = str(item.get("thread_id") or "")
        if not bid or not tid:
            continue
        item_id = str(item.get("item_id") or item.get("booklist_item_id") or item.get("id") or f"{bid}:{tid}")
        order_val = item.get("display_order")
        if order_val is None:
            order_val = item.get("position", idx)
        rec = BooklistItemRecord(
            item_id=item_id,
            booklist_id=bid,
            thread_id=tid,
            comment=item.get("comment"),
            display_order=int(order_val or 0),
            added_at=_as_iso(item.get("added_at") or item.get("created_at"), now),
        )
        out["booklist_items"].append(rec.model_dump())

    raw_cols = data.get("user_collections") or data.get("collections") or data.get("user_collection") or []
    for item in raw_cols:
        if not isinstance(item, dict):
            continue
        tid = str(item.get("target_id") or item.get("thread_id") or "")
        if not tid:
            continue
        uid = owner_override if owner_override else str(item.get("user_id") or "owner")
        ttype_raw = int(item.get("target_type") or COLLECTION_TYPE_THREAD)
        ttype: Literal[1, 2] = COLLECTION_TYPE_BOOKLIST if ttype_raw == COLLECTION_TYPE_BOOKLIST else COLLECTION_TYPE_THREAD
        rec = UserCollectionRecord(
            user_id=uid,
            target_type=ttype,
            target_id=tid,
            note=item.get("note"),
            created_at=_as_iso(item.get("created_at"), now),
        )
        out["user_collections"].append(rec.model_dump())

    raw_follows = data.get("thread_follows") or data.get("follows") or data.get("thread_follow") or []
    for item in raw_follows:
        if not isinstance(item, dict):
            continue
        tid = str(item.get("thread_id") or "")
        if not tid:
            continue
        uid = owner_override if owner_override else str(item.get("user_id") or "owner")
        lv = item.get("last_viewed_at")
        rec = ThreadFollowRecord(
            user_id=uid,
            thread_id=tid,
            followed_at=_as_iso(item.get("followed_at") or item.get("created_at"), now),
            last_viewed_at=_as_iso(lv, now) if lv else None,
        )
        out["thread_follows"].append(rec.model_dump())

    raw_prefs = (
        data.get("user_search_preferences")
        or data.get("preferences")
        or []
    )
    if isinstance(raw_prefs, dict):
        raw_prefs = [raw_prefs]
    for item in raw_prefs:
        if not isinstance(item, dict):
            continue
        uid = owner_override if owner_override else str(item.get("user_id") or "owner")
        markers = _as_str_list(item.get("exclude_keyword_exemption_markers"))
        rec = UserSearchPreferencesRecord(
            user_id=uid,
            guild_id=str(item.get("guild_id") or "0"),
            preferred_channels=_as_str_list(item.get("preferred_channels") or item.get("preferred_channels_json")),
            include_authors=_as_str_list(item.get("include_authors") or item.get("include_authors_json")),
            exclude_authors=_as_str_list(item.get("exclude_authors") or item.get("exclude_authors_json")),
            created_after=item.get("created_after"),
            created_before=item.get("created_before"),
            active_after=item.get("active_after"),
            active_before=item.get("active_before"),
            include_tags=_as_str_list(item.get("include_tags") or item.get("include_tags_json")),
            exclude_tags=_as_str_list(item.get("exclude_tags") or item.get("exclude_tags_json")),
            include_keywords=str(item.get("include_keywords") or ""),
            exclude_keywords=str(item.get("exclude_keywords") or ""),
            exclude_keyword_exemption_markers=markers or ["禁", "🈲"],
            preview_image_mode=str(item.get("preview_image_mode") or "thumbnail"),
            results_per_page=max(1, min(100, int(item.get("results_per_page") or 20))),
            sort_method=str(item.get("sort_method") or "comprehensive"),
            custom_base_sort=str(item.get("custom_base_sort") or "comprehensive"),
        )
        out["user_search_preferences"].append(rec.model_dump())

    raw_uprefs = data.get("user_update_preferences") or data.get("user_update_preference") or []
    for item in raw_uprefs:
        if not isinstance(item, dict):
            continue
        tid = str(item.get("thread_id") or "")
        if not tid:
            continue
        uid = owner_override if owner_override else str(item.get("user_id") or "owner")
        rec = UserUpdatePreferenceRecord(
            user_id=uid,
            thread_id=tid,
            auto_sync=bool(item.get("auto_sync", False)),
            no_remind=bool(item.get("no_remind", False)),
        )
        out["user_update_preferences"].append(rec.model_dump())

    raw_banners = data.get("banners") or data.get("banner_items") or data.get("banner_carousel") or []
    for idx, item in enumerate(raw_banners):
        if not isinstance(item, dict):
            continue
        tid = str(item.get("thread_id") or "")
        cover = str(item.get("cover_image_url") or "").strip()
        if not tid or not cover:
            continue
        bid = str(item.get("banner_id") or item.get("id") or f"bn-{tid}-{idx + 1}")
        applicant = owner_override if owner_override else str(item.get("applicant_id") or "")
        rec = BannerItemRecord(
            banner_id=bid,
            thread_id=tid,
            title=str(item.get("title") or ""),
            cover_image_url=cover,
            target_scope=str(item.get("target_scope") or item.get("channel_id") or "global"),
            applicant_id=applicant,
            status=str(item.get("status") or "approved"),
            display_order=int(item.get("display_order") or idx),
            created_at=_as_iso(item.get("created_at"), now),
        )
        out["banners"].append(rec.model_dump())

    return out
