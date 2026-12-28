"""Pure async helper for waiting on any RateLimitAdapter permit."""

from __future__ import annotations

import asyncio
import time

from ody_core.ports import RateLimitAdapter


async def acquire_with_wait(
    limiter: RateLimitAdapter,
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
            raise TimeoutError(
                f"Rate limit wait exceeded {max_wait_s}s for {route_key} ({permit.reason})"
            )
        await asyncio.sleep(min(max(0.01, permit.wait_seconds), remaining))
