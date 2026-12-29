"""Stateless crawl worker role (safe to run N processes against shared queue & ratelimiter)."""

from __future__ import annotations

import asyncio
import os
from datetime import UTC, datetime, timedelta
from typing import Any

from ody_adapters.source.discord_rest import (
    DiscordForbiddenError,
    DiscordNotFoundError,
    DiscordReadOnlyRestClient,
    DiscordTransientError,
)
from ody_core.crawler_rules import make_stateless_worker_id
from ody_core.models import AuthorRecord, IngestEnvelope, JobRecord, utc_now_iso
from ody_core.ports import JobQueueAdapter, TokenizerAdapter
from ody_core.settings import AppSettings


def _build_worker_id(suffix: str = "", explicit: str = "") -> str:
    base = make_stateless_worker_id(explicit)
    return f"{base}:{os.getpid()}{(':' + suffix) if suffix else ''}"


def _build_tag_lookup(storage: Any) -> dict[str, dict[str, str]]:
    lookup: dict[str, dict[str, str]] = {}
    for ch in storage.list_channels():
        lookup[ch.channel_id] = {t.tag_id: t.name for t in ch.available_tags}
    return lookup


async def _ensure_author_cached(
    *,
    author_id: str,
    client: DiscordReadOnlyRestClient,
    storage: Any,
    settings: AppSettings,
) -> None:
    if not author_id:
        return
    now = datetime.now(UTC)
    if storage.get_author(author_id, now_iso=now.isoformat()) is not None:
        return
    try:
        user = await client.fetch_user(author_id)
        exp = (now + timedelta(hours=settings.ingest.author_cache_ttl_h)).isoformat()
        avatar = user.get("avatar")
        avatar_url = (
            f"https://cdn.discordapp.com/avatars/{author_id}/{avatar}.png" if avatar else None
        )
        storage.upsert_author(
            AuthorRecord(
                author_id=author_id,
                name=str(user.get("username") or ""),
                global_name=user.get("global_name"),
                display_name=str(user.get("global_name") or user.get("username") or ""),
                avatar_url=avatar_url,
                is_negative_cached=False,
                fetched_at=now.isoformat(),
                expires_at=exp,
            )
        )
    except DiscordNotFoundError:
        exp = (now + timedelta(hours=settings.ingest.author_negative_ttl_h)).isoformat()
        storage.upsert_author(
            AuthorRecord(
                author_id=author_id,
                is_negative_cached=True,
                fetched_at=now.isoformat(),
                expires_at=exp,
            )
        )
    except (DiscordForbiddenError, DiscordTransientError):
        # Transient errors do not poison negative cache.
        return


async def process_job(
    *,
    job: JobRecord,
    owner: str,
    settings: AppSettings,
    client: DiscordReadOnlyRestClient,
    storage: Any,
    tokenizer: TokenizerAdapter,
    queue: JobQueueAdapter,
    tag_lookup: dict[str, dict[str, str]],
) -> str:
    if job.kind == "fetch_thread":
        thread_obj = job.payload.get("thread_obj") or {}
        thread_id = str(thread_obj.get("id") or job.payload.get("thread_id") or "")
        try:
            data = await client.fetch_thread_metadata(
                thread_obj,
                second_msg_only_if_rebuild=settings.ingest.second_msg_only_if_rebuild,
            )
            ch_id = str(data.get("channel_id") or "")
            name_map = tag_lookup.get(ch_id) or {}
            resolved_tags = []
            for t in data.get("tags") or []:
                tid = str(t["tag_id"])
                resolved_tags.append(
                    {"tag_id": tid, "channel_id": ch_id, "name": name_map.get(tid, tid)}
                )
            data["tags"] = resolved_tags

            env = IngestEnvelope(
                source=client.name,
                observed_at=data.pop("observed_at", utc_now_iso()),
                entity_type="thread",
                payload=data,
            )
            storage.upsert_thread_envelope(env, tokenizer=tokenizer)
            author_id = str(data.get("author_id") or "")
            if author_id:
                await _ensure_author_cached(
                    author_id=author_id, client=client, storage=storage, settings=settings
                )
            queue.ack(job.job_id, owner)
            return "ok"
        except DiscordNotFoundError:
            # ONLY confirmed 404 increments missing_count (soft delete, never physical delete).
            storage.record_thread_missing(
                thread_id,
                soft_delete_threshold=settings.ingest.soft_delete_min_404,
                recheck_after_hours=settings.ingest.soft_delete_recheck_hours,
            )
            queue.ack(job.job_id, owner)
            return "missing_404"
        except (DiscordForbiddenError, DiscordTransientError) as exc:
            # NEVER increment missing_count on 429 / 403 / 5xx / network errors!
            delay = min(
                settings.ratelimit.max_backoff_s,
                settings.ratelimit.base_backoff_s * (2 ** max(0, job.attempts - 1)),
            )
            queue.nack(
                job.job_id,
                owner,
                str(exc),
                delay_seconds=delay,
                max_attempts=settings.queue.max_attempts,
            )
            return "retried"

    if job.kind == "fetch_author":
        await _ensure_author_cached(
            author_id=str(job.payload.get("author_id") or ""),
            client=client,
            storage=storage,
            settings=settings,
        )
        queue.ack(job.job_id, owner)
        return "ok"

    queue.ack(job.job_id, owner)
    return "skipped"


async def run_crawl_worker(
    *,
    settings: AppSettings,
    client: DiscordReadOnlyRestClient,
    storage: Any,
    tokenizer: TokenizerAdapter,
    queue: JobQueueAdapter,
    drain: bool = False,
    worker_suffix: str = "",
) -> dict[str, int]:
    owner = _build_worker_id(worker_suffix, explicit=settings.worker.worker_id)
    counts = {"ok": 0, "missing_404": 0, "retried": 0, "skipped": 0}
    tag_lookup = _build_tag_lookup(storage)
    while True:
        jobs = queue.claim(owner, limit=1, lease_seconds=settings.queue.lease_seconds)
        if not jobs:
            if drain:
                return counts
            await asyncio.sleep(settings.worker.poll_sleep_s)
            continue
        for job in jobs:
            outcome = await process_job(
                job=job,
                owner=owner,
                settings=settings,
                client=client,
                storage=storage,
                tokenizer=tokenizer,
                queue=queue,
                tag_lookup=tag_lookup,
            )
            counts[outcome] = counts.get(outcome, 0) + 1
