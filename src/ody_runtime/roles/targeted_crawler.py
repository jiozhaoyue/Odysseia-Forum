"""Stateless targeted op/pin/bot/linked crawler and bidirectional cloud-local mirror sync."""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

from ody_adapters.source.discord_rest import (
    DiscordForbiddenError,
    DiscordNotFoundError,
    DiscordReadOnlyRestClient,
    DiscordTransientError,
)
from ody_adapters.storage.archive_sqlite import SQLiteArchiveStore
from ody_adapters.storage.mirror_client import CloudMirrorClient
from ody_core.crawler_rules import (
    classify_message_tag,
    compare_snowflakes,
    detect_protection_signals,
    extract_discord_message_refs,
    make_stateless_worker_id,
)
from ody_core.models import (
    AuthorRecord,
    ChannelRecord,
    CrawlEventRecord,
    GuildRecord,
    IngestEnvelope,
    TagRecord,
    ThreadCrawlIndex,
    utc_now_iso,
)
from ody_core.ports import TokenizerAdapter
from ody_core.settings import AppSettings


def _emit_event(
    storage: Any,
    *,
    type_code: str,
    source_node: str = "",
    thread_id: str = "",
    channel_id: str = "",
    guild_id: str = "",
    detail: dict[str, Any] | None = None,
) -> Any:
    return storage.record_event(
        CrawlEventRecord(
            event_id=f"evt-{uuid.uuid4().hex[:16]}",
            type_code=type_code,
            worker_id=source_node,
            target_id=thread_id or channel_id or guild_id,
            channel_id=channel_id,
            guild_id=guild_id,
            detail=detail or {},
        )
    )

def load_env_file_defaults(path: Path | None = None) -> dict[str, str]:
    """Load key=value defaults from ~/.config/odysseia/worker.env without overriding process env."""
    target = path or (Path.home() / ".config/odysseia/worker.env")
    out: dict[str, str] = {}
    if not target.is_file():
        return out
    for raw_line in target.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip().strip("\"").strip("'")
        if key:
            out[key] = val
    return out


def resolve_sync_service_token(settings: AppSettings) -> str:
    env_name = settings.sync.cloud_sync_token_env or "ODY_SYNC_SERVICE_TOKEN"
    for key in (env_name, "ODY_SYNC_SERVICE_TOKEN", "SYNC_SERVICE_TOKEN"):
        val = os.environ.get(key, "").strip()
        if val:
            return val
    file_vals = load_env_file_defaults()
    for key in (env_name, "ODY_SYNC_SERVICE_TOKEN", "SYNC_SERVICE_TOKEN"):
        val = file_vals.get(key, "").strip()
        if val:
            return val
    return ""


def resolve_cloud_sync_url(settings: AppSettings, explicit: str | None = None) -> str:
    if explicit and explicit.strip():
        return explicit.strip().rstrip("/")
    if settings.sync.cloud_sync_url and settings.sync.cloud_sync_url.strip():
        return settings.sync.cloud_sync_url.strip().rstrip("/")
    for key in ("ODY_CLOUD_SYNC_URL", "CLOUD_SYNC_URL"):
        val = os.environ.get(key, "").strip()
        if val:
            return val.rstrip("/")
    file_vals = load_env_file_defaults()
    for key in ("ODY_CLOUD_SYNC_URL", "CLOUD_SYNC_URL"):
        val = file_vals.get(key, "").strip()
        if val:
            return val.rstrip("/")
    return ""


