"""Pure fault-tolerant parser for rebuilt archive threads and image URLs."""

from __future__ import annotations

import datetime
import re
from typing import Any
from urllib.parse import parse_qs, urlparse

from pydantic import BaseModel, ConfigDict, Field

REBUILD_AUTHOR_RE = re.compile(r"发帖人[:：\s*]*<@(\d+)>")
REBUILD_TIME_RE = re.compile(
    r"原始创建时间[:：\s*]*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日.*?(\d{2}):(\d{2})"
)
REBUILD_LINK_RE = re.compile(
    r"补档[:：\s*]*\d+\.\s*\[.*?\]\((https://discord\.com/channels/(\d+)/(\d+)/(\d+))\)"
)
INLINE_IMAGE_URL_RE = re.compile(
    r"https?://[^\s<>()]+\.(?:jpg|jpeg|png|gif|webp)(?:\?[^\s<>()]*)?", re.IGNORECASE
)
EMOJI_PATTERN = r"(?:<a?:\w+:\d+>|[\U00002600-\U000027BF\U0001F000-\U0001FFFF\U0001F900-\U0001F9FF])"
REACTION_NUM_RE = re.compile(rf"{EMOJI_PATTERN}\s*(\d+)(?=\s|\||$)")
CLEANING_RE = re.compile(
    rf"(?:^-#\s*{EMOJI_PATTERN}\s*\d+.*$|^-#\s*📎\s+.*?\s*\(.*?\)$|^-#\s*\(已编辑\)$)\n?",
    re.MULTILINE,
)
IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".gif", ".webp")


class RepairMessageRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    guild_id: str
    channel_id: str
    message_id: str


class RebuildDetection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_rebuild: bool = False
    author_id: str | None = None
    created_at_iso: str | None = None
    repair_ref: RepairMessageRef | None = None


class MessageMediaExtract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thumbnail_urls: list[str] = Field(default_factory=list)
    earliest_expiry_iso: str | None = None


def detect_rebuild_header(first_message_content: str) -> RebuildDetection:
    """Detect whether a thread's starter message is a rebuilt archive header.

    Only fetches second message / repair message when is_rebuild is True.
    """
    if not first_message_content:
        return RebuildDetection()

    match_id = REBUILD_AUTHOR_RE.search(first_message_content)
    if not match_id:
        return RebuildDetection()

    created_iso: str | None = None
    match_time = REBUILD_TIME_RE.search(first_message_content)
    if match_time:
        try:
            year, month, day, hour, minute = map(int, match_time.groups())
            tz_plus8 = datetime.timezone(datetime.timedelta(hours=8))
            dt = datetime.datetime(year, month, day, hour, minute, tzinfo=tz_plus8)
            created_iso = dt.astimezone(datetime.timezone.utc).isoformat()
        except ValueError:
            created_iso = None

    repair_ref: RepairMessageRef | None = None
    match_url = REBUILD_LINK_RE.search(first_message_content)
    if match_url:
        full_url, guild_id, channel_id, message_id = match_url.groups()
        repair_ref = RepairMessageRef(
            url=full_url, guild_id=guild_id, channel_id=channel_id, message_id=message_id
        )

    return RebuildDetection(
        is_rebuild=True,
        author_id=match_id.group(1),
        created_at_iso=created_iso,
        repair_ref=repair_ref,
    )


def parse_rebuild_second_message(content: str) -> tuple[str, int]:
    """Extract cleaned excerpt and original max reaction count from rebuild 2nd floor."""
    if not content:
        return "", 0
    counts: list[int] = []
    for raw in REACTION_NUM_RE.findall(content):
        try:
            counts.append(int(raw))
        except ValueError:
            continue
    max_reaction = max(counts) if counts else 0
    cleaned = CLEANING_RE.sub("", content).strip()
    return cleaned, max_reaction


def is_image_attachment(att: dict[str, Any]) -> bool:
    ctype = str(att.get("content_type") or "").lower()
    fname = str(att.get("filename") or "").lower()
    return ctype.startswith("image/") or fname.endswith(IMAGE_EXTENSIONS)


def parse_discord_expiry_iso(url: str) -> str | None:
    """Parse Discord CDN signed URL hex `ex` query param into UTC ISO timestamp."""
    try:
        parsed = urlparse(url)
        ex_vals = parse_qs(parsed.query).get("ex")
        if not ex_vals:
            return None
        epoch = int(ex_vals[0], 16)
        return datetime.datetime.fromtimestamp(epoch, tz=datetime.timezone.utc).isoformat()
    except (ValueError, OSError, OverflowError):
        return None


def extract_media_from_message(message: dict[str, Any]) -> MessageMediaExtract:
    """Extract deduplicated image URLs and earliest Discord CDN expiry timestamp."""
    urls: list[str] = []
    for att in message.get("attachments") or []:
        if isinstance(att, dict) and is_image_attachment(att):
            url = att.get("proxy_url") or att.get("url")
            if url:
                urls.append(str(url))

    for embed in message.get("embeds") or []:
        if not isinstance(embed, dict):
            continue
        if embed.get("type") not in ("image", "rich", None):
            continue
        for key in ("image", "thumbnail"):
            block = embed.get(key)
            if isinstance(block, dict):
                url = block.get("proxy_url") or block.get("url")
                if url:
                    urls.append(str(url))

    content = str(message.get("content") or "")
    if not urls and content:
        urls.extend(INLINE_IMAGE_URL_RE.findall(content))

    deduped: list[str] = []
    seen: set[str] = set()
    expiries: list[str] = []
    for url in urls:
        if url and url not in seen:
            seen.add(url)
            deduped.append(url)
            exp = parse_discord_expiry_iso(url)
            if exp:
                expiries.append(exp)

    earliest = min(expiries) if expiries else None
    return MessageMediaExtract(thumbnail_urls=deduped, earliest_expiry_iso=earliest)
