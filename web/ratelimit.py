"""Per-IP sliding-window rate limiter.

In-memory (deque per IP + bucket) — adequate for a single-uvicorn-worker
deployment.  If we ever scale to multiple workers, swap the backend for Redis.

Used to shield endpoints that accept a base_url + api_key from being abused as
key-scanning oracles and to cap expensive detection submissions.
"""

from __future__ import annotations

import time
from collections import deque

# {key: deque of monotonic timestamps}; default bucket key is the bare IP
_HITS: dict[str, deque[float]] = {}


def check_rate(
    ip: str,
    *,
    limit: int,
    window_s: float,
    bucket: str = "default",
) -> tuple[bool, float]:
    """Return ``(allowed, retry_after_seconds)`` for one hit on this IP.

    Sliding-window: counts hits in the trailing ``window_s`` seconds. If the
    count is at or above ``limit``, the call is denied and ``retry_after``
    tells the caller how many seconds until the oldest in-window hit expires.

    A `True` return implicitly records the hit.
    """
    now = time.monotonic()
    key = ip if bucket == "default" else f"{bucket}:{ip}"
    bucket_q = _HITS.setdefault(key, deque())
    cutoff = now - window_s
    while bucket_q and bucket_q[0] < cutoff:
        bucket_q.popleft()
    if len(bucket_q) >= limit:
        retry = bucket_q[0] + window_s - now
        return False, max(retry, 0.1)
    bucket_q.append(now)
    # Opportunistic shrink: avoid unbounded memory if many one-off IPs hit
    # us. Cap each bucket at ``limit + 5`` recent entries.
    if len(bucket_q) > limit + 5:
        for _ in range(len(bucket_q) - (limit + 5)):
            bucket_q.popleft()
    return True, 0.0


def reset() -> None:
    """Test helper — wipe all buckets."""
    _HITS.clear()