async def sync_guild_channels_from_discord(
    *,
    client: DiscordReadOnlyRestClient,
    storage: Any,
    guild_ids: list[str],
    whitelist_channel_ids: list[str] | None = None,
    worker_id: str = "",
) -> dict[str, Any]:
    """Fetch real guild icons/names and category->channel trees from Discord into storage."""
    wl = [str(c) for c in (whitelist_channel_ids or []) if str(c).strip()]
    wl_set = set(wl)
    node = make_stateless_worker_id(worker_id)
    guilds_synced = 0
    channels_synced = 0
    errors: list[str] = []

    for gid in guild_ids:
        gid_s = str(gid or "").strip()
        if not gid_s:
            continue
        guild_name = ""
        try:
            g = await client.fetch_guild(gid_s)
            guild_name = g.name
            storage.upsert_guild(g)
            guilds_synced += 1
        except (DiscordForbiddenError, DiscordNotFoundError, DiscordTransientError, OSError, ValueError) as exc:
            errors.append(f"guild {gid_s}: {exc}")

        try:
            channels = await client.fetch_guild_channels(
                gid_s,
                guild_name=guild_name,
                whitelist_ids=wl_set or None,
            )
            for ch in channels:
                storage.upsert_channel(ch)
                channels_synced += 1
        except (DiscordForbiddenError, DiscordNotFoundError, DiscordTransientError, OSError, ValueError) as exc:
            errors.append(f"channels {gid_s}: {exc}")

    if wl:
        storage.sync_whitelist_flags(wl)

    _emit_event(storage, 
        type_code="GUILD_CHANNELS_SYNCED",
        source_node=node,
        detail={
            "guilds_synced": guilds_synced,
            "channels_synced": channels_synced,
            "whitelist_count": len(wl),
            "errors": errors[:10],
        },
    )
    return {
        "guilds_synced": guilds_synced,
        "channels_synced": channels_synced,
        "whitelist_count": len(wl),
        "errors": errors,
    }


