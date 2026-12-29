"""Unified headless CLI entrypoint (`odysseia`)."""

from __future__ import annotations

import argparse
import asyncio
import json
import multiprocessing
import sys
from pathlib import Path
from typing import Any

from ody_adapters.ratelimit.inprocess import RateLimitCore
from ody_adapters.ratelimit.local_coordinator import make_coordinator_server, parse_host_port
from ody_adapters.storage.archive_sqlite import SQLiteArchiveStore
from ody_adapters.storage.d1 import CloudflareD1SyncTarget, export_sqlite_to_d1_sql
from ody_adapters.storage.mirror_client import CloudMirrorClient
from ody_core.registry import default_registry
from ody_core.settings import AppSettings, load_settings
from ody_runtime.api.contracts import write_openapi_spec
from ody_runtime.bootstrap import (
    build_discord_client,
    build_personal_store,
    build_queue,
    build_ratelimiter,
    build_storage,
    build_tokenizer,
    register_builtin_adapters,
    resolve_data_root,
    resolve_db_path,
)
from ody_runtime.roles.crawl_worker import run_crawl_worker
from ody_runtime.roles.discover import run_discover_once
from ody_runtime.roles.exporter import (
    export_delta_jsonl,
    import_snapshot_to_storage,
    replay_jsonl_to_storage,
)
from ody_runtime.roles.sync_worker import push_delta_to_d1
from ody_runtime.roles.targeted_crawler import (
    crawl_thread_targeted,
    resolve_cloud_sync_url,
    resolve_sync_service_token,
    run_mirror_sync,
    sync_guild_channels_from_discord,
)
from ody_runtime.roles.writer_daemon import (
    WriterDaemonClient,
    make_writer_server,
    parse_writer_host_port,
)


def _worker_entry(settings_json: str, drain: bool, suffix: str) -> None:
    settings = AppSettings.model_validate_json(settings_json)
    tokenizer = build_tokenizer(settings)
    if settings.storage.adapter == "sqlite" and settings.storage.writer_mode == "daemon":
        reader = build_storage(settings, read_only=True)
        storage: Any = WriterDaemonClient(settings.storage.writer_url, reader)
    else:
        storage = build_storage(settings)
    queue = build_queue(settings)
    limiter = build_ratelimiter(settings)
    client = build_discord_client(settings, limiter)
    try:
        asyncio.run(
            run_crawl_worker(
                settings=settings,
                client=client,
                storage=storage,
                tokenizer=tokenizer,
                queue=queue,
                drain=drain,
                worker_suffix=suffix,
            )
        )
    finally:
        storage.close()


