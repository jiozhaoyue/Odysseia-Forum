"""Low-privilege, read-only Discord REST client routed 100% through RateLimitAdapter.

Requires only View Channel + Read Message History. Never uses intents.members,
never writes to Discord, never calls fetch_members, and fetches a 2nd message
ONLY when starter message matches rebuild archive markers.
"""

from __future__ import annotations

import asyncio
import json
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from ody_core.models import ChannelRecord, GuildRecord, TagRecord, utc_now_iso
from ody_core.ports import RateLimitAdapter
from ody_core.ratelimit_helpers import acquire_with_wait
from ody_core.rebuild_parser import (
    detect_rebuild_header,
    extract_media_from_message,
    parse_rebuild_second_message,
)


class DiscordTransientError(RuntimeError):
    """429/5xx/network errors that must NEVER increment thread missing_count."""

    def __init__(self, status_code: int, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code


class DiscordForbiddenError(RuntimeError):
    """403 permission loss; must NEVER increment thread missing_count."""


class DiscordNotFoundError(RuntimeError):
    """Confirmed 404 (eligible for soft-delete counter after threshold)."""


@dataclass
class HttpResponse:
    status_code: int
    headers: dict[str, str]
    body_text: str

    def json(self) -> Any:
        return json.loads(self.body_text) if self.body_text else {}


HttpTransport = Callable[[str, str, dict[str, str]], Awaitable[HttpResponse]]


def make_httpx_transport(*, proxy_url: str = "", timeout_s: float = 15.0) -> HttpTransport:
    try:
        import httpx  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "discord_rest requires optional dependency: pip install 'odysseia-indexer[discord]'"
        ) from exc

    async def _send(method: str, url: str, headers: dict[str, str]) -> HttpResponse:
        kwargs: dict[str, Any] = {"timeout": timeout_s, "headers": headers}
        if proxy_url:
            kwargs["proxy"] = proxy_url
        async with httpx.AsyncClient(**kwargs) as client:
            resp = await client.request(method, url)
            return HttpResponse(
                status_code=resp.status_code,
                headers=dict(resp.headers),
                body_text=resp.text,
            )

    return _send


