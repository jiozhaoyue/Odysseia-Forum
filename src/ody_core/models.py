"""Canonical, dialect-agnostic domain DTOs."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    return utc_now().isoformat()


class TagRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tag_id: str
    channel_id: str = ""
    name: str


class ChannelRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel_id: str
    guild_id: str = ""
    name: str = ""
    kind: str = "forum"
    available_tags: list[TagRecord] = Field(default_factory=list)
    active_cursor: str | None = None
    archive_before_ts: str | None = None
    last_discovered_at: str | None = None
    last_reconciled_at: str | None = None


class AuthorRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    author_id: str
    name: str = ""
    global_name: str | None = None
    display_name: str = ""
    avatar_url: str | None = None
    is_negative_cached: bool = False
    fetched_at: str = Field(default_factory=utc_now_iso)
    expires_at: str | None = None


class AttachmentRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attachment_id: str
    thread_id: str
    filename: str = ""
    content_type: str = ""
    size_bytes: int | None = None
    source_url: str | None = None
    local_rel_path: str | None = None
    r2_key: str | None = None
    sha256: str | None = None


class ThreadRecord(BaseModel):
    """Canonical normalized thread metadata record.

    All Snowflake IDs are represented as strings to avoid JS precision loss.
    """

    model_config = ConfigDict(extra="forbid")

    thread_id: str
    guild_id: str = ""
    channel_id: str = ""
    author_id: str = ""
    title: str = ""
    first_message_content: str = ""
    first_message_excerpt: str = ""
    created_at: str | None = None
    last_active_at: str | None = None
    archived_at: str | None = None
    is_archived: bool = False
    reaction_count: int = 0
    reply_count: int = 0
    latest_update_at: str | None = None
    latest_update_link: str | None = None
    display_count: int = 0
    collection_count: int = 0
    thumbnail_urls: list[str] = Field(default_factory=list)
    cover_key: str | None = None
    cover_status: Literal["none", "pending", "cached", "failed"] = "none"
    source_url_expires_at: str | None = None
    has_card: bool = False
    card_meta: dict[str, Any] = Field(default_factory=dict)
    is_rebuild: bool = False
    rebuild_status: Literal["normal", "ok", "missing_source"] = "normal"
    tags: list[TagRecord] = Field(default_factory=list)
    title_tokens: str = ""
    excerpt_tokens: str = ""
    primary_source: str = ""
    field_provenance: dict[str, dict[str, str]] = Field(default_factory=dict)
    content_hash: str = ""
    change_seq: int = 0
    updated_at: str = Field(default_factory=utc_now_iso)
    is_deleted: bool = False
    missing_since: str | None = None
    missing_count: int = 0
    next_recheck_at: str | None = None


class IngestEnvelope(BaseModel):
    """Immutable write-side envelope accepted by StorageAdapter."""

    model_config = ConfigDict(extra="forbid")

    schema_version: int = 2
    source: str
    observed_at: str = Field(default_factory=utc_now_iso)
    entity_type: Literal["channel", "author", "thread", "attachment"]
    payload: dict[str, Any]


class JobRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str
    dedupe_key: str
    kind: Literal["discover_channel", "fetch_thread", "fetch_author", "cache_cover", "sync_delta"]
    payload: dict[str, Any] = Field(default_factory=dict)
    priority: int = 5
    status: Literal["pending", "leased", "done", "dead"] = "pending"
    attempts: int = 0
    run_after: float = 0.0
    lease_owner: str | None = None
    lease_until: float = 0.0
    last_error: str | None = None


class ChannelMappingRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tag_name: str
    source_channel_ids: list[str] = Field(default_factory=list)


class SearchQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    guild_id: str | None = None
    channel_ids: list[str] = Field(default_factory=list)
    include_tags: list[str] = Field(default_factory=list)
    exclude_tags: list[str] = Field(default_factory=list)
    tag_logic: Literal["and", "or"] = "and"
    keywords: str | None = None
    exclude_keywords: str | None = None
    include_authors: list[str] = Field(default_factory=list)
    exclude_authors: list[str] = Field(default_factory=list)
    author_name: str | None = None
    created_after: str | None = None
    created_before: str | None = None
    active_after: str | None = None
    active_before: str | None = None
    reaction_count_range: str | None = None
    reply_count_range: str | None = None
    has_card: bool = False
    include_deleted: bool = False
    sort_method: Literal[
        "comprehensive", "created_at", "last_active", "reaction_count", "reply_count", "updated_at"
    ] = "comprehensive"
    sort_order: Literal["asc", "desc"] = "desc"
    limit: int = Field(default=24, ge=1, le=100)
    offset: int = Field(default=0, ge=0)
    exclude_thread_ids: list[str] = Field(default_factory=list)


class ThreadSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thread_id: str
    guild_id: str = ""
    channel_id: str = ""
    title: str
    author: AuthorRecord | None = None
    created_at: str | None = None
    last_active_at: str | None = None
    reaction_count: int = 0
    reply_count: int = 0
    display_count: int = 0
    first_message_excerpt: str = ""
    thumbnail_urls: list[str] = Field(default_factory=list)
    cover_key: str | None = None
    tags: list[str] = Field(default_factory=list)
    virtual_tags: list[str] = Field(default_factory=list)
    has_card: bool = False
    is_rebuild: bool = False
    rebuild_status: str = "normal"
    is_deleted: bool = False


class SearchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: int
    limit: int
    offset: int
    results: list[ThreadSummary] = Field(default_factory=list)
    available_tags: list[str] = Field(default_factory=list)
    virtual_tags: list[str] = Field(default_factory=list)


class RateLimitPermit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    granted: bool
    wait_seconds: float = 0.0
    reason: str = "ok"
    bucket_key: str = "global"


class Principal(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str
    provider: str
    display_name: str = ""
    roles: list[str] = Field(default_factory=list)


class DeltaBatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_seq: int
    to_seq: int
    envelopes: list[IngestEnvelope] = Field(default_factory=list)


class MediaRefreshResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thread_id: str
    thumbnail_urls: list[str] = Field(default_factory=list)
    status: Literal["ok", "cached", "cooldown", "rate_limited", "not_found", "error"]
    detail: str = ""
