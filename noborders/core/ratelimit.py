"""Bounded sliding-window rate limiter for NoBorders Hub and Relay endpoints."""

from __future__ import annotations

import math
import threading
import time
from collections import OrderedDict, deque
from typing import Optional


class SlidingWindowRateLimiter:
    """Thread-safe bounded sliding-window rate limiter with optional global cap.

    Tracks per-key request timestamps in an LRU-ordered dictionary capped at
    `max_keys` entries, evicting stale and oldest keys so memory stays bounded.
    Optionally enforces a concurrent `global_max_requests` ceiling over the same
    `window_seconds` without consuming global quota on per-key rejections (or vice versa).
    """

    def __init__(
        self,
        max_requests: int,
        window_seconds: float,
        max_keys: int = 4096,
        *,
        global_max_requests: Optional[int] = None,
    ) -> None:
        if window_seconds <= 0:
            raise ValueError("window_seconds must be > 0")
        if max_keys < 1:
            raise ValueError("max_keys must be >= 1")
        self.max_requests = int(max_requests)
        self.window_seconds = float(window_seconds)
        self.max_keys = int(max_keys)
        self.global_max_requests = (
            int(global_max_requests) if global_max_requests is not None else None
        )
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()
        self._global_bucket: deque[float] = deque()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._buckets)

    @property
    def active_keys(self) -> int:
        with self._lock:
            return len(self._buckets)

    def _prune_deque(self, dq: deque[float], cutoff: float) -> None:
        while dq and dq[0] <= cutoff:
            dq.popleft()

    def _evict_if_needed(self, cutoff: float) -> None:
        # Prune only expired / empty buckets. Never evict active non-expired keys
        # to make room for new flood keys; when still at capacity, new keys are
        # rejected by allow() instead.
        stale_keys = [
            k
            for k, dq in self._buckets.items()
            if not dq or dq[-1] <= cutoff
        ]
        for k in stale_keys:
            del self._buckets[k]

    def allow(self, key: str, *, now: Optional[float] = None) -> tuple[bool, int]:
        """Record a request for `key` if allowed.

        Returns `(allowed, retry_after_seconds)`.
        """
        norm_key = str(key or "unknown")
        current = time.monotonic() if now is None else float(now)
        cutoff = current - self.window_seconds

        with self._lock:
            if self.max_requests <= 0:
                return False, max(1, math.ceil(self.window_seconds))
            if self.global_max_requests is not None and self.global_max_requests <= 0:
                return False, max(1, math.ceil(self.window_seconds))

            retry_key = 0
            dq = self._buckets.get(norm_key)
            if dq is not None:
                self._prune_deque(dq, cutoff)
                self._buckets.move_to_end(norm_key)
                if len(dq) >= self.max_requests:
                    retry_key = max(1, math.ceil(dq[0] + self.window_seconds - current))

            retry_global = 0
            if self.global_max_requests is not None:
                self._prune_deque(self._global_bucket, cutoff)
                if len(self._global_bucket) >= self.global_max_requests:
                    retry_global = max(
                        1,
                        math.ceil(self._global_bucket[0] + self.window_seconds - current),
                    )

            if retry_key or retry_global:
                return False, max(retry_key, retry_global)

            if dq is None:
                self._evict_if_needed(cutoff)
                if len(self._buckets) >= self.max_keys:
                    # At capacity with only active keys; refuse new flood keys
                    # instead of evicting legitimate active entries.
                    return False, max(1, math.ceil(self.window_seconds))
                dq = deque()
                self._buckets[norm_key] = dq
            dq.append(current)
            if self.global_max_requests is not None:
                self._global_bucket.append(current)
            return True, 0

    def reset(self, key: Optional[str] = None) -> None:
        """Clear rate-limit state for one key or all keys."""
        with self._lock:
            if key is None:
                self._buckets.clear()
                self._global_bucket.clear()
            else:
                self._buckets.pop(str(key), None)
