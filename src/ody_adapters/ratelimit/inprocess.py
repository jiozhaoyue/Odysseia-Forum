"""In-process Discord-aware rate limiter with bucket tracking, 429 backoff, and circuit breaker."""

from __future__ import annotations

import asyncio
import random
import threading
import time
from typing import Any

from ody_core.models import RateLimitPermit


class RateLimitCore:
    """Thread-safe shared state machine used by both in-process and daemon coordinators."""

    def __init__(
        self,
        *,
        global_rps: float = 3.0,
        bucket_rps: float = 1.5,
        max_inflight: int = 2,
        cb_threshold: int = 5,
        cb_cooldown_s: float = 180.0,
        jitter_ratio: float = 0.2,
    ) -> None:
        self.global_rps = max(0.05, float(global_rps))
        self.bucket_rps = max(0.05, float(bucket_rps))
        self.max_inflight = max(1, int(max_inflight))
        self.cb_threshold = max(1, int(cb_threshold))
        self.cb_cooldown_s = max(0.05, float(cb_cooldown_s))
        self.jitter_ratio = max(0.0, min(1.0, float(jitter_ratio)))

        self._lock = threading.Lock()
        self._inflight = 0
        self._global_next_at = 0.0
        self._global_pause_until = 0.0
        self._cb_open_until = 0.0
        self._consecutive_429 = 0
        self._total_429 = 0
        self._total_grants = 0

        self._route_to_bucket: dict[str, str] = {}
        self._bucket_next_at: dict[str, float] = {}
        self._bucket_pause_until: dict[str, float] = {}

    def _jitter(self, delay: float) -> float:
        if delay <= 0 or self.jitter_ratio <= 0:
            return max(0.0, delay)
        return max(0.0, delay * (1.0 + random.uniform(0.0, self.jitter_ratio)))

    def acquire(self, route_key: str) -> RateLimitPermit:
        now = time.monotonic()
        with self._lock:
            bucket = self._route_to_bucket.get(route_key, route_key)
            if self._cb_open_until > now:
                return RateLimitPermit(
                    granted=False,
                    wait_seconds=round(self._cb_open_until - now, 4),
                    reason="circuit_open",
                    bucket_key=bucket,
                )
            if self._global_pause_until > now:
                return RateLimitPermit(
                    granted=False,
                    wait_seconds=round(self._global_pause_until - now, 4),
                    reason="global_429_pause",
                    bucket_key=bucket,
                )
            b_pause = self._bucket_pause_until.get(bucket, 0.0)
            if b_pause > now:
                return RateLimitPermit(
                    granted=False,
                    wait_seconds=round(b_pause - now, 4),
                    reason="bucket_429_pause",
                    bucket_key=bucket,
                )
            if self._inflight >= self.max_inflight:
                return RateLimitPermit(
                    granted=False,
                    wait_seconds=0.05,
                    reason="max_inflight",
                    bucket_key=bucket,
                )

            ready_at = max(
                self._global_next_at,
                self._bucket_next_at.get(bucket, 0.0),
            )
            if ready_at > now:
                return RateLimitPermit(
                    granted=False,
                    wait_seconds=round(ready_at - now, 4),
                    reason="token_pacing",
                    bucket_key=bucket,
                )

            self._inflight += 1
            self._total_grants += 1
            self._global_next_at = now + (1.0 / self.global_rps)
            self._bucket_next_at[bucket] = now + (1.0 / self.bucket_rps)
            return RateLimitPermit(granted=True, wait_seconds=0.0, reason="ok", bucket_key=bucket)

    def release(self, route_key: str) -> None:
        with self._lock:
            self._inflight = max(0, self._inflight - 1)

    def observe_headers(self, route_key: str, headers: dict[str, str]) -> None:
        lowered = {k.lower(): v for k, v in headers.items()}
        now = time.monotonic()
        with self._lock:
            bucket_id = lowered.get("x-ratelimit-bucket")
            if bucket_id:
                self._route_to_bucket[route_key] = bucket_id
            bucket = self._route_to_bucket.get(route_key, route_key)

            remaining_raw = lowered.get("x-ratelimit-remaining")
            reset_after_raw = lowered.get("x-ratelimit-reset-after")
            if remaining_raw is not None and reset_after_raw is not None:
                try:
                    remaining = int(float(remaining_raw))
                    reset_after = float(reset_after_raw)
                except ValueError:
                    return
                if remaining <= 0 and reset_after > 0:
                    target = now + self._jitter(reset_after)
                    self._bucket_pause_until[bucket] = max(
                        self._bucket_pause_until.get(bucket, 0.0), target
                    )

    def observe_429(self, route_key: str, retry_after: float, is_global: bool = False) -> None:
        now = time.monotonic()
        delay = self._jitter(max(0.05, float(retry_after)))
        with self._lock:
            bucket = self._route_to_bucket.get(route_key, route_key)
            self._total_429 += 1
            self._consecutive_429 += 1
            until = now + delay
            if is_global:
                self._global_pause_until = max(self._global_pause_until, until)
            else:
                self._bucket_pause_until[bucket] = max(
                    self._bucket_pause_until.get(bucket, 0.0), until
                )
            if self._consecutive_429 >= self.cb_threshold:
                self._cb_open_until = max(
                    self._cb_open_until, now + self._jitter(self.cb_cooldown_s)
                )

    def observe_success(self, route_key: str) -> None:
        with self._lock:
            self._consecutive_429 = 0

    def stats(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            return {
                "inflight": self._inflight,
                "max_inflight": self.max_inflight,
                "global_rps": self.global_rps,
                "bucket_rps": self.bucket_rps,
                "total_grants": self._total_grants,
                "total_429": self._total_429,
                "consecutive_429": self._consecutive_429,
                "circuit_open": self._cb_open_until > now,
                "circuit_wait_s": round(max(0.0, self._cb_open_until - now), 3),
                "known_buckets": len(set(self._route_to_bucket.values())),
            }


class InProcessRateLimitAdapter:
    name = "inprocess"

    def __init__(self, core: RateLimitCore | None = None, **kwargs: Any) -> None:
        self.core = core or RateLimitCore(**kwargs)

    async def acquire(self, route_key: str) -> RateLimitPermit:
        return self.core.acquire(route_key)

    async def release(self, route_key: str) -> None:
        self.core.release(route_key)

    async def observe_headers(self, route_key: str, headers: dict[str, str]) -> None:
        self.core.observe_headers(route_key, headers)

    async def observe_429(
        self, route_key: str, retry_after: float, is_global: bool = False
    ) -> None:
        self.core.observe_429(route_key, retry_after, is_global=is_global)

    async def observe_success(self, route_key: str) -> None:
        self.core.observe_success(route_key)

    async def stats(self) -> dict[str, Any]:
        return self.core.stats()


async def acquire_with_wait(
    limiter: Any,
    route_key: str,
    *,
    max_wait_s: float = 30.0,
) -> None:
    """Block until the rate limiter grants a permit (or raise TimeoutError)."""
    deadline = time.monotonic() + max_wait_s
    while True:
        permit = await limiter.acquire(route_key)
        if permit.granted:
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(f"Rate limit wait exceeded {max_wait_s}s for {route_key} ({permit.reason})")
        await asyncio.sleep(min(max(0.01, permit.wait_seconds), remaining))