def _print_json(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="odysseia", description="Headless low-privilege forum indexer")
    parser.add_argument("--profile", default="balanced", help="Profile name (stealth|balanced|fast|targeted)")
    parser.add_argument("--config", default=None, help="Optional TOML override file path")

    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor", help="Validate config, adapter registry, and multi-process safety")
    sub.add_parser("migrate", help="Apply schema migrations to configured StorageAdapter")

    imp = sub.add_parser("import-snapshot", help="Read-only import external snapshot SQLite")
    imp.add_argument("--source-db", required=True, help="External snapshot SQLite path")

    imp_full = sub.add_parser("import-full-archive", help="Import index + all 10 full-archive tables from ody.sqlite3 with 1:1 count audit")
    imp_full.add_argument("--source-db", required=True, help="Source crawler SQLite path")

    ega = sub.add_parser("export-git-archive", help="Export pure-text structured JSON archive for Git and Google Drive sync")
    ega.add_argument("--output-dir", required=True, help="Target directory for pure-text archive files")

    cap = sub.add_parser("capture-thread", help="Targeted on-demand full message/pin capture for specific thread ID(s)")
    cap.add_argument("--thread-id", action="append", required=True, help="Target Discord thread ID (repeatable)")
    cap.add_argument("--max-pages", type=int, default=50, help="Max 100-message pages per thread")

    sub.add_parser("discover", help="Discover active/archived threads and enqueue idempotent jobs")

    sc = sub.add_parser("sync-channels", help="Sync real guild icons/names and category->channel tree from Discord")
    sc.add_argument("--guild-id", action="append", default=[], help="Guild ID override (repeatable)")

    ct = sub.add_parser("crawl-targeted", help="Targeted op/pin/bot/linked full crawl with local-first cache")
    ct.add_argument("--thread-id", action="append", default=[], help="Target Discord thread ID (repeatable)")
    ct.add_argument("--channel-id", action="append", default=[], help="Crawl threads from specific channel ID(s)")
    ct.add_argument("--max-pages", type=int, default=0, help="Max 100-message pages per thread (0=profile default)")
    ct.add_argument("--limit", type=int, default=20, help="Max threads when crawling by channel")

    ms = sub.add_parser("mirror-sync", help="Bidirectional lightweight index sync with Cloudflare Worker")
    ms.add_argument("--cloud-url", default=None, help="Cloud Worker base URL")
    ms.add_argument("--direction", default="both", choices=["both", "pull", "push"])
    ms.add_argument("--limit", type=int, default=200)

    rt = sub.add_parser("record-types", help="Inspect or add structured record_types whitelist entries")
    rt.add_argument("action", choices=["list", "add"])
    rt.add_argument("--code", default="")
    rt.add_argument("--category", default="system")
    rt.add_argument("--label-zh", default="")
    rt.add_argument("--label-en", default="")
    rt.add_argument("--description", default="")

    wk = sub.add_parser("worker", help="Run N stateless worker processes")
    wk.add_argument("--kind", default="crawl", choices=["crawl"])
    wk.add_argument("--procs", type=int, default=0, help="Override worker.procs")
    wk.add_argument("--drain", action="store_true", help="Exit when queue is empty")

    sub.add_parser("writer", help="Run dedicated SQLite single-writer daemon")
    sub.add_parser("ratelimit-daemon", help="Run shared local rate-limit coordinator daemon")

    exp = sub.add_parser("export-delta", help="Export threads changed since change_seq to JSONL")
    exp.add_argument("--since-seq", type=int, default=0)
    exp.add_argument("--output", required=True)

    rep = sub.add_parser("replay-delta", help="Replay neutral JSONL archive into configured StorageAdapter")
    rep.add_argument("--input", required=True)

    sub.add_parser("push-d1", help="Incrementally push changed rows to Cloudflare D1 with write-budget guard")

    d1s = sub.add_parser("export-d1-sql", help="Export canonical SQLite index + personal tables to D1 SQL seed")
    d1s.add_argument("--output", required=True)

    exd = sub.add_parser("export-data", help="Export personal and/or index data to portable JSON backup")
    exd.add_argument("--output", required=True)
    exd.add_argument("--scope", default="all", choices=["all", "personal", "index", "booklists", "collections", "follows", "preferences", "banners"])
    exd.add_argument("--user-id", default="owner")

    imd = sub.add_parser("import-data", help="Import JSON backup or original SQLite personal tables")
    imd.add_argument("--input", required=True)
    imd.add_argument("--mode", default="merge", choices=["merge", "replace"])
    imd.add_argument("--user-id", default="owner")
    imd.add_argument("--keep-owner", action="store_true")

    sub.add_parser("reindex-fts", help="Manually rebuild pre-tokenized columns and FTS projection")

    srv = sub.add_parser("serve", help="Run stateless read-only FastAPI server")
    srv.add_argument("--host", default=None)
    srv.add_argument("--port", type=int, default=None)
    srv.add_argument("--workers", type=int, default=None)

    oa = sub.add_parser("export-openapi", help="Generate contracts/api.openapi.json")
    oa.add_argument("--output", default="contracts/api.openapi.json")

    args = parser.parse_args(argv)

    if args.cmd == "export-openapi":
        target = write_openapi_spec(args.output)
        _print_json({"status": "ok", "output": str(target)})
        return 0

    settings = load_settings(profile=args.profile, config_file=args.config)
    register_builtin_adapters()

    if args.cmd == "doctor":
        errors = settings.validate_runtime_safety()
        report = {
            "status": "ok" if not errors else "error",
            "profile": settings.profile,
            "data_root": str(resolve_data_root(settings)),
            "db_path": str(resolve_db_path(settings)),
            "adapters": default_registry.list_adapters(),
            "errors": errors,
        }
        _print_json(report)
        return 0 if not errors else 2

    safety_errors = settings.validate_runtime_safety()
    if safety_errors:
        _print_json({"status": "blocked", "errors": safety_errors})
        return 2

    if args.cmd == "migrate":
        storage = build_storage(settings)
        try:
            storage.migrate()
            _print_json(storage.health())
        finally:
            storage.close()
        return 0

    if args.cmd == "import-snapshot":
        tokenizer = build_tokenizer(settings)
        storage = build_storage(settings)
        try:
            storage.migrate()
            result = asyncio.run(
                import_snapshot_to_storage(
                    source_db=args.source_db,
                    storage=storage,
                    tokenizer=tokenizer,
                    data_root=resolve_data_root(settings),
                )
            )
            _print_json({"status": "ok", **result})
        finally:
            storage.close()
        return 0

    if args.cmd == "import-full-archive":
        tokenizer = build_tokenizer(settings)
        storage = build_storage(settings)
        db_path = resolve_db_path(settings)
        archive = SQLiteArchiveStore(db_path)
        try:
            storage.migrate()
            index_res = asyncio.run(
                import_snapshot_to_storage(
                    source_db=args.source_db,
                    storage=storage,
                    tokenizer=tokenizer,
                    data_root=resolve_data_root(settings),
                )
            )
            archive_res = archive.import_from_crawler_db(args.source_db)
            _print_json(
                {
                    "status": "ok" if archive_res["all_matched"] else "mismatch",
                    "db_path": str(db_path),
                    "index": index_res,
                    "archive": archive_res,
                }
            )
            return 0 if archive_res["all_matched"] else 1
        finally:
            archive.close()
            storage.close()

    if args.cmd == "export-git-archive":
        archive = SQLiteArchiveStore(resolve_db_path(settings), read_only=True)
        try:
            counts = archive.export_git_archive(args.output_dir)
            _print_json(
                {
                    "status": "ok",
                    "output_dir": str(Path(args.output_dir).expanduser().resolve()),
                    "counts": counts,
                }
            )
        finally:
            archive.close()
        return 0

    if args.cmd == "capture-thread":
        limiter = build_ratelimiter(settings)
        client = build_discord_client(settings, limiter)
        archive = SQLiteArchiveStore(resolve_db_path(settings))
        try:
            archive.migrate()

            async def _capture_all() -> dict[str, dict[str, int]]:
                stats: dict[str, dict[str, int]] = {}
                for tid in args.thread_id:
                    fetched_msgs: list[dict[str, Any]] = []
                    before: str | None = None
                    for _ in range(max(1, args.max_pages)):
                        params = {"limit": "100"}
                        if before:
                            params["before"] = before
                        page = await client._request_json("GET", f"/channels/{tid}/messages", params=params)
                        if not isinstance(page, list) or not page:
                            break
                        for m in page:
                            author = m.get("author") or {}
                            fetched_msgs.append(
                                {
                                    "message_id": str(m.get("id", "")),
                                    "thread_id": str(tid),
                                    "channel_id": str(m.get("channel_id") or tid),
                                    "author_id": str(author.get("id") or ""),
                                    "author_name": str(author.get("username") or ""),
                                    "author_display": str(author.get("global_name") or author.get("username") or ""),
                                    "author_is_bot": 1 if author.get("bot") else 0,
                                    "content": str(m.get("content") or ""),
                                    "attachments_json": json.dumps(m.get("attachments") or [], ensure_ascii=False),
                                    "embeds_json": json.dumps(m.get("embeds") or [], ensure_ascii=False),
                                    "is_pinned": 1 if m.get("pinned") else 0,
                                    "has_attachment": 1 if (m.get("attachments") or []) else 0,
                                    "has_embed": 1 if (m.get("embeds") or []) else 0,
                                    "raw_json": json.dumps(m, ensure_ascii=False),
                                }
                            )
                        before = str(page[-1].get("id") or "")
                        if len(page) < 100 or not before:
                            break
                    written_m = archive.upsert_messages(fetched_msgs)
                    pins_raw = await client._request_json("GET", f"/channels/{tid}/pins")
                    pin_rows = [
                        {
                            "thread_id": str(tid),
                            "message_id": str(p.get("id", "")),
                            "author_name": str((p.get("author") or {}).get("username") or ""),
                            "content": str(p.get("content") or ""),
                        }
                        for p in (pins_raw if isinstance(pins_raw, list) else [])
                    ]
                    written_p = archive.upsert_pins(pin_rows)
                    stats[str(tid)] = {"messages": written_m, "pins": written_p}
                return stats

            res = asyncio.run(_capture_all())
            _print_json({"status": "ok", "captured": res})
        finally:
            archive.close()
        return 0

    if args.cmd == "sync-channels":
        storage = build_storage(settings)
        limiter = build_ratelimiter(settings)
        client = build_discord_client(settings, limiter)
        try:
            storage.migrate()
            gids = list(args.guild_id or []) or [g for g in [settings.source.guild_id, *settings.source.guild_ids] if g]
            res = asyncio.run(
                sync_guild_channels_from_discord(
                    client=client,
                    storage=storage,
                    guild_ids=gids,
                    whitelist_channel_ids=list(settings.source.channel_ids),
                    worker_id=settings.worker.worker_id,
                )
            )
            _print_json({"status": "ok", **res})
        finally:
            storage.close()
        return 0

    if args.cmd == "crawl-targeted":
        storage = build_storage(settings)
        archive = SQLiteArchiveStore(resolve_db_path(settings))
        limiter = build_ratelimiter(settings)
        client = build_discord_client(settings, limiter)
        try:
            storage.migrate()
            archive.migrate()
            tids = list(args.thread_id or [])
            if not tids and args.channel_id:
                for cid in args.channel_id:
                    rows = storage._conn.execute(
                        "SELECT thread_id FROM threads WHERE channel_id = ? AND is_deleted = 0 ORDER BY last_active_at DESC LIMIT ?",
                        (str(cid), int(args.limit)),
                    ).fetchall()
                    tids.extend([str(r["thread_id"]) for r in rows])

            async def _run_all() -> list[dict[str, Any]]:
                out: list[dict[str, Any]] = []
                for tid in tids:
                    out.append(
                        await crawl_thread_targeted(
                            tid,
                            client=client,
                            storage=storage,
                            archive=archive,
                            settings=settings,
                            max_pages=args.max_pages or None,
                            worker_id=settings.worker.worker_id,
                        )
                    )
                return out

            results = asyncio.run(_run_all())
            _print_json({"status": "ok", "count": len(results), "results": results})
        finally:
            archive.close()
            storage.close()
        return 0

    if args.cmd == "mirror-sync":
        cloud_url = resolve_cloud_sync_url(settings, args.cloud_url)
        token = resolve_sync_service_token(settings)
        if not cloud_url:
            _print_json({"status": "error", "detail": "cloud_sync_url is required (--cloud-url or ODY_CLOUD_SYNC_URL)"})
            return 2
        if not token:
            _print_json({"status": "error", "detail": "SYNC_SERVICE_TOKEN is required (env or ~/.config/odysseia/worker.env)"})
            return 2
        tokenizer = build_tokenizer(settings)
        storage = build_storage(settings)
        try:
            storage.migrate()
            mclient = CloudMirrorClient(base_url=cloud_url, service_token=token)
            res = run_mirror_sync(
                storage=storage,
                tokenizer=tokenizer,
                client=mclient,
                direction=args.direction,
                limit=args.limit,
                worker_id=settings.worker.worker_id,
            )
            _print_json({"status": "ok", **res})
        finally:
            storage.close()
        return 0

    if args.cmd == "record-types":
        storage = build_storage(settings)
        try:
            storage.migrate()
            if args.action == "list":
                items = [r.model_dump() for r in storage.list_record_types()]
                _print_json({"status": "ok", "count": len(items), "items": items})
            else:
                if not args.code.strip():
                    _print_json({"status": "error", "detail": "--code is required for add"})
                    return 2
                entry, auto_added = storage.ensure_record_type(
                    args.code,
                    category=args.category,
                    label_zh=args.label_zh,
                    label_en=args.label_en,
                    description=args.description,
                )
                _print_json({"status": "ok", "auto_added": auto_added, "item": entry.model_dump()})
        finally:
            storage.close()
        return 0

    if args.cmd == "discover":
        storage = build_storage(settings)
        queue = build_queue(settings)
        limiter = build_ratelimiter(settings)
        client = build_discord_client(settings, limiter)
        try:
            storage.migrate()
            result = asyncio.run(
                run_discover_once(settings=settings, client=client, storage=storage, queue=queue)
            )
            _print_json({"status": "ok", **result})
        finally:
            storage.close()
        return 0

    if args.cmd == "worker":
        procs = args.procs if args.procs > 0 else settings.worker.procs
        if procs > 1:
            settings_check = settings.model_copy(
                update={"worker": settings.worker.model_copy(update={"procs": procs})}
            )
            errs = settings_check.validate_runtime_safety()
            if errs:
                _print_json({"status": "blocked", "errors": errs})
                return 2
        if procs == 1:
            _worker_entry(settings.model_dump_json(), args.drain, "0")
            return 0
        payload_json = settings.model_dump_json()
        children = [
            multiprocessing.Process(target=_worker_entry, args=(payload_json, args.drain, str(i)))
            for i in range(procs)
        ]
        for proc in children:
            proc.start()
        for proc in children:
            proc.join()
        return 0 if all(p.exitcode == 0 for p in children) else 1

    if args.cmd == "writer":
        tokenizer = build_tokenizer(settings)
        storage = build_storage(settings)
        storage.migrate()
        host, port = parse_writer_host_port(settings.storage.writer_url)
        server = make_writer_server(storage, tokenizer, host=host, port=port)
        print(f"odysseia writer daemon listening on http://{host}:{port}", file=sys.stderr)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
            storage.close()
        return 0

    if args.cmd == "ratelimit-daemon":
        core = RateLimitCore(
            global_rps=settings.ratelimit.global_rps,
            bucket_rps=settings.ratelimit.bucket_rps,
            max_inflight=settings.ratelimit.max_inflight,
            cb_threshold=settings.ratelimit.cb_threshold,
            cb_cooldown_s=settings.ratelimit.cb_cooldown_s,
            jitter_ratio=settings.ratelimit.jitter_ratio,
        )
        host, port = parse_host_port(settings.ratelimit.coordinator_url)
        server = make_coordinator_server(core, host=host, port=port)
        print(f"odysseia ratelimit-daemon listening on http://{host}:{port}", file=sys.stderr)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return 0

    if args.cmd == "export-delta":
        storage = build_storage(settings, read_only=True)
        try:
            result = export_delta_jsonl(
                storage=storage,
                output_path=Path(args.output),
                since_seq=args.since_seq,
                batch_size=settings.sync.d1_batch_rows,
            )
            _print_json({"status": "ok", **result})
        finally:
            storage.close()
        return 0

    if args.cmd == "replay-delta":
        tokenizer = build_tokenizer(settings)
        storage = build_storage(settings)
        try:
            storage.migrate()
            result = replay_jsonl_to_storage(
                input_path=Path(args.input),
                storage=storage,
                tokenizer=tokenizer,
            )
            _print_json({"status": "ok", **result})
        finally:
            storage.close()
        return 0

    if args.cmd == "push-d1":
        storage = build_storage(settings)
        try:
            target = CloudflareD1SyncTarget()
            result = push_delta_to_d1(
                storage=storage,
                target=target,
                daily_write_budget=settings.sync.d1_daily_write_budget,
                batch_rows=settings.sync.d1_batch_rows,
            )
            _print_json({"status": "ok", **result})
        finally:
            storage.close()
        return 0

    if args.cmd == "export-d1-sql":
        db_path = resolve_db_path(settings)
        counts = export_sqlite_to_d1_sql(str(db_path), args.output)
        _print_json({"status": "ok", "output": str(Path(args.output).expanduser().resolve()), "counts": counts})
        return 0

    if args.cmd == "export-data":
        store = build_personal_store(settings)
        try:
            out_path = Path(args.output).expanduser().resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            payload = store.export_data(user_id=args.user_id, scope=args.scope)
            out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            _print_json({"status": "ok", "output": str(out_path), "scope": args.scope})
        finally:
            store.close()
        return 0

    if args.cmd == "import-data":
        from ody_adapters.source.external_snapshot import ExternalSnapshotSource

        in_path = Path(args.input).expanduser().resolve()
        if not in_path.is_file():
            raise FileNotFoundError(f"Input file not found: {in_path}")
        if in_path.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
            raw = ExternalSnapshotSource(in_path).read_personal_tables()
        else:
            raw = json.loads(in_path.read_text(encoding="utf-8"))
        store = build_personal_store(settings)
        try:
            counts = store.import_data(
                raw, user_id=args.user_id, mode=args.mode, remap_owner=not args.keep_owner
            )
            _print_json({"status": "ok", "input": str(in_path), "mode": args.mode, "counts": counts})
        finally:
            store.close()
        return 0

    if args.cmd == "reindex-fts":
        tokenizer = build_tokenizer(settings)
        storage = build_storage(settings)
        try:
            count = storage.reindex_fts(tokenizer)
            _print_json({"status": "ok", "reindexed": count})
        finally:
            storage.close()
        return 0

    if args.cmd == "serve":
        import os

        try:
            import uvicorn  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "serve requires optional dependency: pip install 'odysseia-indexer[api]'"
            ) from exc

        host = args.host or settings.api.host
        port = args.port or settings.api.port
        workers = args.workers or settings.api.workers
        os.environ["ODY_PROFILE"] = settings.profile
        if args.config:
            os.environ["ODY_CONFIG_FILE"] = str(Path(args.config).expanduser().resolve())
        uvicorn.run(
            "ody_runtime.api.app:create_app_from_env",
            factory=True,
            host=host,
            port=port,
            workers=workers,
        )
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
