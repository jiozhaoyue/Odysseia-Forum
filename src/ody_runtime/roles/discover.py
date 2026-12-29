"""Tiered discovery role: enumerates active & archived threads via cursor and enqueues idempotent jobs."""

from __future__ import annotations

import asyncio
import random
from typing import Any

from ody_adapters.source.discord_rest import DiscordReadOnlyRestClient
from ody_core.models import utc_now_iso
from ody_core.ports import JobQueueAdapter
from ody_core.settings import AppSettings


async def run_discover_once(
    *,
    settings: AppSettings,
    client: DiscordReadOnlyRestClient,
    storage: Any,
    queue: JobQueueAdapter,
) -> dict[str, int]:
    existing_channels = storage.list_channels()
    existing_by_id = {c.channel_id: c for c in existing_channels}
    configured_channels = [str(cid).strip() for cid in settings.source.channel_ids if str(cid).strip()]
    channel_ids = configured_channels or [c.channel_id for c in existing_channels if c.channel_id]
    if not channel_ids:
        raise ValueError("source.channel_ids must contain at least one forum channel ID (or pre-seed channels in storage)")

    guild_ids: list[str] = []
    for raw_gid in [settings.source.guild_id, *settings.source.guild_ids]:
        gid = str(raw_gid or "").strip()
        if gid and gid not in guild_ids:
            guild_ids.append(gid)

    enqueued = 0
    discovered = 0

    for cid in channel_ids:
        ch = await client.fetch_forum_channel(cid)
        if ch.guild_id and ch.guild_id not in guild_ids:
            guild_ids.append(ch.guild_id)
        prev = existing_by_id.get(cid)
        ch.archive_before_ts = prev.archive_before_ts if prev else None
        ch.last_discovered_at = utc_now_iso()
        storage.upsert_channel(ch)

    channel_set = set(channel_ids)
    # Rotate channels by oldest last_discovered_at first for fair multi-channel coverage.
    refreshed_map = {c.channel_id: c for c in storage.list_channels()}
    ordered_cids = sorted(
        channel_ids,
        key=lambda c: ((refreshed_map.get(c).last_discovered_at or "") if refreshed_map.get(c) else "", c),
    )
    selected_cids = (
        ordered_cids[: settings.sync.channels_per_run]
        if len(ordered_cids) > settings.sync.channels_per_run
        else ordered_cids
    )
    is_user_token = not getattr(client, "auth_prefix", settings.source.auth_prefix).strip()

    if settings.sync.include_active_threads:
        if is_user_token:
            # Discord returns 403 code 20002 on /guilds/{id}/threads/active for user tokens.
            for cid in selected_cids:
                active = await client.list_active_forum_threads(cid, limit=settings.sync.threads_per_channel)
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
        elif guild_ids:
            for gid in guild_ids:
                active = await client.list_active_threads(gid, channel_set)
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

    if settings.sync.backfill_archived:
        page_limit = min(settings.ingest.archive_page_size, settings.sync.threads_per_channel)

        for cid in selected_cids:
            prev = refreshed_map.get(cid) or existing_by_id.get(cid)
            before: str | None = prev.archive_before_ts if prev else None
            fetched_for_channel = 0
            while fetched_for_channel < settings.sync.threads_per_channel:
                batch_size = min(page_limit, settings.sync.threads_per_channel - fetched_for_channel)
                threads, has_more = await client.list_archived_public_threads(
                    cid,
                    limit=max(1, batch_size),
                    before=before,
                )
                if not threads:
                    break
                for thread_obj in threads:
                    tid = str(thread_obj["id"])
                    discovered += 1
                    fetched_for_channel += 1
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
                last_meta = threads[-1].get("thread_metadata") or {}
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

    return {"channels": len(channel_ids), "guilds": len(guild_ids), "discovered": discovered, "enqueued": enqueued}
