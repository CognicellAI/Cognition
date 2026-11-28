"""Bounded token buckets for expensive runtime operations."""

from __future__ import annotations

import asyncio
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from server.app.exceptions import RateLimitError
from server.app.storage.common import effective_scope_key


@dataclass(frozen=True)
class RateLimitConfig:
    requests_per_minute: int = 60
    burst_size: int = 10
    window_seconds: int = 60
    max_buckets: int = 4096

    def __post_init__(self) -> None:
        if min(self.requests_per_minute, self.burst_size, self.window_seconds, self.max_buckets) < 1:
            raise ValueError("Rate limit settings must be positive")


class TokenBucket:
    def __init__(self, rate: float, capacity: int):
        self.rate = rate
        self.capacity = capacity
        self.tokens = float(capacity)
        self.last_update = time.monotonic()

    async def acquire(self) -> bool:
        now = time.monotonic()
        self.tokens = min(self.capacity, self.tokens + (now - self.last_update) * self.rate)
        self.last_update = now
        if self.tokens < 1:
            return False
        self.tokens -= 1
        return True

    async def wait_time(self) -> float:
        return max(0.0, (1 - self.tokens) / self.rate)

    def replenished_at(self) -> float:
        return self.last_update + (self.capacity - self.tokens) / self.rate


SharedDebit = Callable[[str, RateLimitConfig], Awaitable[float]]


class RateLimiter:
    def __init__(self, config: RateLimitConfig | None = None, shared_debit: SharedDebit | None = None):
        self.config = config or RateLimitConfig()
        self.buckets: dict[str, TokenBucket] = {}
        self._cleanup_task: asyncio.Task | None = None
        self._shared_debit = shared_debit

    async def start(self) -> None:
        if self._shared_debit is None and self._cleanup_task is None:
            self._cleanup_task = asyncio.create_task(self._cleanup_loop())

    async def stop(self) -> None:
        if self._cleanup_task is not None:
            self._cleanup_task.cancel()
            await asyncio.gather(self._cleanup_task, return_exceptions=True)
            self._cleanup_task = None

    async def check_rate_limit(self, key: str) -> None:
        if self._shared_debit is None:
            wait = await self._local_debit(key)
        else:
            wait = await self._shared_debit(key, self.config)
        if wait > 0:
            raise RateLimitError("runtime requests", self.config.requests_per_minute, self.config.window_seconds,
                                 retry_after=max(1, math.ceil(wait)))

    async def _local_debit(self, key: str) -> float:
        bucket = self.buckets.get(key)
        if bucket is None:
            if len(self.buckets) >= self.config.max_buckets:
                # Reclaim only fully replenished identities. Rejected requests
                # never displace a depleted caller or allocate another bucket.
                now = time.monotonic()
                earliest = min(self.buckets, key=lambda k: self.buckets[k].replenished_at())
                wait = self.buckets[earliest].replenished_at() - now
                if wait > 0:
                    return wait
                del self.buckets[earliest]
            bucket = TokenBucket(self.config.requests_per_minute / 60, self.config.burst_size)
            self.buckets[key] = bucket
        if await bucket.acquire():
            return 0
        return await bucket.wait_time()

    async def _cleanup_loop(self) -> None:
        while True:
            await asyncio.sleep(300)
            now = time.monotonic()
            self.buckets = {key: bucket for key, bucket in self.buckets.items() if bucket.replenished_at() > now}


def budget_key(scope: dict[str, str]) -> str:
    """Unscoped deployments share one budget. Trusted scope partitions scoped deployments."""
    return effective_scope_key(scope)


_rate_limiter: RateLimiter | None = None


def get_rate_limiter(config: RateLimitConfig | None = None, shared_debit: SharedDebit | None = None) -> RateLimiter:
    global _rate_limiter
    if _rate_limiter is None or config is not None:
        _rate_limiter = RateLimiter(config, shared_debit)
    return _rate_limiter
