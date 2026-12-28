"""Tiered discovery role: enumerates active & archived threads via cursor and enqueues idempotent jobs."""

from __future__ import annotations

import asyncio
import random
from typing import Any

from ody_adapters.source.discord_rest import DiscordReadOnlyRestClient
from ody_core.models import utc_now_iso
from ody_core.ports import JobQueueAdapter, StorageAdapter
from ody_core.settings import AppSettings


async def run_discover_once(
    *,
    settings: AppSettings,
    client: DiscordReadOnlyRestClient,
    storage: Any,
    queue: JobQueueAdapter,
) -> dict[str, int]:
    channel_ids = [str(cid) for cid in settings.source.channel_ids if str(cid).strip()]
    if not channel_ids:
        raise ValueError("source.channel_ids must contain at least one forum channel ID")

    guild_id = str(settings.source.guild_id or "")
    enqueued = 0
    discovered = 0
    existing_by_id = {c.channel_id: c for c in storage.list_channels()}

    for cid in channel_ids:
        ch = await client.fetch_forum_channel(cid)
        if ch.guild_id and not guild_id:
            guild_id = ch.guild_id
        prev = existing_by_id.get(cid)
        ch.archive_before_ts = prev.archive_before_ts if prev else None
        ch.last_discovered_at = utc_now_iso()
        storage.upsert_channel(ch)

    if guild_id:
        active = await client.list_active_threads(guild_id, set(channel_ids))
        for thread_obj in active:
            tid = str(thread_obj["id"])
            discovered += 1
            dedupe = f"fetch_thread:{tid}:{thread_obj.get('last_message_id') or ''}"
            if queue.enqueue(
                dedupe_key=dedupe,
                kind="fetch_thread",
                payload={"thread_obj": thread_obj},
                priority=2,
            ):
                enqueued += 1

    for cid in channel_ids:
        prev = existing_by_id.get(cid)
        before: str | None = prev.archive_before_ts if prev else None
        while True:
            threads, has_more = await client.list_archived_public_threads(
                cid,
                limit=settings.ingest.archive_page_size,
                before=before,
            )
            if not threads:
                break
            for thread_obj in threads:
                tid = str(thread_obj["id"])
                discovered += 1
                meta = thread_obj.get("thread_metadata") or {}
                marker = thread_obj.get("last_message_id") or meta.get("archive_timestamp") or ""
                dedupe = f"fetch_thread:{tid}:{marker}"
                if queue.enqueue(
                    dedupe_key=dedupe,
                    kind="fetch_thread",
                    payload={"thread_obj": thread_obj},
                    priority=5,
                ):
                    enqueued += 1
            last_meta = (threads[-1].get("thread_metadata") or {})
            before = last_meta.get("archive_timestamp")
            if before:
                ch_rec = next((c for c in storage.list_channels() if c.channel_id == cid), None)
                if ch_rec:
                    ch_rec.archive_before_ts = before
                    ch_rec.last_discovered_at = utc_now_iso()
                    storage.upsert_channel(ch_rec)
            if not has_more or not before:
                break
            base_delay = settings.ingest.archive_page_delay_s
            if base_delay > 0:
                await asyncio.sleep(base_delay * (1.0 + random.uniform(0.0, 0.25)))

    return {"channels": len(channel_ids), "discovered": discovered, "enqueued": enqueued}
