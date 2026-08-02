"""Bounded in-process metrics with route templates and no household/user labels."""

from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class MetricBucket:
    count: int = 0
    total_ms: float = 0
    max_ms: float = 0


class MetricsRegistry:
    def __init__(self, max_buckets: int = 500) -> None:
        self.max_buckets = max_buckets
        self.buckets: dict[tuple[str, str, str], MetricBucket] = {}
        self.overflow_count = 0

    def record(
        self, method: str, route_template: str, status_code: int, duration_ms: float
    ) -> None:
        safe_route = route_template if route_template.startswith("/") else "__unmatched__"
        key = (method.upper()[:10], safe_route[:200], f"{status_code // 100}xx")
        bucket = self.buckets.get(key)
        if bucket is None:
            if len(self.buckets) >= self.max_buckets:
                self.overflow_count += 1
                return
            bucket = MetricBucket()
            self.buckets[key] = bucket
        bucket.count += 1
        bucket.total_ms += max(0, duration_ms)
        bucket.max_ms = max(bucket.max_ms, duration_ms)

    def snapshot(self) -> dict[str, Any]:
        return {
            "scope": "process_local",
            "labels_excluded": [
                "household_id",
                "user_id",
                "session_id",
                "request_text",
                "device_name",
            ],
            "overflow_count": self.overflow_count,
            "http": [
                {
                    "method": method,
                    "route": route,
                    "status_class": status_class,
                    "count": bucket.count,
                    "average_ms": round(bucket.total_ms / bucket.count, 3),
                    "max_ms": round(bucket.max_ms, 3),
                }
                for (method, route, status_class), bucket in sorted(self.buckets.items())
            ],
        }
