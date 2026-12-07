"""The per-service drill-down: per-function and per-queue time series for one domain.

The properties worth pinning are the ones that make this affordable and correct:
the fan-out is one domain's functions (never the whole platform), the SEARCH
expansion is kept per-function rather than merged, and an unknown domain is a 404
rather than an empty page.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from infra.queue_discovery import QueueDiscovery
from services.health_service import HealthComposer, ObservabilityConfig

from shared_utilities.metrics_gateway import CloudWatchMetricsGateway

ACCOUNT_ARN = "arn:aws:sqs:us-east-1:123456789012"
TAG_MANAGED = "medialake:managed-queue"


def _config(**overrides) -> ObservabilityConfig:
    defaults = {
        "resource_prefix": "ml2",
        "environment": "dev",
        "region": "us-east-1",
        "rest_api_name": "ml2-dev-api",
        "domains": ("assets", "pipelines"),
    }
    return ObservabilityConfig(**{**defaults, **overrides})


def _queue(name: str, domain: str, role: str = "main") -> dict:
    return {
        "ResourceARN": f"{ACCOUNT_ARN}:{name}",
        "Tags": [
            {"Key": TAG_MANAGED, "Value": "true"},
            {"Key": "medialake:domain", "Value": domain},
            {"Key": "medialake:queue-role", "Value": role},
        ],
    }


class FakeTagging:
    def __init__(self, queues: list[dict] | None = None, functions: dict[str, str] | None = None):
        self._queues = queues or []
        self._functions = [
            {
                "ResourceARN": f"arn:aws:lambda:us-east-1:123456789012:function:{name}",
                "Tags": [{"Key": "medialake:domain", "Value": domain}],
            }
            for name, domain in (functions or {}).items()
        ]

    def get_resources(self, **kwargs):
        if "sqs" in kwargs.get("ResourceTypeFilters", []):
            return {"ResourceTagMappingList": self._queues, "PaginationToken": ""}
        return {"ResourceTagMappingList": self._functions, "PaginationToken": ""}


class FakeCloudWatch:
    """Emits results per (Id, Label).

    ``labeled`` maps a query Id to ``{label: [values]}``; ``plain`` maps a query Id
    to a single ``[values]`` series (label defaults to the Id). This is how the
    per-function SEARCH fan-out is modelled — CloudWatch returns one
    ``MetricDataResult`` per matching function, all sharing the query Id and carrying
    the function name as ``Label``.
    """

    def __init__(
        self,
        *,
        labeled: dict[str, dict[str, list[float]]] | None = None,
        plain: dict[str, list[float]] | None = None,
        period_lag: int = 0,
    ):
        self._labeled = labeled or {}
        self._plain = plain or {}
        self._lag = period_lag
        self.calls: list[dict] = []

    def get_metric_data(self, **kwargs):
        self.calls.append(kwargs)
        first = kwargs["MetricDataQueries"][0]
        period = first.get("Period") or first.get("MetricStat", {}).get("Period", 60)
        aligned = int(kwargs["EndTime"].timestamp()) // period * period
        base = datetime.fromtimestamp(aligned, tz=UTC) - timedelta(seconds=self._lag)

        def stamps(n: int):
            return [base - timedelta(seconds=period * i) for i in range(n - 1, -1, -1)]

        results = []
        for query in kwargs["MetricDataQueries"]:
            qid = query["Id"]
            if qid in self._labeled:
                for label, values in self._labeled[qid].items():
                    results.append(
                        {
                            "Id": qid,
                            "Label": label,
                            "Timestamps": stamps(len(values)),
                            "Values": list(values),
                        }
                    )
            elif qid in self._plain:
                values = self._plain[qid]
                results.append(
                    {"Id": qid, "Timestamps": stamps(len(values)), "Values": list(values)}
                )
            else:
                results.append({"Id": qid, "Timestamps": [], "Values": []})
        return {"MetricDataResults": results}


@pytest.fixture(autouse=True)
def _clear_caches():
    QueueDiscovery.clear_cache()
    CloudWatchMetricsGateway.clear_cache()
    HealthComposer.clear_cache()
    yield
    QueueDiscovery.clear_cache()
    CloudWatchMetricsGateway.clear_cache()
    HealthComposer.clear_cache()


def _composer(
    *,
    cloudwatch: FakeCloudWatch,
    queues: list[dict] | None = None,
    config: ObservabilityConfig | None = None,
    functions: dict[str, str] | None = None,
) -> HealthComposer:
    return HealthComposer(
        config=config or _config(),
        metrics_gateway=CloudWatchMetricsGateway(cloudwatch_client=cloudwatch),
        discovery=QueueDiscovery(tagging_client=FakeTagging(queues, functions)),
    )


class TestUnknownDomain:
    def test_a_domain_that_is_neither_configured_nor_owns_a_queue_is_none(self):
        composer = _composer(cloudwatch=FakeCloudWatch())
        assert composer.service_detail("nonexistent", "1h") is None

    def test_a_configured_domain_composes_even_with_no_queues(self):
        composer = _composer(cloudwatch=FakeCloudWatch())
        payload = composer.service_detail("assets", "1h")
        assert payload is not None
        assert payload["domain"] == "assets"
        assert payload["queues"] == []


class TestPerFunctionFanOut:
    def test_each_function_becomes_its_own_entry_with_all_metric_series(self):
        # The invocations SEARCH fans out to two functions; the composer must keep
        # them apart rather than merge them under the shared query Id.
        cloudwatch = FakeCloudWatch(
            labeled={
                "assets_fn_invocations": {
                    "ml2-dev-assets-api": [10.0, 12.0],
                    "ml2-dev-assets-worker": [3.0, 4.0],
                },
                "assets_fn_errors": {"ml2-dev-assets-worker": [0.0, 1.0]},
            }
        )
        payload = _composer(cloudwatch=cloudwatch).service_detail("assets", "1h")
        assert payload is not None

        functions = {entry["function"]: entry for entry in payload["functions"]}
        assert set(functions) == {"ml2-dev-assets-api", "ml2-dev-assets-worker"}

        # Busiest first: the api function has more invocations, so it leads.
        assert payload["functions"][0]["function"] == "ml2-dev-assets-api"

        # Every function carries the full metric set, even the one that only errored.
        worker_metrics = {s["metric"] for s in functions["ml2-dev-assets-worker"]["series"]}
        assert worker_metrics == {
            "invocations",
            "errors",
            "throttles",
            "durationP95",
            "concurrency",
        }

    def test_it_stays_within_two_bounded_get_metric_data_calls(self):
        """Functions and queues are two calls — one labeled SEARCH fan-out for the
        five per-function series, one MetricStat batch for the queues. Both are
        bounded to a single domain, which is the whole reason this is a separate
        endpoint from the platform sweep: it never fans every domain's functions
        out on a page load."""
        cloudwatch = FakeCloudWatch(
            labeled={"assets_fn_invocations": {"ml2-dev-assets-api": [1.0]}}
        )
        _composer(
            cloudwatch=cloudwatch,
            queues=[_queue("ml2-dev-assets-q", "assets")],
        ).service_detail("assets", "1h")
        # One call for the function SEARCH expressions, one for the queue metrics.
        assert len(cloudwatch.calls) == 2

    def test_a_domain_with_no_queues_makes_only_the_function_call(self):
        cloudwatch = FakeCloudWatch(
            labeled={"assets_fn_invocations": {"ml2-dev-assets-api": [1.0]}}
        )
        _composer(cloudwatch=cloudwatch).service_detail("assets", "1h")
        assert len(cloudwatch.calls) == 1


class TestPerQueueTimeSeries:
    def test_each_queue_gets_depth_and_oldest_age_series(self):
        cloudwatch = FakeCloudWatch(
            plain={"sq0_depth": [5.0, 7.0], "sq0_age": [30.0, 60.0]},
        )
        payload = _composer(
            cloudwatch=cloudwatch,
            queues=[_queue("ml2-dev-assets-main", "assets")],
        ).service_detail("assets", "1h")
        assert payload is not None

        assert len(payload["queues"]) == 1
        queue = payload["queues"][0]
        assert queue["name"] == "ml2-dev-assets-main"
        metrics = {s["metric"] for s in queue["series"]}
        assert metrics == {"depth", "oldestAge"}
        depth = next(s for s in queue["series"] if s["metric"] == "depth")
        assert [dp["v"] for dp in depth["datapoints"]] == [5.0, 7.0]

    def test_it_does_not_request_the_inflight_metric_it_never_renders(self):
        """GetMetricData is billed per metric requested, and this view charts only
        depth and age — so asking for in-flight would pay for a series nothing reads,
        once per queue on every service page load."""
        cloudwatch = FakeCloudWatch(plain={"sq0_depth": [1.0]})
        _composer(
            cloudwatch=cloudwatch,
            queues=[_queue("ml2-dev-assets-main", "assets")],
        ).service_detail("assets", "1h")

        requested = {
            query["Id"] for call in cloudwatch.calls for query in call["MetricDataQueries"]
        }
        assert "sq0_depth" in requested
        assert "sq0_age" in requested
        assert not any(qid.endswith("_inflight") for qid in requested)


class TestTaggedFunctions:
    """The drill-down lists the same tag-attributed functions the row counted."""

    def test_each_tagged_function_is_read_by_name_and_mapped_back(self):
        cloudwatch = FakeCloudWatch(
            plain={
                # sorted: applyembeddedmetadatafn (f0), assets-api (f1)
                "assets_f0_fn_invocations": [9.0],
                "assets_f0_fn_errors": [2.0],
                "assets_f1_fn_invocations": [5.0],
            }
        )
        payload = _composer(
            cloudwatch=cloudwatch,
            functions={
                "ml2-dev-assets-api": "assets",
                "ml2-dev-applyembeddedmetadatafn": "assets",
                "ml2-dev-pipelines-api": "pipelines",
            },
        ).service_detail("assets", "1h")

        names = [entry["function"] for entry in payload["functions"]]
        assert names == ["ml2-dev-applyembeddedmetadatafn", "ml2-dev-assets-api"]
        worker = payload["functions"][0]
        errors = next(s for s in worker["series"] if s["metric"] == "errors")
        assert [dp["v"] for dp in errors["datapoints"]] == [2.0]

        requested = [q for call in cloudwatch.calls for q in call["MetricDataQueries"]]
        assert not any("SEARCH(" in q.get("Expression", "") for q in requested)
        assert "ml2-dev-pipelines-api" not in str(requested)

    def test_an_idle_tagged_function_is_not_listed(self):
        payload = _composer(
            cloudwatch=FakeCloudWatch(), functions={"ml2-dev-assets-api": "assets"}
        ).service_detail("assets", "1h")
        assert payload["functions"] == []

    def test_a_tag_only_domain_has_a_detail_page(self):
        payload = _composer(
            cloudwatch=FakeCloudWatch(), functions={"ml2-dev-custom-authorizer": "auth"}
        ).service_detail("auth", "1h")
        assert payload is not None


class TestQueuePairing:
    def test_each_queue_carries_its_replay_target(self):
        """The drill-down pairs a dead-letter queue with the queue it serves."""
        main = _queue("ml2-dev-assets-index", "assets")
        dlq = _queue("ml2-dev-assets-index-dlq", "assets", role="dlq")
        dlq["Tags"].append({"Key": "medialake:replay-target", "Value": "ml2-dev-assets-index"})
        payload = _composer(cloudwatch=FakeCloudWatch(), queues=[main, dlq]).service_detail(
            "assets", "1h"
        )
        by_name = {q["name"]: q for q in payload["queues"]}
        assert by_name["ml2-dev-assets-index-dlq"]["replayTarget"] == "ml2-dev-assets-index"
        assert by_name["ml2-dev-assets-index"]["replayTarget"] == ""
