"""Composition root wiring AppSettings to AdapterRegistry (zero module globals)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from ody_adapters.auth.api_token import ApiTokenAuthProvider
from ody_adapters.auth.cf_access import CloudflareAccessAuthProvider
from ody_adapters.auth.discord_oauth_cached import DiscordOAuthCachedAuthProvider
from ody_adapters.auth.local_auth import LocalAuthProvider
from ody_adapters.auth.none import AnonymousAuthProvider
from ody_adapters.media.cloudflare_r2 import CloudflareR2MediaCacheAdapter
from ody_adapters.media.local_disk import LocalDiskMediaCacheAdapter
from ody_adapters.queue.postgres_queue import PostgresJobQueueAdapter
from ody_adapters.queue.sqlite_queue import SQLiteJobQueueAdapter
from ody_adapters.ratelimit.http_egress_proxy import HttpEgressProxyRateLimitAdapter
from ody_adapters.ratelimit.inprocess import InProcessRateLimitAdapter
from ody_adapters.ratelimit.local_coordinator import LocalCoordinatorRateLimitClient
from ody_adapters.search.postgres_fts import PostgresFTSSearchAdapter
from ody_adapters.search.sqlite_fts5 import SQLiteFTS5SearchAdapter
from ody_adapters.source.discord_rest import DiscordReadOnlyRestClient
from ody_adapters.storage.personal_postgres import PostgresPersonalStore
from ody_adapters.storage.personal_sqlite import SqlitePersonalStore
from ody_adapters.storage.postgres import PostgresStorageAdapter
from ody_adapters.storage.sqlite import SQLiteStorageAdapter
from ody_adapters.tokenizer.cjk_bigram import CjkBigramTokenizer
from ody_adapters.tokenizer.rjieba_tokenizer import RjiebaTokenizer
from ody_core.paths import get_data_root, get_db_path
from ody_core.registry import AdapterRegistry, default_registry
from ody_core.settings import AppSettings


def register_builtin_adapters(registry: AdapterRegistry = default_registry) -> None:
    registry.register("tokenizer", "cjk_bigram", lambda settings: CjkBigramTokenizer())
    registry.register("tokenizer", "rjieba", lambda settings: RjiebaTokenizer())

    registry.register(
        "storage",
        "sqlite",
        lambda settings, read_only=False: SQLiteStorageAdapter(
            resolve_db_path(settings),
            busy_timeout_ms=settings.storage.busy_timeout_ms,
            journal_mode=settings.storage.journal_mode,
            synchronous=settings.storage.synchronous,
            read_only=read_only,
        ),
    )
    registry.register(
        "storage",
        "postgres",
        lambda settings, read_only=False: PostgresStorageAdapter(
            settings.storage.dsn,
            read_only=read_only,
        ),
    )

    registry.register(
        "search",
        "sqlite_fts5",
        lambda settings, tokenizer: SQLiteFTS5SearchAdapter(
            resolve_db_path(settings),
            tokenizer,
            busy_timeout_ms=settings.storage.busy_timeout_ms,
        ),
    )
    registry.register(
        "search",
        "postgres_fts",
        lambda settings, tokenizer: PostgresFTSSearchAdapter(
            settings.storage.dsn,
            tokenizer,
        ),
    )

    registry.register(
        "queue",
        "sqlite_queue",
        lambda settings: SQLiteJobQueueAdapter(
            resolve_queue_db_path(settings),
            busy_timeout_ms=settings.storage.busy_timeout_ms,
        ),
    )
    registry.register(
        "queue",
        "postgres_queue",
        lambda settings: PostgresJobQueueAdapter(settings.storage.dsn),
    )

    registry.register(
        "ratelimit",
        "inprocess",
        lambda settings: InProcessRateLimitAdapter(
            global_rps=settings.ratelimit.global_rps,
            bucket_rps=settings.ratelimit.bucket_rps,
            max_inflight=settings.ratelimit.max_inflight,
            cb_threshold=settings.ratelimit.cb_threshold,
            cb_cooldown_s=settings.ratelimit.cb_cooldown_s,
            jitter_ratio=settings.ratelimit.jitter_ratio,
        ),
    )
    registry.register(
        "ratelimit",
        "local_coordinator",
        lambda settings: LocalCoordinatorRateLimitClient(settings.ratelimit.coordinator_url),
    )
    registry.register(
        "ratelimit",
        "http_egress_proxy",
        lambda settings: HttpEgressProxyRateLimitAdapter(
            settings.ratelimit.egress_proxy_url,
            max_inflight=settings.ratelimit.max_inflight,
        ),
    )

    registry.register(
        "auth",
        "api_token",
        lambda settings: ApiTokenAuthProvider(env_var=settings.auth.api_token_env),
    )
    registry.register("auth", "cf_access", lambda settings: CloudflareAccessAuthProvider())
    registry.register("auth", "local_auth", lambda settings: LocalAuthProvider())
    registry.register("auth", "discord_oauth_cached", lambda settings: DiscordOAuthCachedAuthProvider())
    registry.register("auth", "none", lambda settings: AnonymousAuthProvider())

    registry.register(
        "media",
        "local_disk",
        lambda settings: LocalDiskMediaCacheAdapter(resolve_data_root(settings)),
    )
    registry.register(
        "media",
        "cloudflare_r2",
        lambda settings: CloudflareR2MediaCacheAdapter(),
    )


def resolve_data_root(settings: AppSettings) -> Path:
    return get_data_root(settings.data_root or None)


def resolve_db_path(settings: AppSettings) -> Path:
    return get_db_path(resolve_data_root(settings), settings.storage.db_path or None)


def resolve_queue_db_path(settings: AppSettings) -> Path:
    return resolve_db_path(settings).with_name("jobs.db")


def build_tokenizer(settings: AppSettings, registry: AdapterRegistry = default_registry) -> Any:
    register_builtin_adapters(registry)
    return registry.resolve("tokenizer", settings.tokenizer.adapter)(settings)


def build_storage(
    settings: AppSettings,
    *,
    read_only: bool = False,
    registry: AdapterRegistry = default_registry,
) -> Any:
    register_builtin_adapters(registry)
    return registry.resolve("storage", settings.storage.adapter)(settings, read_only=read_only)


def build_search(
    settings: AppSettings,
    tokenizer: Any,
    registry: AdapterRegistry = default_registry,
) -> Any:
    register_builtin_adapters(registry)
    return registry.resolve("search", settings.search.adapter)(settings, tokenizer)


def build_queue(settings: AppSettings, registry: AdapterRegistry = default_registry) -> Any:
    register_builtin_adapters(registry)
    return registry.resolve("queue", settings.queue.adapter)(settings)


def build_ratelimiter(settings: AppSettings, registry: AdapterRegistry = default_registry) -> Any:
    register_builtin_adapters(registry)
    return registry.resolve("ratelimit", settings.ratelimit.adapter)(settings)


def build_auth(settings: AppSettings, registry: AdapterRegistry = default_registry) -> Any:
    register_builtin_adapters(registry)
    return registry.resolve("auth", settings.auth.adapter)(settings)


def build_media_cache(settings: AppSettings, registry: AdapterRegistry = default_registry) -> Any:
    register_builtin_adapters(registry)
    return registry.resolve("media", settings.media.adapter)(settings)


def build_personal_store(settings: AppSettings) -> Any:
    if settings.storage.adapter == "postgres":
        return PostgresPersonalStore(settings.storage.dsn)
    return SqlitePersonalStore(
        resolve_db_path(settings),
        busy_timeout_ms=settings.storage.busy_timeout_ms,
    )


def build_archive_store(settings: AppSettings, *, read_only: bool = True) -> Any:
    if settings.storage.adapter != "sqlite":
        return None
    from ody_adapters.storage.archive_sqlite import SQLiteArchiveStore

    return SQLiteArchiveStore(resolve_db_path(settings), read_only=read_only)


def build_discord_client(
    settings: AppSettings,
    rate_limiter: Any,
    *,
    bot_token: str | None = None,
    auth_prefix: str | None = None,
    transport: Any = None,
) -> DiscordReadOnlyRestClient:
    token = (bot_token if bot_token is not None else os.environ.get(settings.source.bot_token_env, "")).strip()
    if not token and transport is None:
        raise RuntimeError(
            f"Missing Discord token in environment variable {settings.source.bot_token_env}"
        )
    effective_prefix = settings.source.auth_prefix if auth_prefix is None else auth_prefix
    api_base = (
        f"{settings.ratelimit.egress_proxy_url.rstrip('/')}/api/v10"
        if settings.ratelimit.adapter == "http_egress_proxy"
        and settings.ratelimit.egress_proxy_url.strip()
        else settings.source.discord_api_base
    )
    return DiscordReadOnlyRestClient(
        bot_token=token or "mock-token",
        rate_limiter=rate_limiter,
        auth_prefix=effective_prefix,
        api_base=api_base,
        transport=transport,
        proxy_url=settings.source.proxy_url,
        timeout_s=settings.source.request_timeout_s,
        max_429_retries=settings.ratelimit.max_429_retries,
        base_backoff_s=settings.ratelimit.base_backoff_s,
        max_backoff_s=settings.ratelimit.max_backoff_s,
        jitter_ratio=settings.ratelimit.jitter_ratio,
    )
