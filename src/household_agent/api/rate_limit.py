"""Bounded in-process request rate limiting."""

import time
from collections import OrderedDict, deque


class RateLimiter:
    def __init__(self, limit: int, max_buckets: int) -> None:
        self.limit = limit
        self.max_buckets = max_buckets
        self.requests: OrderedDict[str, deque[float]] = OrderedDict()

    def check(self, key: str) -> bool:
        now = time.monotonic()
        bucket = self.requests.get(key)
        if bucket is None:
            if len(self.requests) >= self.max_buckets:
                self.requests.popitem(last=False)
            bucket = deque()
            self.requests[key] = bucket
        else:
            self.requests.move_to_end(key)
        while bucket and bucket[0] < now - 60:
            bucket.popleft()
        if len(bucket) >= self.limit:
            return False
        bucket.append(now)
        return True
