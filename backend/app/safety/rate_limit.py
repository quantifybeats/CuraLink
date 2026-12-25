"""A small brake on the AI routes. Kept in memory, so each serverless instance counts
its own: enough to stop a stuck button, not a determined abuser."""
import os
import time
from collections import defaultdict, deque

_hits = defaultdict(deque)


def reset() -> None:
    _hits.clear()


def allow(key: str) -> bool:
    limit = int(os.getenv("AI_REQUESTS_PER_MINUTE", "30"))
    if limit <= 0:
        return True
    now = time.monotonic()
    recent = _hits[key]
    while recent and now - recent[0] > 60:
        recent.popleft()
    if len(recent) >= limit:
        return False
    recent.append(now)
    return True
