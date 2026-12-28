"""Pure field-level lossless merge arbitration, content hashing, and soft-delete rules."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any

from ody_core.models import IngestEnvelope, TagRecord, ThreadRecord, utc_now_iso

# Fields where fresher observation wins when incoming value is present.
_FRESHNESS_FIELDS = (
    "title",
    "reaction_count",
    "reply_count",
    "last_active_at",
    "archived_at",
    "is_archived",
    "latest_update_at",
    "latest_update_link",
    "first_message_content",
    "first_message_excerpt",
)

# Fields merged non-destructively (non-empty incoming replaces empty existing, or newer non-empty wins).
_TEXT_FIELDS = (
    "guild_id",
    "channel_id",
    "author_id",
    "created_at",
    "cover_key",
    "source_url_expires_at",
)

_HASH_FIELDS = (
    "guild_id",
    "channel_id",
    "author_id",
    "title",
    "first_message_content",
    "first_message_excerpt",
    "created_at",
    "last_active_at",
    "archived_at",
    "is_archived",
    "reaction_count",
    "reply_count",
    "latest_update_at",
    "latest_update_link",
    "thumbnail_urls",
    "cover_key",
    "has_card",
    "card_meta",
    "is_rebuild",
    "rebuild_status",
    "tags",
    "title_tokens",
    "excerpt_tokens",
    "is_deleted",
)


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    norm = ts.strip()
    if norm.endswith("Z"):
        norm = norm[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(norm)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def _is_fresher(incoming_ts: str | None, existing_ts: str | None) -> bool:
    if not existing_ts:
        return True
    inc_dt = _parse_iso(incoming_ts)
    ext_dt = _parse_iso(existing_ts)
    if inc_dt is None:
        return False
    if ext_dt is None:
        return True
    return inc_dt >= ext_dt


def _is_non_empty(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, dict, tuple, set)):
        return bool(value)
    return True


def _normalize_tags(raw: Any, channel_id: str) -> list[TagRecord]:
    if not isinstance(raw, list):
        return []
    out: list[TagRecord] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, TagRecord):
            tid, name, cid = item.tag_id, item.name, item.channel_id or channel_id
        elif isinstance(item, dict):
            name = str(item.get("name") or "").strip()
            tid = str(item.get("tag_id") or item.get("id") or f"{channel_id}:{name}")
            cid = str(item.get("channel_id") or channel_id)
        else:
            name = str(item).strip()
            tid = f"{channel_id}:{name}"
            cid = channel_id
        if not name or tid in seen:
            continue
        seen.add(tid)
        out.append(TagRecord(tag_id=tid, channel_id=cid, name=name))
    out.sort(key=lambda t: (t.name, t.tag_id))
    return out


def compute_content_hash(record: ThreadRecord) -> str:
    """Compute stable SHA-256 digest over canonical searchable/display fields."""
    material: dict[str, Any] = {}
    for field in _HASH_FIELDS:
        val = getattr(record, field)
        if field == "tags":
            val = [t.model_dump() for t in val]
        material[field] = val
    encoded = json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
        "utf-8"
    )
    return hashlib.sha256(encoded).hexdigest()


def merge_thread(
    existing: ThreadRecord | None,
    envelope: IngestEnvelope,
    *,
    title_tokens: str | None = None,
    excerpt_tokens: str | None = None,
) -> tuple[ThreadRecord, bool]:
    """Losslessly merge an incoming thread envelope into an existing record.

    Returns (merged_record, changed). When content_hash is unchanged, changed is False
    so storage adapters can skip redundant writes and preserve D1/FTS quotas.
    """
    payload = envelope.payload
    thread_id = str(payload["thread_id"])
    incoming_ts = envelope.observed_at or utc_now_iso()
    source = envelope.source

    if existing is None:
        channel_id = str(payload.get("channel_id") or "")
        record = ThreadRecord(
            thread_id=thread_id,
            guild_id=str(payload.get("guild_id") or ""),
            channel_id=channel_id,
            author_id=str(payload.get("author_id") or ""),
            title=str(payload.get("title") or ""),
            first_message_content=str(payload.get("first_message_content") or ""),
            first_message_excerpt=str(payload.get("first_message_excerpt") or ""),
            created_at=payload.get("created_at"),
            last_active_at=payload.get("last_active_at"),
            archived_at=payload.get("archived_at"),
            is_archived=bool(payload.get("is_archived", False)),
            reaction_count=int(payload.get("reaction_count") or 0),
            reply_count=int(payload.get("reply_count") or 0),
            latest_update_at=payload.get("latest_update_at"),
            latest_update_link=payload.get("latest_update_link"),
            display_count=int(payload.get("display_count") or 0),
            collection_count=int(payload.get("collection_count") or 0),
            thumbnail_urls=[str(u) for u in (payload.get("thumbnail_urls") or []) if str(u).strip()],
            cover_key=payload.get("cover_key"),
            cover_status=payload.get("cover_status") or ("pending" if payload.get("thumbnail_urls") else "none"),
            source_url_expires_at=payload.get("source_url_expires_at"),
            has_card=bool(payload.get("has_card", False)),
            card_meta=dict(payload.get("card_meta") or {}),
            is_rebuild=bool(payload.get("is_rebuild", False)),
            rebuild_status=payload.get("rebuild_status") or "normal",
            tags=_normalize_tags(payload.get("tags"), channel_id),
            title_tokens=title_tokens if title_tokens is not None else str(payload.get("title_tokens") or ""),
            excerpt_tokens=excerpt_tokens if excerpt_tokens is not None else str(payload.get("excerpt_tokens") or ""),
            primary_source=source,
            field_provenance={
                field: {"source": source, "observed_at": incoming_ts}
                for field in (*_FRESHNESS_FIELDS, *_TEXT_FIELDS, "tags", "thumbnail_urls", "card_meta")
                if field in payload and _is_non_empty(payload.get(field))
            },
            updated_at=incoming_ts,
        )
        record.content_hash = compute_content_hash(record)
        return record, True

    data = existing.model_copy(deep=True).model_dump()
    prov: dict[str, dict[str, str]] = data.get("field_provenance") or {}
    existing_ch = str(data.get("channel_id") or "")

    for field in _TEXT_FIELDS:
        if field not in payload:
            continue
        val = payload.get(field)
        if not _is_non_empty(val):
            continue
        prev_ts = (prov.get(field) or {}).get("observed_at")
        if not _is_non_empty(data.get(field)) or _is_fresher(incoming_ts, prev_ts):
            data[field] = str(val)
            prov[field] = {"source": source, "observed_at": incoming_ts}

    for field in _FRESHNESS_FIELDS:
        if field not in payload:
            continue
        val = payload.get(field)
        # Never overwrite non-empty existing text/timestamp with empty incoming values.
        if field not in ("reaction_count", "reply_count", "is_archived") and not _is_non_empty(val):
            continue
        prev_ts = (prov.get(field) or {}).get("observed_at")
        cur_empty = not _is_non_empty(data.get(field))
        if cur_empty or _is_fresher(incoming_ts, prev_ts):
            if field in ("reaction_count", "reply_count"):
                data[field] = int(val or 0)
            elif field == "is_archived":
                data[field] = bool(val)
            else:
                data[field] = str(val)
            prov[field] = {"source": source, "observed_at": incoming_ts}

    if "thumbnail_urls" in payload:
        incoming_urls = [str(u) for u in (payload.get("thumbnail_urls") or []) if str(u).strip()]
        if incoming_urls:
            prev_ts = (prov.get("thumbnail_urls") or {}).get("observed_at")
            if not data.get("thumbnail_urls") or _is_fresher(incoming_ts, prev_ts):
                data["thumbnail_urls"] = incoming_urls
                prov["thumbnail_urls"] = {"source": source, "observed_at": incoming_ts}
                if data.get("cover_status") == "none":
                    data["cover_status"] = "pending"

    if "card_meta" in payload and _is_non_empty(payload.get("card_meta")):
        merged_meta = dict(data.get("card_meta") or {})
        merged_meta.update(dict(payload["card_meta"]))
        data["card_meta"] = merged_meta
        prov["card_meta"] = {"source": source, "observed_at": incoming_ts}
    if payload.get("has_card"):
        data["has_card"] = True

    if payload.get("is_rebuild"):
        data["is_rebuild"] = True
        inc_status = payload.get("rebuild_status") or "normal"
        # Upgrade missing_source -> ok if a newer source resolves the repair message; never downgrade ok -> missing_source.
        if data.get("rebuild_status") != "ok" or inc_status == "ok":
            data["rebuild_status"] = inc_status

    if "tags" in payload:
        incoming_tags = _normalize_tags(payload.get("tags"), str(data.get("channel_id") or existing_ch))
        if incoming_tags:
            prev_ts = (prov.get("tags") or {}).get("observed_at")
            if not data.get("tags") or _is_fresher(incoming_ts, prev_ts):
                data["tags"] = [t.model_dump() for t in incoming_tags]
                prov["tags"] = {"source": source, "observed_at": incoming_ts}

    # Seeing a live thread again clears soft-delete state.
    if not payload.get("is_deleted", False):
        data["is_deleted"] = False
        data["missing_since"] = None
        data["missing_count"] = 0
        data["next_recheck_at"] = None

    data["display_count"] = max(int(data.get("display_count") or 0), int(payload.get("display_count") or 0))
    data["collection_count"] = max(
        int(data.get("collection_count") or 0), int(payload.get("collection_count") or 0)
    )
    data["field_provenance"] = prov

    if title_tokens is not None:
        data["title_tokens"] = title_tokens
    elif not data.get("title_tokens") and payload.get("title_tokens"):
        data["title_tokens"] = str(payload["title_tokens"])

    if excerpt_tokens is not None:
        data["excerpt_tokens"] = excerpt_tokens
    elif not data.get("excerpt_tokens") and payload.get("excerpt_tokens"):
        data["excerpt_tokens"] = str(payload["excerpt_tokens"])

    merged = ThreadRecord(**data)
    new_hash = compute_content_hash(merged)
    if new_hash == existing.content_hash:
        return existing, False

    merged.content_hash = new_hash
    merged.updated_at = incoming_ts
    return merged, True


def record_missing_404(
    existing: ThreadRecord,
    *,
    soft_delete_threshold: int = 3,
    recheck_after_hours: int = 12,
    observed_at: str | None = None,
) -> ThreadRecord:
    """Apply confirmed HTTP 404 observation. Never physically deletes metadata."""
    ts = observed_at or utc_now_iso()
    dt = _parse_iso(ts) or datetime.now(timezone.utc)
    next_check = (dt + timedelta(hours=max(1, recheck_after_hours))).isoformat()
    missing_count = existing.missing_count + 1
    is_deleted = existing.is_deleted or missing_count >= max(1, soft_delete_threshold)
    updated = existing.model_copy(
        update={
            "missing_since": existing.missing_since or ts,
            "missing_count": missing_count,
            "is_deleted": is_deleted,
            "next_recheck_at": next_check,
            "updated_at": ts,
        }
    )
    updated.content_hash = compute_content_hash(updated)
    return updated
