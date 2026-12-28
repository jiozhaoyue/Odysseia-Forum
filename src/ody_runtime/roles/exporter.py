"""Snapshot import and neutral JSONL delta export / replay helpers."""

from __future__ import annotations

from pathlib import Path

from ody_adapters.source.external_snapshot import ExternalSnapshotSource
from ody_adapters.storage.jsonl import JsonlArchiveAdapter
from ody_core.models import AuthorRecord, ChannelRecord
from ody_core.ports import StorageAdapter, TokenizerAdapter


async def import_snapshot_to_storage(
    *,
    source_db: str | Path,
    storage: StorageAdapter,
    tokenizer: TokenizerAdapter,
    data_root: Path | None = None,
) -> dict[str, int]:
    source = ExternalSnapshotSource(source_db, data_root=data_root)
    stats = {"channels": 0, "authors": 0, "attachments": 0, "threads_changed": 0, "threads_skipped": 0}
    pending_attachments: list[dict] = []

    async for env in source.iter_envelopes():
        if env.entity_type == "channel":
            storage.upsert_channel(ChannelRecord.model_validate(env.payload))
            stats["channels"] += 1
        elif env.entity_type == "author":
            storage.upsert_author(AuthorRecord.model_validate(env.payload))
            stats["authors"] += 1
        elif env.entity_type == "attachment":
            pending_attachments.append(env.payload)
            if len(pending_attachments) >= 200:
                stats["attachments"] += storage.upsert_attachments(pending_attachments)
                pending_attachments.clear()
        elif env.entity_type == "thread":
            changed, _ = storage.upsert_thread_envelope(env, tokenizer=tokenizer)
            if changed:
                stats["threads_changed"] += 1
            else:
                stats["threads_skipped"] += 1

    if pending_attachments:
        stats["attachments"] += storage.upsert_attachments(pending_attachments)
    return stats


def export_delta_jsonl(
    *,
    storage: StorageAdapter,
    output_path: str | Path,
    since_seq: int = 0,
    batch_size: int = 500,
) -> dict[str, int]:
    sink = JsonlArchiveAdapter(output_path)
    cursor = int(since_seq)
    exported = 0
    first = True
    while True:
        batch = storage.export_delta(cursor, limit=batch_size)
        if not batch.envelopes:
            if first:
                sink.write_envelopes([], append=False)
            break
        exported += sink.write_envelopes(batch.envelopes, append=not first)
        first = False
        if batch.to_seq <= cursor:
            break
        cursor = batch.to_seq
    return {"from_seq": int(since_seq), "to_seq": cursor, "exported": exported}


def replay_jsonl_to_storage(
    *,
    input_path: str | Path,
    storage: StorageAdapter,
    tokenizer: TokenizerAdapter,
) -> dict[str, int]:
    src = JsonlArchiveAdapter(input_path)
    stats = {"changed": 0, "skipped": 0}
    for env in src.read_envelopes():
        if env.entity_type == "channel":
            storage.upsert_channel(ChannelRecord.model_validate(env.payload))
        elif env.entity_type == "author":
            storage.upsert_author(AuthorRecord.model_validate(env.payload))
        elif env.entity_type == "thread":
            changed, _ = storage.upsert_thread_envelope(env, tokenizer=tokenizer)
            if changed:
                stats["changed"] += 1
            else:
                stats["skipped"] += 1
    return stats
