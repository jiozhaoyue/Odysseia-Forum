"""Single-writer daemon & client proxy for lock-free multi-process SQLite ingestion."""

from __future__ import annotations

import json
import threading
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from ody_core.models import AuthorRecord, ChannelRecord, IngestEnvelope
from ody_core.ports import StorageAdapter, TokenizerAdapter


def make_writer_server(
    storage: StorageAdapter,
    tokenizer: TokenizerAdapter,
    host: str = "127.0.0.1",
    port: int = 18772,
) -> ThreadingHTTPServer:
    """Serialize all SQLite writes across N worker processes onto a single locked writer."""
    write_lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _reply(self, payload: dict[str, Any], code: int = HTTPStatus.OK) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self) -> None:
            if self.path == "/health":
                with write_lock:
                    self._reply(storage.health())
                return
            self._reply({"error": "not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            body = self._read_json()
            try:
                with write_lock:
                    if self.path == "/upsert_channel":
                        storage.upsert_channel(ChannelRecord.model_validate(body))
                        self._reply({"ok": True})
                        return
                    if self.path == "/upsert_author":
                        storage.upsert_author(AuthorRecord.model_validate(body))
                        self._reply({"ok": True})
                        return
                    if self.path == "/upsert_thread":
                        env = IngestEnvelope.model_validate(body)
                        changed, seq = storage.upsert_thread_envelope(env, tokenizer=tokenizer)
                        self._reply({"changed": changed, "change_seq": seq})
                        return
                    if self.path == "/record_missing":
                        deleted = storage.record_thread_missing(
                            str(body["thread_id"]),
                            soft_delete_threshold=int(body.get("soft_delete_threshold", 3)),
                            recheck_after_hours=int(body.get("recheck_after_hours", 12)),
                            observed_at=body.get("observed_at"),
                        )
                        self._reply({"is_deleted": deleted})
                        return
            except Exception as exc:  # noqa: BLE001 - HTTP boundary returns JSON 500
                self._reply({"error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
                return
            self._reply({"error": "not found"}, HTTPStatus.NOT_FOUND)

    return ThreadingHTTPServer((host, port), Handler)


def parse_writer_host_port(url: str) -> tuple[str, int]:
    parsed = urlparse(url)
    return parsed.hostname or "127.0.0.1", parsed.port or 18772


class WriterDaemonClient:
    """Routes writes to the single-writer daemon while serving reads directly from RO SQLite."""

    name = "sqlite_writer_client"

    def __init__(self, writer_url: str, reader: StorageAdapter, *, timeout_s: float = 15.0) -> None:
        self.base_url = writer_url.rstrip("/")
        self.reader = reader
        self.timeout_s = timeout_s

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def list_channels(self, guild_id: str | None = None) -> list[ChannelRecord]:
        return self.reader.list_channels(guild_id=guild_id)

    def get_author(self, author_id: str, now_iso: str | None = None) -> AuthorRecord | None:
        return self.reader.get_author(author_id, now_iso=now_iso)

    def upsert_channel(self, channel: ChannelRecord) -> None:
        self._post("/upsert_channel", channel.model_dump())

    def upsert_author(self, author: AuthorRecord) -> None:
        self._post("/upsert_author", author.model_dump())

    def upsert_thread_envelope(
        self,
        envelope: IngestEnvelope,
        tokenizer: TokenizerAdapter | None = None,
    ) -> tuple[bool, int]:
        res = self._post("/upsert_thread", envelope.model_dump())
        return bool(res["changed"]), int(res["change_seq"])

    def record_thread_missing(
        self,
        thread_id: str,
        *,
        soft_delete_threshold: int = 3,
        recheck_after_hours: int = 12,
        observed_at: str | None = None,
    ) -> bool:
        res = self._post(
            "/record_missing",
            {
                "thread_id": thread_id,
                "soft_delete_threshold": soft_delete_threshold,
                "recheck_after_hours": recheck_after_hours,
                "observed_at": observed_at,
            },
        )
        return bool(res["is_deleted"])

    def close(self) -> None:
        self.reader.close()
