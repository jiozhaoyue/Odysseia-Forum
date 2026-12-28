"""Abstract hexagonal port contracts (Protocol interfaces)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from typing import Any, Protocol, runtime_checkable

from ody_core.models import (
    AuthorRecord,
    ChannelMappingRule,
    ChannelRecord,
    DeltaBatch,
    IngestEnvelope,
    JobRecord,
    Principal,
    RateLimitPermit,
    SearchQuery,
    SearchResult,
    ThreadRecord,
)


@runtime_checkable
class TokenizerAdapter(Protocol):
    name: str

    def tokenize(self, text: str) -> str:
        """Return space-delimited lowercase tokens for FTS5/tsvector indexing."""
        ...

    def tokenize_query(self, text: str) -> list[str]:
        """Return lowercase tokens for query execution."""
        ...


@runtime_checkable
class RateLimitAdapter(Protocol):
    name: str

    async def acquire(self, route_key: str) -> RateLimitPermit:
        ...

    async def release(self, route_key: str) -> None:
        ...

    async def observe_headers(self, route_key: str, headers: dict[str, str]) -> None:
        ...

    async def observe_429(
        self, route_key: str, retry_after: float, is_global: bool = False
    ) -> None:
        ...

    async def observe_success(self, route_key: str) -> None:
        ...

    async def stats(self) -> dict[str, Any]:
        ...


@runtime_checkable
class StorageAdapter(Protocol):
    name: str

    def migrate(self) -> None:
        ...

    def health(self) -> dict[str, Any]:
        ...

    def upsert_channel(self, channel: ChannelRecord) -> None:
        ...

    def list_channels(self, guild_id: str | None = None) -> list[ChannelRecord]:
        ...

    def get_author(self, author_id: str, now_iso: str | None = None) -> AuthorRecord | None:
        ...

    def upsert_author(self, author: AuthorRecord) -> None:
        ...

    def get_thread(self, thread_id: str) -> ThreadRecord | None:
        ...

    def upsert_thread_envelope(
        self,
        envelope: IngestEnvelope,
        tokenizer: TokenizerAdapter | None = None,
    ) -> tuple[bool, int]:
        """Merge and persist thread envelope. Returns (changed, change_seq)."""
        ...

    def upsert_attachments(self, attachments: Sequence[dict[str, Any]]) -> int:
        ...

    def record_thread_missing(
        self,
        thread_id: str,
        *,
        soft_delete_threshold: int,
        recheck_after_hours: int,
        observed_at: str | None = None,
    ) -> bool:
        """Record a confirmed 404 (never call for 429/403/5xx). Returns True if soft-deleted."""
        ...

    def list_tags(self, channel_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        ...

    def export_delta(self, since_seq: int, limit: int = 500) -> DeltaBatch:
        ...

    def reindex_fts(self, tokenizer: TokenizerAdapter) -> int:
        ...

    def get_sync_state(self, target_name: str) -> dict[str, Any]:
        ...

    def update_sync_state(
        self,
        target_name: str,
        last_change_seq: int,
        rows_written_delta: int = 0,
        quota_day_utc: str | None = None,
    ) -> None:
        ...

    def close(self) -> None:
        ...


@runtime_checkable
class SearchAdapter(Protocol):
    name: str

    def search(
        self,
        query: SearchQuery,
        *,
        channel_mappings: dict[str, list[ChannelMappingRule]] | None = None,
        total_display_count: int = 1,
        exploration_factor: float = 1.0,
        strength_weight: float = 1.0,
    ) -> SearchResult:
        ...

    def get_detail(self, thread_id: str) -> dict[str, Any] | None:
        ...


@runtime_checkable
class JobQueueAdapter(Protocol):
    name: str

    def enqueue(
        self,
        *,
        dedupe_key: str,
        kind: str,
        payload: dict[str, Any],
        priority: int = 5,
        run_after: float = 0.0,
    ) -> bool:
        """Idempotently enqueue job. Returns True if newly created."""
        ...

    def claim(self, owner: str, limit: int = 1, lease_seconds: int = 90) -> list[JobRecord]:
        ...

    def heartbeat(self, job_id: str, owner: str, lease_seconds: int = 90) -> bool:
        ...

    def ack(self, job_id: str, owner: str) -> None:
        ...

    def nack(
        self,
        job_id: str,
        owner: str,
        error: str,
        delay_seconds: float,
        max_attempts: int = 5,
    ) -> None:
        ...

    def stats(self) -> dict[str, int]:
        ...


@runtime_checkable
class SourceAdapter(Protocol):
    name: str

    def iter_envelopes(self) -> AsyncIterator[IngestEnvelope]:
        ...


@runtime_checkable
class AuthProvider(Protocol):
    name: str

    def authenticate(self, headers: dict[str, str], cookies: dict[str, str]) -> Principal | None:
        ...


@runtime_checkable
class MediaCacheAdapter(Protocol):
    name: str

    def put_bytes(self, key: str, data: bytes, content_type: str = "image/webp") -> str:
        ...

    def get_bytes(self, key: str) -> bytes | None:
        ...

    def exists(self, key: str) -> bool:
        ...
