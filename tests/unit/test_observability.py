from household_agent.observability.metrics import MetricsRegistry


def test_metrics_are_bounded_and_contain_only_route_templates() -> None:
    metrics = MetricsRegistry(max_buckets=1)
    metrics.record("get", "/api/v1/users/{user_id}", 200, 12.5)
    metrics.record("get", "/api/v1/users/{user_id}", 204, 7.5)
    metrics.record("post", "/another/{private_id}", 500, 2)
    snapshot = metrics.snapshot()
    assert snapshot["overflow_count"] == 1
    assert snapshot["http"] == [
        {
            "method": "GET",
            "route": "/api/v1/users/{user_id}",
            "status_class": "2xx",
            "count": 2,
            "average_ms": 10.0,
            "max_ms": 12.5,
        }
    ]
    assert "household_id" in snapshot["labels_excluded"]
