"""Pure domain helpers for full-archive modeling, asset path normalization, and count reconciliation."""

from __future__ import annotations

import re
from dataclasses import dataclass

_WIN_DRIVE_RE = re.compile(r"^[A-Za-z]:[/\\]+")
_KNOWN_ANCHORS = ("/cards/", "/attachments/", "/reviews/", "/tutorials/", "/covers/")


def normalize_asset_path(raw_path: str | None) -> str:
    """Strip legacy Windows/OneDrive prefixes into a portable POSIX relative asset path."""
    if not raw_path:
        return ""
    cleaned = raw_path.strip().replace("\\", "/")
    cleaned = _WIN_DRIVE_RE.sub("", cleaned)
    lower = cleaned.lower()
    for anchor in _KNOWN_ANCHORS:
        idx = lower.rfind(anchor)
        if idx != -1:
            return cleaned[idx + 1 :].lstrip("/")
    parts = [p for p in cleaned.split("/") if p and p not in (".", "..")]
    if len(parts) >= 2:
        return "/".join(parts[-2:])
    return parts[0] if parts else ""


@dataclass(frozen=True)
class TableReconciliation:
    table: str
    source_count: int
    target_count: int

    @property
    def matched(self) -> bool:
        return self.source_count == self.target_count


def reconcile_counts(
    source_counts: dict[str, int], target_counts: dict[str, int]
) -> dict[str, object]:
    """Compare source and target table counts for 1:1 migration verification."""
    items: list[dict[str, object]] = []
    all_matched = True
    for table in sorted(source_counts):
        src = int(source_counts.get(table, 0))
        dst = int(target_counts.get(table, 0))
        rec = TableReconciliation(table=table, source_count=src, target_count=dst)
        if not rec.matched:
            all_matched = False
        items.append(
            {
                "table": rec.table,
                "source_count": rec.source_count,
                "target_count": rec.target_count,
                "matched": rec.matched,
            }
        )
    return {"all_matched": all_matched, "tables": items}
