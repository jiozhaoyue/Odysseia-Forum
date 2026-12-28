"""Shared multi-process local rate-limit coordinator daemon & client (zero extra dependencies)."""

from __future__ import annotations

import asyncio
import json
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

from ody_adapters.ratelimit.inprocess import RateLimitCore
from ody_core.models import RateLimitPermit


def make_coordinator_server(core: RateLimitCore, host: str = "127.0.0.1", port: int = 18771) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _reply(self, payload: dict[str, Any], code: int = HTTPStatus.OK) -> None:
            raw = json.dumps(payload).encode("utf-8")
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
            if self.path == "/stats":
                self._reply(core.stats())
                return
            if self.path == "/health":
                self._reply({"status": "ok"})
                return
            self._reply({"error": "not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            body = self._read_json()
            route = str(body.get("route_key") or "global")
            if self.path == "/acquire":
                permit = core.acquire(route)
                self._reply(permit.model_dump())
                return
            if self.path == "/release":
                core.release(route)
                self._reply({"ok": True})
                return
            if self.path == "/observe_headers":
                core.observe_headers(route, dict(body.get("headers") or {}))
                self._reply({"ok": True})
                return
            if self.path == "/observe_429":
                core.observe_429(
                    route,
                    float(body.get("retry_after") or 1.0),
                    is_global=bool(body.get("is_global", False)),
                )
                self._reply({"ok": True})
                return
            if self.path == "/observe_success":
                core.observe_success(route)
                self._reply({"ok": True})
                return
            self._reply({"error": "not found"}, HTTPStatus.NOT_FOUND)

    return ThreadingHTTPServer((host, port), Handler)


def parse_host_port(url: str) -> tuple[str, int]:
    parsed = urlparse(url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 18771
    return host, port


class LocalCoordinatorRateLimitClient:
    """Thin client delegating all rate-limit decisions to the shared coordinator daemon."""

    name = "local_coordinator"

    def __init__(self, coordinator_url: str, *, timeout_s: float = 5.0) -> None:
        self.base_url = coordinator_url.rstrip("/")
        self.timeout_s = timeout_s

    def _post_sync(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _get_sync(self, path: str) -> dict[str, Any]:
        with urllib.request.urlopen(f"{self.base_url}{path}", timeout=self.timeout_s) as resp:
            return json.loads(resp.read().decode("utf-8"))

    async def acquire(self, route_key: str) -> RateLimitPermit:
        data = await asyncio.to_thread(self._post_sync, "/acquire", {"route_key": route_key})
        return RateLimitPermit.model_validate(data)

    async def release(self, route_key: str) -> None:
        await asyncio.to_thread(self._post_sync, "/release", {"route_key": route_key})

    async def observe_headers(self, route_key: str, headers: dict[str, str]) -> None:
        await asyncio.to_thread(
            self._post_sync, "/observe_headers", {"route_key": route_key, "headers": headers}
        )

    async def observe_429(
        self, route_key: str, retry_after: float, is_global: bool = False
    ) -> None:
        await asyncio.to_thread(
            self._post_sync,
            "/observe_429",
            {"route_key": route_key, "retry_after": retry_after, "is_global": is_global},
        )

    async def observe_success(self, route_key: str) -> None:
        await asyncio.to_thread(self._post_sync, "/observe_success", {"route_key": route_key})

    async def stats(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._get_sync, "/stats")