async def crawl_thread_targeted(
    thread_id: str,
    *,
    client: DiscordReadOnlyRestClient,
    storage: Any,
    archive: SQLiteArchiveStore,
    settings: AppSettings,
    max_pages: int | None = None,
    worker_id: str = "",
    remote_last_message_id: str = "",
) -> dict[str, Any]:
    """Targeted op/pin/bot/linked crawler with local-first cache hit & protection event logging."""
    tid = str(thread_id).strip()
    node = make_stateless_worker_id(worker_id or settings.worker.worker_id)
    keep_tags = set(getattr(settings.ingest, "targeted_keep_tags", None) or ["op", "pin", "bot", "linked"])
    page_budget = max(1, int(max_pages or getattr(settings.ingest, "targeted_max_pages_per_thread", 50) or 50))

    existing_idx = storage.get_crawl_index(tid)
    thread_rec = storage.get_thread(tid)
    guild_id = thread_rec.guild_id if thread_rec else (existing_idx.guild_id if existing_idx else "")
    channel_id = thread_rec.channel_id if thread_rec else (existing_idx.channel_id if existing_idx else "")
    op_author_id = thread_rec.author_id if thread_rec else ""

    if existing_idx and existing_idx.access_state in ("forbidden_403", "deleted_404"):
        _emit_event(storage, 
            type_code="ACCESS_SKIPPED_CACHED",
            thread_id=tid,
            channel_id=channel_id,
            guild_id=guild_id,
            source_node=node,
            detail={"access_state": existing_idx.access_state},
        )
        return {"thread_id": tid, "status": "skipped_cached_block", "access_state": existing_idx.access_state}

    if (
        existing_idx
        and existing_idx.coverage_level in ("op_pin_full", "full")
        and remote_last_message_id
        and existing_idx.last_seen_msg_id
        and compare_snowflakes(existing_idx.last_seen_msg_id, remote_last_message_id) >= 0
    ):
        _emit_event(storage, 
            type_code="TARGETED_OP_PIN_SKIP_UNCHANGED",
            thread_id=tid,
            channel_id=channel_id,
            guild_id=guild_id,
            source_node=node,
            detail={"last_seen_msg_id": existing_idx.last_seen_msg_id},
        )
        return {"thread_id": tid, "status": "skipped_unchanged", "last_seen_msg_id": existing_idx.last_seen_msg_id}

    _emit_event(storage, 
        type_code="TARGETED_OP_PIN_START",
        thread_id=tid,
        channel_id=channel_id,
        guild_id=guild_id,
        source_node=node,
        detail={"page_budget": page_budget},
    )

    pinned_ids: set[str] = set()
    pins_written = 0
    try:
        pins_raw = await client.fetch_thread_pins(tid)
        for p in pins_raw:
            pmid = str(p.get("id") or "")
            if pmid:
                pinned_ids.add(pmid)
        if pins_raw:
            pins_written = archive.upsert_thread_pins(tid, pins_raw)
            _emit_event(storage, 
                type_code="PIN_SYNCED",
                thread_id=tid,
                channel_id=channel_id,
                guild_id=guild_id,
                source_node=node,
                detail={"pin_count": pins_written},
            )
    except DiscordForbiddenError:
        _emit_event(storage, 
            type_code="ACCESS_FORBIDDEN_403",
            thread_id=tid,
            channel_id=channel_id,
            guild_id=guild_id,
            source_node=node,
            detail={"stage": "pins"},
        )
        storage.upsert_crawl_index(
            ThreadCrawlIndex(
                thread_id=tid,
                guild_id=guild_id,
                channel_id=channel_id,
                coverage_level=existing_idx.coverage_level if existing_idx else "none",
                access_state="forbidden_403",
                last_event_code="ACCESS_FORBIDDEN_403",
                source_node=node,
                updated_at=utc_now_iso(),
            )
        )
        return {"thread_id": tid, "status": "forbidden_403"}
    except DiscordNotFoundError:
        _emit_event(storage, 
            type_code="TARGET_NOT_FOUND_404",
            thread_id=tid,
            channel_id=channel_id,
            guild_id=guild_id,
            source_node=node,
            detail={"stage": "pins"},
        )
        storage.upsert_crawl_index(
            ThreadCrawlIndex(
                thread_id=tid,
                guild_id=guild_id,
                channel_id=channel_id,
                coverage_level=existing_idx.coverage_level if existing_idx else "none",
                access_state="deleted_404",
                last_event_code="TARGET_NOT_FOUND_404",
                source_node=node,
                updated_at=utc_now_iso(),
            )
        )
        return {"thread_id": tid, "status": "deleted_404"}

    cursor_after = existing_idx.last_seen_msg_id if (existing_idx and existing_idx.last_seen_msg_id) else None
    cursor_before: str | None = None
    kept_items: list[tuple[dict[str, Any], str]] = []
    seen_mids: set[str] = set()
    linked_refs: list[tuple[str, str]] = []
    protection_flags: set[str] = set(existing_idx.protection_flags if existing_idx else [])
    counts = {"op": 0, "pin": 0, "bot": 0, "linked": 0, "other_skipped": 0}
    max_seen_id = existing_idx.last_seen_msg_id if existing_idx else ""
    pages_fetched = 0
    hit_budget = False

    for _ in range(page_budget):
        try:
            page = await client.fetch_thread_messages_page(
                tid,
                after=cursor_after,
                before=cursor_before if not cursor_after else None,
                limit=100,
            )
        except DiscordForbiddenError:
            _emit_event(storage, 
                type_code="ACCESS_FORBIDDEN_403",
                thread_id=tid,
                channel_id=channel_id,
                guild_id=guild_id,
                source_node=node,
                detail={"stage": "messages", "pages_fetched": pages_fetched},
            )
            storage.upsert_crawl_index(
                ThreadCrawlIndex(
                    thread_id=tid,
                    guild_id=guild_id,
                    channel_id=channel_id,
                    coverage_level=existing_idx.coverage_level if existing_idx else "none",
                    access_state="forbidden_403",
                    last_event_code="ACCESS_FORBIDDEN_403",
                    source_node=node,
                    updated_at=utc_now_iso(),
                )
            )
            return {"thread_id": tid, "status": "forbidden_403"}
        except DiscordNotFoundError:
            _emit_event(storage, 
                type_code="TARGET_NOT_FOUND_404",
                thread_id=tid,
                channel_id=channel_id,
                guild_id=guild_id,
                source_node=node,
                detail={"stage": "messages", "pages_fetched": pages_fetched},
            )
            storage.upsert_crawl_index(
                ThreadCrawlIndex(
                    thread_id=tid,
                    guild_id=guild_id,
                    channel_id=channel_id,
                    coverage_level=existing_idx.coverage_level if existing_idx else "none",
                    access_state="deleted_404",
                    last_event_code="TARGET_NOT_FOUND_404",
                    source_node=node,
                    updated_at=utc_now_iso(),
                )
            )
            return {"thread_id": tid, "status": "deleted_404"}

        if not page:
            break
        pages_fetched += 1
        page_ids = [str(m.get("id") or "") for m in page if m.get("id")]
        for m in page:
            mid = str(m.get("id") or "")
            if not mid or mid in seen_mids:
                continue
            seen_mids.add(mid)
            if compare_snowflakes(mid, max_seen_id) > 0:
                max_seen_id = mid
            if not op_author_id and mid == tid:
                op_author_id = str((m.get("author") or {}).get("id") or "")
            tag = classify_message_tag(m, op_author_id=op_author_id, pinned_ids=pinned_ids)
            if tag in keep_tags:
                kept_items.append((m, tag))
                counts[tag] = counts.get(tag, 0) + 1
                refs = extract_discord_message_refs(str(m.get("content") or ""), target_thread_id=tid)
                for ref_pair in refs:
                    if ref_pair not in linked_refs:
                        linked_refs.append(ref_pair)
                signals = detect_protection_signals(
                    str(m.get("content") or ""),
                    embeds=m.get("embeds"),
                    components=m.get("components"),
                    author_is_bot=bool((m.get("author") or {}).get("bot")),
                )
                for sig in signals:
                    if sig not in protection_flags:
                        protection_flags.add(sig)
                        _emit_event(storage, 
                            type_code=sig,
                            thread_id=tid,
                            channel_id=channel_id,
                            guild_id=guild_id,
                            source_node=node,
                            detail={"message_id": mid, "tag": tag},
                        )
            else:
                counts["other_skipped"] += 1

        if len(page) < 100:
            break
        if cursor_after:
            # Discord returns after-pages newest-first or oldest-first depending on client; advance to max ID
            next_after = max(page_ids, key=lambda x: int(x) if x.isdigit() else 0)
            if compare_snowflakes(next_after, cursor_after) <= 0:
                break
            cursor_after = next_after
        else:
            next_before = min(page_ids, key=lambda x: int(x) if x.isdigit() else 0)
            if cursor_before and compare_snowflakes(next_before, cursor_before) >= 0:
                break
            cursor_before = next_before
    else:
        hit_budget = True

    # Resolve linked references inside the thread via ?around=
    linked_resolved = 0
    max_linked = max(0, int(getattr(settings.ingest, "targeted_max_linked_per_thread", 20) or 20))
    for ref_cid, ref_mid in linked_refs[:max_linked]:
        if ref_mid in seen_mids:
            continue
        try:
            lmsg = await client.fetch_single_message(ref_cid, ref_mid)
            if lmsg:
                seen_mids.add(ref_mid)
                kept_items.append((lmsg, "linked"))
                counts["linked"] += 1
                linked_resolved += 1
        except (DiscordForbiddenError, DiscordNotFoundError, DiscordTransientError, OSError, ValueError) as exc:
            _ = exc
    if linked_resolved:
        _emit_event(storage, 
            type_code="LINKED_MSG_RESOLVED",
            thread_id=tid,
            channel_id=channel_id,
            guild_id=guild_id,
            source_node=node,
            detail={"resolved": linked_resolved},
        )

    written_msgs = archive.upsert_thread_messages_targeted(tid, channel_id or tid, kept_items)
    cov_level = "op_pin_partial" if hit_budget else "op_pin_full"
    done_code = "TARGETED_OP_PIN_PARTIAL" if hit_budget else "TARGETED_OP_PIN_DONE"

    merged_idx = storage.upsert_crawl_index(
        ThreadCrawlIndex(
            thread_id=tid,
            guild_id=guild_id,
            channel_id=channel_id,
            coverage_level=cov_level,  # type: ignore[arg-type]
            last_seen_msg_id=max_seen_id,
            last_message_id_remote=remote_last_message_id or max_seen_id,
            op_count=counts["op"],
            pin_count=max(counts["pin"], pins_written),
            bot_count=counts["bot"],
            linked_count=counts["linked"],
            other_skipped=counts["other_skipped"],
            access_state="ok",
            protection_flags=sorted(protection_flags),
            last_event_code=done_code,
            source_node=node,
            updated_at=utc_now_iso(),
        )
    )
    _emit_event(storage, 
        type_code=done_code,
        thread_id=tid,
        channel_id=channel_id,
        guild_id=guild_id,
        source_node=node,
        detail={"pages": pages_fetched, "written_msgs": written_msgs, "pins": pins_written, **counts},
    )
    return {
        "thread_id": tid,
        "status": "partial" if hit_budget else "ok",
        "coverage_level": merged_idx.coverage_level,
        "pages": pages_fetched,
        "written_msgs": written_msgs,
        "pins": pins_written,
        "counts": counts,
        "protection_flags": merged_idx.protection_flags,
    }


