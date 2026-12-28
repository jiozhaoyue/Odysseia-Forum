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
from ody_adapters.storage.d1 import CloudflareD1SyncTarget
from ody_core.registry import default_registry
from ody_core.settings import AppSettings, load_settings
from ody_runtime.api.contracts import write_openapi_spec
from ody_runtime.bootstrap import (
    build_discord_client,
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
    parser.add_argument("--profile", default="balanced", help="Profile name (stealth|balanced|fast)")
    parser.add_argument("--config", default=None, help="Optional TOML override file path")

    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor", help="Validate config, adapter registry, and multi-process safety")
    sub.add_parser("migrate", help="Apply schema migrations to configured StorageAdapter")

    imp = sub.add_parser("import-snapshot", help="Read-only import external snapshot SQLite")
    imp.add_argument("--source-db", required=True, help="External snapshot SQLite path")

    sub.add_parser("discover", help="Discover active/archived threads and enqueue idempotent jobs")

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
