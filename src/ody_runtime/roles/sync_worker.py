"""Budget-guarded incremental delta sync worker targeting Cloudflare D1."""

from __future__ import annotations

from typing import Any

from ody_adapters.storage.d1 import CloudflareD1SyncTarget, estimate_d1_row_writes
from ody_core.models import DeltaBatch, utc_now_iso
from ody_core.ports import StorageAdapter


def push_delta_to_d1(
    *,
    storage: StorageAdapter,
    target: CloudflareD1SyncTarget,
    daily_write_budget: int = 70000,
    batch_rows: int = 500,
    target_name: str = "cloudflare_d1",
    quota_day_utc: str | None = None,
) -> dict[str, Any]:
    """Push changed threads since last_change_seq without exceeding daily D1 write budget."""
    day = quota_day_utc or utc_now_iso()[:10]
    state = storage.get_sync_state(target_name)
    cursor = int(state.get("last_change_seq") or 0)
    used_today = int(state.get("rows_written_today") or 0) if state.get("quota_day_utc") == day else 0

    pushed_envelopes = 0
    written_est = 0
    budget_hit = False

    while True:
        remaining = daily_write_budget - (used_today + written_est)
        if remaining <= 0:
            budget_hit = True
            break
        batch = storage.export_delta(cursor, limit=batch_rows)
        if not batch.envelopes:
            break

        accepted = []
        est_chunk = 0
        next_cursor = cursor
        for env in batch.envelopes:
            cost = estimate_d1_row_writes(env)
            if est_chunk + cost > remaining:
                budget_hit = True
                break
            accepted.append(env)
            est_chunk += cost
            next_cursor = max(next_cursor, int(env.payload.get("change_seq") or 0))

        if not accepted:
            break

        actual_written = target.push_batch(
            DeltaBatch(from_seq=cursor, to_seq=next_cursor, envelopes=accepted)
        )
        storage.update_sync_state(
            target_name,
            last_change_seq=next_cursor,
            rows_written_delta=actual_written,
            quota_day_utc=day,
        )
        cursor = next_cursor
        pushed_envelopes += len(accepted)
        written_est += actual_written
        if budget_hit:
            break

    return {
        "target": target_name,
        "last_change_seq": cursor,
        "pushed_envelopes": pushed_envelopes,
        "rows_written_est": written_est,
        "budget_hit": budget_hit,
        "quota_day_utc": day,
    }
