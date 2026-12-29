"""Bidirectional cloud-local lightweight index mirror client (Cloudflare Worker /v1/sync/mirror/*)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

TransportFunc = Callable[[str, str, dict[str, str], dict[str, Any] | None], tuple[int, dict[str, Any]]]


def _default_httpx_transport(timeout_s: float = 20.0) -> TransportFunc:
    import httpx  # type: ignore[import-not-found]

    def _send(
        method: str,
        url: str,
        headers: dict[str, str],
        payload: dict[str, Any] | None,
    ) -> tuple[int, dict[str, Any]]:
        with httpx.Client(timeout=timeout_s, follow_redirects=False) as client:
            resp = client.request(method, url, headers=headers, json=payload)
            try:
                body = resp.json() if resp.text else {}
            except json.JSONDecodeError:
                body = {"raw_text": resp.text[:500]}
            if not isinstance(body, dict):
                body = {"data": body}
            return resp.status_code, body

    return _send


class CloudMirrorError(RuntimeError):
    def __init__(self, status_code: int, detail: Any) -> None:
        super().__init__(f"Cloud mirror HTTP {status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


class CloudMirrorClient:
    """Stateless HTTP client for cloud-local mirror endpoints."""

    def __init__(
        self,
        *,
        base_url: str,
        service_token: str,
        timeout_s: float = 20.0,
        transport: TransportFunc | None = None,
    ) -> None:
        self.base_url = str(base_url or "").strip().rstrip("/")
        self.service_token = str(service_token or "").strip()
        if not self.base_url:
            raise ValueError("cloud_sync_url is required")
        self._transport = transport or _default_httpx_transport(timeout_s=timeout_s)

    def _headers(self) -> dict[str, str]:
        h = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "OdysseiaMirrorWorker/2.0",
        }
        if self.service_token:
            h["Authorization"] = f"Bearer {self.service_token}"
            h["X-API-Key"] = self.service_token
        return h

    def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        status, body = self._transport("POST", f"{self.base_url}{path}", self._headers(), payload)
        if status >= 400 or status == 302:
            raise CloudMirrorError(status, body)
        return body

    def coverage_check(self, threads: list[dict[str, Any]]) -> dict[str, Any]:
        return self._post("/v1/sync/mirror/coverage-check", {"threads": threads})

    def pull(
        self,
        *,
        since_updated_at: str = "",
        limit: int = 200,
        include_tasks: bool = True,
    ) -> dict[str, Any]:
        return self._post(
            "/v1/sync/mirror/pull",
            {
                "since_updated_at": since_updated_at,
                "limit": max(1, min(500, int(limit))),
                "include_tasks": bool(include_tasks),
            },
        )

    def push(self, payload: dict[str, Any]) -> dict[str, Any]:
        return self._post("/v1/sync/mirror/push", payload)

    def claim_tasks(
        self,
        *,
        worker_id: str,
        limit: int = 10,
        lease_seconds: int = 600,
        task_kinds: list[str] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "worker_id": worker_id,
            "limit": max(1, min(50, int(limit))),
            "lease_seconds": max(30, min(3600, int(lease_seconds))),
        }
        if task_kinds:
            body["task_kinds"] = list(task_kinds)
        return self._post("/v1/sync/tasks/claim", body)

    def ack_task(
        self,
        *,
        task_id: str,
        worker_id: str,
        status: str = "done",
        last_error: str = "",
        run_after_ms: int = 0,
    ) -> dict[str, Any]:
        return self._post(
            "/v1/sync/tasks/ack",
            {
                "task_id": task_id,
                "worker_id": worker_id,
                "status": status,
                "last_error": last_error,
                "run_after_ms": int(run_after_ms),
            },
        )
