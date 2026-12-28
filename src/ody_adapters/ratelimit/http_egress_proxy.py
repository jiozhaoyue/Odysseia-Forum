"""HTTP Egress Proxy RateLimitAdapter delegating Discord buckets to nirn-proxy / twilight-http-proxy."""

from __future__ import annotations

import asyncio
from typing import Any

from ody_core.models import RateLimitPermit


class HttpEgressProxyRateLimitAdapter:
    """Thin local inflight guard when all Discord REST traffic exits via an external REST proxy."""

    name = "http_egress_proxy"

    def __init__(self, egress_proxy_url: str, *, max_inflight: int = 8) -> None:
        if not egress_proxy_url.strip():
            raise ValueError("ratelimit.egress_proxy_url must be configured for http_egress_proxy")
        self.egress_proxy_url = egress_proxy_url.rstrip("/")
        self.max_inflight = max(1, int(max_inflight))
        self._inflight = 0
        self._lock = asyncio.Lock()
        self._total_grants = 0
        self._total_429 = 0

    async def acquire(self, route_key: str) -> RateLimitPermit:
        async with self._lock:
            if self._inflight >= self.max_inflight:
                return RateLimitPermit(
                    granted=False,
                    wait_seconds=0.05,
                    reason="proxy_max_inflight",
                    bucket_key="egress_proxy",
                )
            self._inflight += 1
            self._total_grants += 1
            return RateLimitPermit(granted=True, wait_seconds=0.0, reason="ok", bucket_key="egress_proxy")

    async def release(self, route_key: str) -> None:
        async with self._lock:
            self._inflight = max(0, self._inflight - 1)

    async def observe_headers(self, route_key: str, headers: dict[str, str]) -> None:
        # Upstream REST proxy owns bucket state and pacing.
        return

    async def observe_429(
        self, route_key: str, retry_after: float, is_global: bool = False
    ) -> None:
        async with self._lock:
            self._total_429 += 1

    async def observe_success(self, route_key: str) -> None:
        return

    async def stats(self) -> dict[str, Any]:
        async with self._lock:
            return {
                "adapter": self.name,
                "egress_proxy_url": self.egress_proxy_url,
                "inflight": self._inflight,
                "max_inflight": self.max_inflight,
                "total_grants": self._total_grants,
                "total_429": self._total_429,
            }
