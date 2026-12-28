"""Pure query parsing helpers (keywords, math ranges, UTC dates, virtual tags)."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

from ody_core.models import ChannelMappingRule


class InvalidRangeFormat(ValueError):
    """Raised when a mathematical interval range filter is malformed."""


def sanitize_keywords(text: str, max_length: int = 500) -> str:
    if not text:
        return ""
    cleaned = "".join(ch for ch in text if ord(ch) >= 32 or ch in "\n\r\t")
    return cleaned[:max_length].strip()


def parse_keywords(query: str) -> tuple[str | None, list[str], list[str], str]:
    """Parse `author:`, exact `"phrase"`, and `-exclude` tokens."""
    if not query or not isinstance(query, str):
        return None, [], [], ""
    text = sanitize_keywords(query)
    author_name: str | None = None
    include_keywords: list[str] = []
    exclude_keywords: list[str] = []
    used: set[int] = set()

    for match in re.finditer(r'author:\s*(?:"([^"]+)"|(\S+))', text, re.IGNORECASE):
        author_name = (match.group(1) or match.group(2) or "").strip() or None
        used.update(range(match.start(), match.end()))

    for match in re.finditer(r'"([^"]+)"', text):
        if match.start() not in used:
            kw = match.group(1).strip()
            if kw:
                include_keywords.append(kw)
            used.update(range(match.start(), match.end()))

    for match in re.finditer(r"-(\S+)", text):
        if match.start() not in used and (match.start() == 0 or text[match.start() - 1] != ":"):
            kw = match.group(1).strip()
            if kw:
                exclude_keywords.append(kw)
            used.update(range(match.start(), match.end()))

    parts: list[str] = []
    buf: list[str] = []
    for i, ch in enumerate(text):
        if i in used:
            if buf:
                word = "".join(buf).strip()
                if word:
                    parts.append(word)
                buf = []
        else:
            buf.append(ch)
    if buf:
        word = "".join(buf).strip()
        if word:
            parts.append(word)

    return author_name, include_keywords, exclude_keywords, " ".join(parts).strip()


def parse_range_string(range_str: str) -> tuple[int, int, str, str]:
    """Parse interval notation like `[0, 100)` or `(50, 200]`."""
    norm = range_str.strip()
    for src, dst in (("，", ","), ("（", "("), ("）", ")"), ("【", "["), ("】", "]")):
        norm = norm.replace(src, dst)
    match = re.fullmatch(r"([(\[])\s*(-?\d+)\s*,\s*(-?\d+)\s*([)\]])", norm)
    if not match:
        raise InvalidRangeFormat("Range must look like `[10, 100)` or `(50, 200]`.")
    left, min_s, max_s, right = match.groups()
    min_val, max_val = int(min_s), int(max_s)
    if min_val > max_val:
        raise InvalidRangeFormat(f"Range start {min_val} cannot exceed end {max_val}.")
    return min_val, max_val, (">=" if left == "[" else ">"), ("<=" if right == "]" else "<")


def parse_time_string(time_str: str | None, *, now: datetime | None = None) -> datetime | None:
    """Parse YYYY-MM-DD or relative offsets (-7d, +2w, -1y) into UTC datetime."""
    if not time_str:
        return None
    text = time_str.strip()
    abs_match = re.fullmatch(r"(\d{4})[\s/—．.\-]+(\d{1,2})[\s/—．.\-]+(\d{1,2})", text)
    if abs_match:
        year, month, day = map(int, abs_match.groups())
        return datetime(year, month, day, tzinfo=timezone.utc)

    rel_match = re.fullmatch(r"([+-]?)\s*(\d+)\s*(d|day|天|w|week|周|星期|y|year|年)", text, re.IGNORECASE)
    if not rel_match:
        raise ValueError(f"Unrecognized time format: {time_str}")
    sign, num_s, unit = rel_match.groups()
    num = int(num_s)
    delta = num if sign == "+" else -num
    unit_l = unit.lower()
    if unit_l in ("d", "day", "天"):
        td = timedelta(days=delta)
    elif unit_l in ("w", "week", "周", "星期"):
        td = timedelta(weeks=delta)
    else:
        td = timedelta(days=delta * 365)

    base = now.astimezone(timezone.utc) if now else datetime.now(timezone.utc)
    target = base + td
    if sign != "+":
        return target.replace(hour=0, minute=0, second=0, microsecond=0)
    return target.replace(hour=23, minute=59, second=59, microsecond=999999)


def resolve_virtual_tags(
    *,
    channel_ids: list[str],
    include_tags: list[str],
    exclude_tags: list[str],
    channel_mappings: dict[str, list[ChannelMappingRule]] | None,
) -> tuple[list[str], list[str], list[str], list[str], dict[str, list[str]]]:
    """Resolve virtual tag mappings into effective channel/tag filters.

    Returns (effective_channels, real_include_tags, real_exclude_tags, virtual_tag_names, ch_to_virtual).
    """
    if not channel_mappings or len(channel_ids) != 1:
        return list(channel_ids), list(include_tags), list(exclude_tags), [], {}

    origin = channel_ids[0]
    rules = channel_mappings.get(origin) or []
    if not rules:
        return list(channel_ids), list(include_tags), list(exclude_tags), [], {}

    lookup = {r.tag_name: set(r.source_channel_ids) for r in rules}
    virtual_names = [r.tag_name for r in rules]
    virtual_set = set(virtual_names)

    inc_v = [t for t in include_tags if t in virtual_set]
    exc_v = [t for t in exclude_tags if t in virtual_set]
    real_inc = [t for t in include_tags if t not in virtual_set]
    real_exc = [t for t in exclude_tags if t not in virtual_set]

    excluded_ch: set[str] = set()
    for vt in exc_v:
        excluded_ch.update(lookup[vt])

    if inc_v:
        sets = [lookup[vt] for vt in inc_v]
        eff = set.intersection(*sets) - excluded_ch
        effective_channels = sorted(eff)
    else:
        all_mapped = set().union(*lookup.values()) - excluded_ch
        effective_channels = [origin, *sorted(all_mapped)]

    ch_to_virtual: dict[str, list[str]] = {}
    for rule in rules:
        for src in rule.source_channel_ids:
            ch_to_virtual.setdefault(src, []).append(rule.tag_name)

    return effective_channels, real_inc, real_exc, virtual_names, ch_to_virtual