class DiscordReadOnlyRestClient:
    name = "discord_rest"

    def __init__(
        self,
        *,
        bot_token: str,
        rate_limiter: RateLimitAdapter,
        auth_prefix: str = "Bot",
        api_base: str = "https://discord.com/api/v10",
        transport: HttpTransport | None = None,
        proxy_url: str = "",
        timeout_s: float = 15.0,
        max_429_retries: int = 5,
        base_backoff_s: float = 1.0,
        max_backoff_s: float = 90.0,
        jitter_ratio: float = 0.2,
    ) -> None:
        self.bot_token = bot_token
        self.auth_prefix = auth_prefix.strip()
        self.rate_limiter = rate_limiter
        self.api_base = api_base.rstrip("/")
        self._transport = transport or make_httpx_transport(proxy_url=proxy_url, timeout_s=timeout_s)
        self.max_429_retries = max_429_retries
        self.base_backoff_s = base_backoff_s
        self.max_backoff_s = max_backoff_s
        self.jitter_ratio = jitter_ratio

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"{self.auth_prefix} {self.bot_token}" if self.auth_prefix else self.bot_token,
            "User-Agent": "OdysseiaIndexer/2.0 (readonly-metadata)",
        }

    async def request_json(self, route_key: str, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.api_base}{path}"
        if params:
            url = f"{url}?{urlencode({k: v for k, v in params.items() if v is not None})}"

        for attempt in range(self.max_429_retries + 1):
            await acquire_with_wait(self.rate_limiter, route_key)
            try:
                resp = await self._transport("GET", url, self._headers())
            except Exception as exc:
                await self.rate_limiter.release(route_key)
                if attempt < self.max_429_retries:
                    delay = min(self.max_backoff_s, self.base_backoff_s * (2**attempt))
                    await asyncio.sleep(delay * (1.0 + random.uniform(0.0, self.jitter_ratio)))
                    continue
                raise DiscordTransientError(0, f"network error: {exc}") from exc

            await self.rate_limiter.observe_headers(route_key, resp.headers)
            await self.rate_limiter.release(route_key)

            if resp.status_code == 200:
                await self.rate_limiter.observe_success(route_key)
                return resp.json()

            if resp.status_code == 429:
                body = {}
                try:
                    body = resp.json()
                except json.JSONDecodeError:
                    pass
                retry_hdr = resp.headers.get("Retry-After") or resp.headers.get("retry-after")
                retry_after = float(body.get("retry_after") or retry_hdr or self.base_backoff_s)
                is_global = bool(body.get("global", False))
                await self.rate_limiter.observe_429(route_key, retry_after, is_global=is_global)
                if attempt < self.max_429_retries:
                    sleep_s = min(self.max_backoff_s, retry_after) * (
                        1.0 + random.uniform(0.0, self.jitter_ratio)
                    )
                    await asyncio.sleep(sleep_s)
                    continue
                raise DiscordTransientError(429, f"rate limited after {attempt + 1} attempts")

            if resp.status_code == 404:
                raise DiscordNotFoundError(f"404 not found: {path}")
            if resp.status_code == 403:
                raise DiscordForbiddenError(f"403 forbidden: {path}")
            if resp.status_code >= 500:
                if attempt < self.max_429_retries:
                    delay = min(self.max_backoff_s, self.base_backoff_s * (2**attempt))
                    await asyncio.sleep(delay * (1.0 + random.uniform(0.0, self.jitter_ratio)))
                    continue
                raise DiscordTransientError(resp.status_code, f"server error {resp.status_code}: {path}")

            raise DiscordTransientError(resp.status_code, f"unexpected status {resp.status_code}: {path}")

        raise DiscordTransientError(429, f"exhausted retries: {path}")

    async def fetch_guild(self, guild_id: str) -> GuildRecord:
        data = await self.request_json(f"guilds:{guild_id}", f"/guilds/{guild_id}")
        gid = str(data.get("id") or guild_id)
        icon = str(data.get("icon") or "").strip()
        icon_url: str | None = None
        if icon:
            ext = "gif" if icon.startswith("a_") else "png"
            icon_url = f"https://cdn.discordapp.com/icons/{gid}/{icon}.{ext}?size=128"
        return GuildRecord(
            guild_id=gid,
            name=str(data.get("name") or ""),
            icon_url=icon_url,
            updated_at=utc_now_iso(),
        )

    async def fetch_guild_channels(
        self,
        guild_id: str,
        *,
        whitelist_ids: set[str] | None = None,
    ) -> tuple[GuildRecord, list[ChannelRecord]]:
        guild = await self.fetch_guild(guild_id)
        raw_channels = await self.request_json(f"guilds:{guild_id}:channels", f"/guilds/{guild_id}/channels")
        items = raw_channels if isinstance(raw_channels, list) else []
        categories: dict[str, str] = {}
        for ch in items:
            if int(ch.get("type") or 0) == 4 and ch.get("id"):
                categories[str(ch["id"])] = str(ch.get("name") or "")
        forums: list[ChannelRecord] = []
        for ch in items:
            ch_type = int(ch.get("type") or 0)
            if ch_type not in (15, 16):
                continue
            cid = str(ch.get("id") or "")
            if not cid:
                continue
            parent_id = str(ch.get("parent_id")) if ch.get("parent_id") else None
            tags = [
                TagRecord(
                    tag_id=str(t["id"]),
                    channel_id=cid,
                    name=str(t.get("name") or ""),
                )
                for t in (ch.get("available_tags") or [])
                if t.get("id") and t.get("name")
            ]
            forums.append(
                ChannelRecord(
                    channel_id=cid,
                    guild_id=guild.guild_id,
                    guild_name=guild.name,
                    name=str(ch.get("name") or ""),
                    kind="media" if ch_type == 16 else "forum",
                    parent_id=parent_id,
                    category_name=categories.get(parent_id or "", ""),
                    position=int(ch.get("position") or 0),
                    is_whitelisted=(cid in whitelist_ids) if whitelist_ids else False,
                    available_tags=tags,
                )
            )
        forums.sort(key=lambda c: (c.category_name, c.position, c.name, c.channel_id))
        return guild, forums

    async def fetch_forum_channel(self, channel_id: str) -> ChannelRecord:
        data = await self.request_json(f"channels:{channel_id}", f"/channels/{channel_id}")
        tags = [
            TagRecord(
                tag_id=str(t["id"]),
                channel_id=str(data.get("id") or channel_id),
                name=str(t.get("name") or ""),
            )
            for t in (data.get("available_tags") or [])
            if t.get("id") and t.get("name")
        ]
        parent_id = str(data.get("parent_id")) if data.get("parent_id") else None
        return ChannelRecord(
            channel_id=str(data.get("id") or channel_id),
            guild_id=str(data.get("guild_id") or ""),
            name=str(data.get("name") or ""),
            kind="media" if int(data.get("type") or 15) == 16 else "forum",
            parent_id=parent_id,
            position=int(data.get("position") or 0),
            available_tags=tags,
        )

    async def fetch_single_message(
        self,
        channel_id: str,
        message_id: str,
        *,
        route_channel_id: str = "",
    ) -> dict[str, Any]:
        """Fetch a single message safely for both User Token (?around=) and Bot Token."""
        bucket_cid = route_channel_id or channel_id
        route_key = f"channels:{bucket_cid}:messages"
        if not self.auth_prefix:
            msgs = await self.request_json(
                route_key,
                f"/channels/{channel_id}/messages",
                params={"around": message_id, "limit": 1},
            )
            if isinstance(msgs, list):
                for m in msgs:
                    if str(m.get("id") or "") == str(message_id):
                        return m
            raise DiscordNotFoundError(f"404 not found via around: {channel_id}/{message_id}")
        try:
            data = await self.request_json(route_key, f"/channels/{channel_id}/messages/{message_id}")
            if isinstance(data, dict):
                return data
            raise DiscordNotFoundError(f"invalid message payload: {channel_id}/{message_id}")
        except DiscordForbiddenError:
            msgs = await self.request_json(
                route_key,
                f"/channels/{channel_id}/messages",
                params={"around": message_id, "limit": 1},
            )
            if isinstance(msgs, list):
                for m in msgs:
                    if str(m.get("id") or "") == str(message_id):
                        return m
            raise

    async def fetch_thread_pins(
        self,
        thread_id: str,
        *,
        route_channel_id: str = "",
    ) -> list[dict[str, Any]]:
        bucket_cid = route_channel_id or thread_id
        data = await self.request_json(f"channels:{bucket_cid}:pins", f"/channels/{thread_id}/pins")
        return list(data) if isinstance(data, list) else []

    async def fetch_thread_messages_page(
        self,
        thread_id: str,
        *,
        route_channel_id: str = "",
        limit: int = 100,
        before: str | None = None,
        after: str | None = None,
        around: str | None = None,
    ) -> list[dict[str, Any]]:
        bucket_cid = route_channel_id or thread_id
        params: dict[str, Any] = {"limit": max(1, min(100, int(limit)))}
        if before:
            params["before"] = str(before)
        if after:
            params["after"] = str(after)
        if around:
            params["around"] = str(around)
        data = await self.request_json(
            f"channels:{bucket_cid}:messages",
            f"/channels/{thread_id}/messages",
            params=params,
        )
        return list(data) if isinstance(data, list) else []

    async def list_active_threads(self, guild_id: str, channel_ids: set[str] | None = None) -> list[dict[str, Any]]:
        data = await self.request_json(f"guilds:{guild_id}:threads:active", f"/guilds/{guild_id}/threads/active")
        threads = data.get("threads") or []
        if channel_ids:
            return [t for t in threads if str(t.get("parent_id") or "") in channel_ids]
        return list(threads)

    async def list_active_forum_threads(
        self,
        channel_id: str,
        *,
        limit: int = 25,
    ) -> list[dict[str, Any]]:
        """User-token compatible active thread listing via /channels/{id}/threads/search."""
        data = await self.request_json(
            f"channels:{channel_id}:search_active",
            f"/channels/{channel_id}/threads/search",
            params={
                "archived": "false",
                "sort_by": "last_message_time",
                "sort_order": "desc",
                "limit": max(1, min(100, limit)),
            },
        )
        return list(data.get("threads") or [])

    async def list_archived_public_threads(
        self,
        channel_id: str,
        *,
        limit: int = 100,
        before: str | None = None,
    ) -> tuple[list[dict[str, Any]], bool]:
        data = await self.request_json(
            f"channels:{channel_id}:archived",
            f"/channels/{channel_id}/threads/archived/public",
            params={"limit": limit, "before": before},
        )
        return list(data.get("threads") or []), bool(data.get("has_more", False))

    async def fetch_user(self, user_id: str) -> dict[str, Any]:
        return await self.request_json("users:get", f"/users/{user_id}")

    async def fetch_thread_metadata(
        self,
        thread_obj: dict[str, Any],
        *,
        second_msg_only_if_rebuild: bool = True,
    ) -> dict[str, Any]:
        """Fetch starter message (1 request for normal posts) and fault-tolerantly parse rebuilds."""
        thread_id = str(thread_obj["id"])
        channel_id = str(thread_obj.get("parent_id") or "")
        guild_id = str(thread_obj.get("guild_id") or "")
        starter = await self.fetch_single_message(
            thread_id,
            thread_id,
            route_channel_id=channel_id or thread_id,
        )
        content = str(starter.get("content") or "")
        reactions = starter.get("reactions") or []
        reaction_count = max((int(r.get("count") or 0) for r in reactions), default=0)

        meta = thread_obj.get("thread_metadata") or {}
        author_id = str(thread_obj.get("owner_id") or (starter.get("author") or {}).get("id") or "")
        created_at = meta.get("create_timestamp") or starter.get("timestamp")
        archived_at = meta.get("archive_timestamp")
        is_archived = bool(meta.get("archived", False))
        last_active_at = starter.get("edited_timestamp") or starter.get("timestamp") or created_at
        if thread_obj.get("last_message_id"):
            last_active_at = thread_obj.get("last_message_timestamp") or last_active_at

        media = extract_media_from_message(starter)
        excerpt = content
        is_rebuild = False
        rebuild_status = "normal"
        thumbnail_urls = list(media.thumbnail_urls)
        earliest_expiry = media.earliest_expiry_iso

        detection = detect_rebuild_header(content)
        if detection.is_rebuild:
            is_rebuild = True
            if detection.author_id:
                author_id = detection.author_id
            if detection.created_at_iso:
                created_at = detection.created_at_iso

            if second_msg_only_if_rebuild:
                try:
                    msgs = await self.request_json(
                        f"channels:{channel_id}:messages",
                        f"/channels/{thread_id}/messages",
                        params={"after": thread_id, "limit": 1},
                    )
                    if isinstance(msgs, list) and msgs:
                        cleaned, orig_reactions = parse_rebuild_second_message(
                            str(msgs[0].get("content") or "")
                        )
                        excerpt = cleaned
                        reaction_count += orig_reactions
                except (DiscordNotFoundError, DiscordForbiddenError, DiscordTransientError):
                    pass

            if detection.repair_ref:
                try:
                    repair_msg = await self.fetch_single_message(
                        detection.repair_ref.channel_id,
                        detection.repair_ref.message_id,
                        route_channel_id=detection.repair_ref.channel_id,
                    )
                    repair_media = extract_media_from_message(repair_msg)
                    if repair_media.thumbnail_urls:
                        thumbnail_urls = repair_media.thumbnail_urls
                        earliest_expiry = repair_media.earliest_expiry_iso
                        rebuild_status = "ok"
                    else:
                        rebuild_status = "missing_source"
                except (DiscordNotFoundError, DiscordForbiddenError, DiscordTransientError):
                    # Fault-tolerant: NEVER discard the thread metadata if the repair link is gone!
                    rebuild_status = "missing_source"
            else:
                rebuild_status = "missing_source"

        applied_ids = {str(x) for x in (thread_obj.get("applied_tags") or [])}
        tags = [{"tag_id": tid, "channel_id": channel_id, "name": tid} for tid in sorted(applied_ids)]

        return {
            "thread_id": thread_id,
            "guild_id": guild_id,
            "channel_id": channel_id,
            "author_id": author_id,
            "title": str(thread_obj.get("name") or ""),
            "first_message_content": content,
            "first_message_excerpt": excerpt[:1200],
            "created_at": created_at,
            "last_active_at": last_active_at,
            "archived_at": archived_at,
            "is_archived": is_archived,
            "reaction_count": reaction_count,
            "reply_count": int(thread_obj.get("message_count") or thread_obj.get("total_message_sent") or 0),
            "thumbnail_urls": thumbnail_urls,
            "source_url_expires_at": earliest_expiry,
            "is_rebuild": is_rebuild,
            "rebuild_status": rebuild_status,
            "tags": tags,
            "observed_at": utc_now_iso(),
        }