def _thread_to_push_dict(t: Any) -> dict[str, Any]:
    return {
        "thread_id": t.thread_id,
        "guild_id": t.guild_id,
        "channel_id": t.channel_id,
        "author_id": t.author_id,
        "title": t.title,
        "created_at": t.created_at,
        "last_active_at": t.last_active_at,
        "reaction_count": t.reaction_count,
        "reply_count": t.reply_count,
        "display_count": t.display_count,
        "first_message_excerpt": t.first_message_excerpt,
        "thumbnail_urls": list(t.thumbnail_urls),
        "cover_key": t.cover_key,
        "has_card": bool(t.has_card),
        "is_rebuild": bool(t.is_rebuild),
        "rebuild_status": t.rebuild_status,
        "is_deleted": bool(t.is_deleted),
        "updated_at": t.updated_at,
        "tags": [{"tag_id": tg.tag_id, "channel_id": tg.channel_id or t.channel_id, "name": tg.name} for tg in t.tags],
    }


def run_mirror_sync(
    *,
    storage: Any,
    tokenizer: TokenizerAdapter,
    client: CloudMirrorClient,
    direction: str = "both",
    limit: int = 200,
    worker_id: str = "",
    max_pages: int = 25,
) -> dict[str, Any]:
    """Execute bidirectional lightweight index mirror sync between local SQLite and Cloudflare Worker."""
    node = make_stateless_worker_id(worker_id)
    summary: dict[str, Any] = {
        "direction": direction,
        "source_node": node,
        "pulled": {"guilds": 0, "channels": 0, "authors": 0, "threads": 0, "crawl_index": 0, "record_types": 0, "events": 0, "tasks": 0},
        "pushed": {"guilds": 0, "channels": 0, "authors": 0, "threads": 0, "crawl_index": 0, "record_types": 0, "events": 0},
    }

    if direction in ("both", "pull"):
        state = storage.get_sync_state("cloud_mirror_pull")
        cursor = str(state.get("last_synced_at") or "")
        for _ in range(max_pages):
            data = client.pull(since_updated_at=cursor, limit=limit, include_tasks=True)
            for g in data.get("guilds") or []:
                storage.upsert_guild(
                    GuildRecord(
                        guild_id=str(g.get("guild_id") or ""),
                        name=str(g.get("name") or ""),
                        icon_url=g.get("icon_url"),
                        updated_at=str(g.get("updated_at") or utc_now_iso()),
                    )
                )
                summary["pulled"]["guilds"] += 1
            for c in data.get("channels") or []:
                tags = [
                    TagRecord(tag_id=str(t.get("tag_id") or ""), name=str(t.get("name") or ""), emoji=t.get("emoji"))
                    for t in (c.get("available_tags") or [])
                    if isinstance(t, dict) and t.get("tag_id")
                ]
                storage.upsert_channel(
                    ChannelRecord(
                        channel_id=str(c.get("channel_id") or ""),
                        guild_id=str(c.get("guild_id") or ""),
                        guild_name=str(c.get("guild_name") or ""),
                        parent_id=str(c.get("parent_id") or "") or None,
                        category_name=str(c.get("category_name") or ""),
                        position=int(c.get("position") or 0),
                        is_whitelisted=bool(c.get("is_whitelisted", True)),
                        name=str(c.get("name") or ""),
                        kind=str(c.get("kind") or c.get("channel_type") or "forum"),
                        available_tags=tags,
                    )
                )
                summary["pulled"]["channels"] += 1
            for a in data.get("authors") or []:
                aid = str(a.get("author_id") or "")
                if not aid:
                    continue
                storage.upsert_author(
                    AuthorRecord(
                        author_id=aid,
                        name=str(a.get("name") or ""),
                        global_name=a.get("global_name"),
                        display_name=str(a.get("display_name") or a.get("global_name") or a.get("name") or ""),
                        avatar_url=a.get("avatar_url"),
                        is_negative_cached=bool(a.get("is_negative_cached")),
                        fetched_at=str(a.get("fetched_at") or utc_now_iso()),
                        expires_at=a.get("expires_at"),
                    )
                )
                summary["pulled"]["authors"] += 1

            threads = data.get("threads") or []
            for t in threads:
                tid = str(t.get("thread_id") or "")
                if not tid:
                    continue
                payload = {
                    "thread_id": tid,
                    "guild_id": str(t.get("guild_id") or ""),
                    "channel_id": str(t.get("channel_id") or ""),
                    "author_id": str(t.get("author_id") or ""),
                    "title": str(t.get("title") or ""),
                    "created_at": t.get("created_at"),
                    "last_active_at": t.get("last_active_at"),
                    "reaction_count": int(t.get("reaction_count") or 0),
                    "reply_count": int(t.get("reply_count") or 0),
                    "display_count": int(t.get("display_count") or 0),
                    "first_message_excerpt": str(t.get("first_message_excerpt") or ""),
                    "thumbnail_urls": list(t.get("thumbnail_urls") or []),
                    "cover_key": t.get("cover_key"),
                    "has_card": bool(t.get("has_card")),
                    "is_rebuild": bool(t.get("is_rebuild")),
                    "rebuild_status": str(t.get("rebuild_status") or "normal"),
                    "is_deleted": bool(t.get("is_deleted")),
                    "tags": list(t.get("tags") or []),
                }
                env = IngestEnvelope(
                    source="cloud_mirror",
                    observed_at=str(t.get("updated_at") or utc_now_iso()),
                    entity_type="thread",
                    payload=payload,
                )
                storage.upsert_thread_envelope(env, tokenizer=tokenizer)
                summary["pulled"]["threads"] += 1

            for ci in data.get("crawl_index") or []:
                tid = str(ci.get("thread_id") or "")
                if not tid:
                    continue
                storage.upsert_crawl_index(
                    ThreadCrawlIndex(
                        thread_id=tid,
                        guild_id=str(ci.get("guild_id") or ""),
                        channel_id=str(ci.get("channel_id") or ""),
                        coverage_level=str(ci.get("coverage_level") or "none"),  # type: ignore[arg-type]
                        last_seen_msg_id=str(ci.get("last_seen_msg_id") or ""),
                        last_message_id_remote=str(ci.get("last_message_id_remote") or ""),
                        op_count=int(ci.get("op_count") or 0),
                        pin_count=int(ci.get("pin_count") or 0),
                        bot_count=int(ci.get("bot_count") or 0),
                        linked_count=int(ci.get("linked_count") or 0),
                        other_skipped=int(ci.get("other_skipped") or 0),
                        access_state=str(ci.get("access_state") or "ok"),  # type: ignore[arg-type]
                        protection_flags=list(ci.get("protection_flags") or []),
                        last_event_code=str(ci.get("last_event_code") or ""),
                        source_node=str(ci.get("source_node") or "cloud"),
                        updated_at=str(ci.get("updated_at") or utc_now_iso()),
                    )
                )
                summary["pulled"]["crawl_index"] += 1

            for rt in data.get("record_types") or []:
                code = str(rt.get("code") or "")
                if code:
                    storage.ensure_record_type(
                        code,
                        category=str(rt.get("category") or "system"),
                        label_zh=str(rt.get("label_zh") or ""),
                        label_en=str(rt.get("label_en") or ""),
                        severity=str(rt.get("severity") or "info"),
                        retryable=bool(rt.get("retryable")),
                        description=str(rt.get("description") or ""),
                        worker_id="cloud",
                    )
                    summary["pulled"]["record_types"] += 1

            summary["pulled"]["tasks"] += len(data.get("tasks") or [])
            next_cursor = str(data.get("next_cursor") or "")
            if next_cursor and next_cursor > cursor:
                cursor = next_cursor
            if not data.get("has_more") or len(threads) < limit:
                break

        storage.update_sync_state("cloud_mirror_pull", last_change_seq=0, rows_written_delta=summary["pulled"]["threads"])
        _emit_event(storage, 
            type_code="SYNC_INDEX_PULLED",
            source_node=node,
            detail=dict(summary["pulled"]),
        )

    if direction in ("both", "push"):
        state = storage.get_sync_state("cloud_mirror_push")
        cursor = str(state.get("last_synced_at") or "")
        guilds_payload = [g.model_dump() for g in storage.list_guilds()]
        channels_payload = [c.model_dump() for c in storage.list_channels()]
        record_types_payload = [r.model_dump() for r in storage.list_record_types()]
        crawl_idx_payload = [ci.model_dump() for ci in storage.list_crawl_index(since_updated_at=cursor or None, limit=500)]
        events_payload = [ev.model_dump() for ev in storage.list_crawl_events(limit=50)]

        # First push metadata + crawl_index + record_types + first batch of threads
        chunk_size = min(80, max(10, int(limit)))
        first_chunk = True
        for _ in range(max_pages):
            threads = storage.list_threads_updated_since(since_updated_at=cursor, limit=chunk_size)
            author_ids = list({t.author_id for t in threads if t.author_id})
            authors_payload = [a.model_dump() for a in storage.list_authors_by_ids(author_ids)] if author_ids else []
            threads_payload = [_thread_to_push_dict(t) for t in threads]

            if not threads_payload and not first_chunk:
                break
            payload: dict[str, Any] = {
                "source_node": node,
                "threads": threads_payload,
                "authors": authors_payload,
            }
            if first_chunk:
                payload["guilds"] = guilds_payload
                payload["channels"] = channels_payload
                payload["crawl_index"] = crawl_idx_payload
                payload["record_types"] = record_types_payload
                payload["events"] = events_payload
                first_chunk = False

            res = client.push(payload)
            acc = res.get("accepted") if isinstance(res, dict) else {}
            if isinstance(acc, dict):
                for k in summary["pushed"]:
                    summary["pushed"][k] += int(acc.get(k) or 0)

            if threads:
                last_ts = max(str(t.updated_at or "") for t in threads)
                cursor = max(cursor, last_ts)
            if len(threads) < chunk_size:
                break

        storage.update_sync_state("cloud_mirror_push", last_change_seq=0, rows_written_delta=summary["pushed"]["threads"])
        _emit_event(storage, 
            type_code="SYNC_INDEX_PUSHED",
            source_node=node,
            detail=dict(summary["pushed"]),
        )

    return summary
