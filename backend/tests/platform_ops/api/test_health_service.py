"""The on-demand health composer.

The properties worth pinning are the ones that make this affordable and honest:
one batched CloudWatch call regardless of scale, a query count that stays inside
the hard AWS cap, per-domain aggregation that does not invent arithmetic, and
degradation that never turns a missing signal into a green one.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from infra.function_discovery import FunctionDiscovery
from infra.queue_discovery import QueueDiscovery
from services.health_service import (
    MAX_PENDING_SCAN_PER_DOMAIN,
    PLATFORM_ROW_ID,
    HealthComposer,
    ObservabilityConfig,
)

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


def _fn(name: str, domain: str) -> dict:
    return {
        "ResourceARN": f"arn:aws:lambda:us-east-1:123456789012:function:{name}",
        "Tags": [{"Key": "medialake:domain", "Value": domain}],
    }


def _alarm(name: str, domain: str) -> dict:
    return {
        "ResourceARN": f"arn:aws:cloudwatch:us-east-1:123456789012:alarm:{name}",
        "Tags": [{"Key": "medialake:domain", "Value": domain}],
    }


class FakeTagging:
    """Serves queues to queue discovery and tagged functions/alarms to function
    discovery, the way the real API filters by ``ResourceTypeFilters``."""

    def __init__(
        self,
        queues: list[dict] | None = None,
        tagged: list[dict] | None = None,
        error: Exception | None = None,
    ):
        self._queues = queues or []
        self._tagged = tagged or []
        self._error = error
        self.calls: list[dict] = []

    def get_resources(self, **kwargs):
        self.calls.append(kwargs)
        if "sqs" in kwargs.get("ResourceTypeFilters", []):
            return {"ResourceTagMappingList": self._queues, "PaginationToken": ""}
        if self._error is not None:
            raise self._error
        return {"ResourceTagMappingList": self._tagged, "PaginationToken": ""}


class FakeCloudWatch:
    """Places datapoints on whatever axis the composer asked for."""

    def __init__(self, values: dict[str, list[float]] | None = None, lag_seconds: int = 300):
        self._values = values or {}
        self._lag = lag_seconds
        self.calls: list[dict] = []

    def get_metric_data(self, **kwargs):
        self.calls.append(kwargs)
        first = kwargs["MetricDataQueries"][0]
        period = first.get("Period") or first.get("MetricStat", {}).get("Period", 60)
        aligned = int(kwargs["EndTime"].timestamp()) // period * period
        base = datetime.fromtimestamp(aligned, tz=UTC) - timedelta(seconds=self._lag)

        results = []
        for query in kwargs["MetricDataQueries"]:
            series = self._values.get(query["Id"])
            if not series:
                results.append({"Id": query["Id"], "Timestamps": [], "Values": []})
                continue
            stamps = [base - timedelta(seconds=period * i) for i in range(len(series) - 1, -1, -1)]
            results.append({"Id": query["Id"], "Timestamps": stamps, "Values": list(series)})
        return {"MetricDataResults": results}


class FakeRepository:
    """Mirrors the real repository's scoping, which is the property under test.

    ``collect`` filters by the ``domain`` kwarg exactly as ``list_by_domain`` does. A
    fake that ignored the scope and returned everything is what let the original
    pending-counts bug pass: the real query keyed on the ``PLATFORM`` partition and
    counted almost nothing, while the fake handed back all items regardless.
    """

    def __init__(self, items: list[dict] | None = None, error: Exception | None = None):
        self._items = items or []
        self._error = error
        self.calls: list[dict] = []

    def collect(self, **kwargs):
        if self._error is not None:
            raise self._error
        self.calls.append(kwargs)
        domain = kwargs.get("domain")
        items = [i for i in self._items if domain is None or i.get("domain") == domain]
        return items[: kwargs["cap"]]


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
    config: ObservabilityConfig | None = None,
    cloudwatch: FakeCloudWatch | None = None,
    queues: list[dict] | None = None,
    repository: FakeRepository | None = None,
    tagged: list[dict] | None = None,
    tagging_error: Exception | None = None,
) -> HealthComposer:
    return HealthComposer(
        config=config or _config(),
        metrics_gateway=CloudWatchMetricsGateway(cloudwatch_client=cloudwatch or FakeCloudWatch()),
        discovery=QueueDiscovery(
            tagging_client=FakeTagging(queues, tagged=tagged, error=tagging_error)
        ),
        dlq_repository=repository,
    )


class TestConfig:
    def test_the_name_prefix_scopes_to_one_deployment(self):
        assert _config().name_prefix == "ml2-dev-"

    def test_an_incomplete_config_yields_no_prefix_rather_than_a_broken_one(self):
        """`"-dev-"` would match nothing and silently empty the queue table; an empty
        prefix at least means "do not filter"."""
        assert _config(resource_prefix="").name_prefix == ""

    def test_the_lambda_prefix_matches_the_deployed_naming(self):
        """Functions are named `{prefix}-{env}-{name}` with the domain leading the
        name (`<prefix>-dev-assets-api`). The previous `{prefix}-{env}-lambda-{domain}`
        described a convention no deployed function follows, so every domain's
        metric search matched nothing and the whole timeline rendered unknown."""
        assert _config().lambda_prefix("assets") == "ml2-dev-assets"

    def test_domains_come_from_the_environment(self, monkeypatch):
        """Not a list in the backend: DOMAIN_LAYER_NAMES is the single source of
        truth, and a second copy would drift the first time a domain was added."""
        monkeypatch.setenv("OBSERVABILITY_DOMAINS", "b, a ,,a")
        monkeypatch.setenv("RESOURCE_PREFIX", "ml2")
        monkeypatch.setenv("ENVIRONMENT", "dev")
        assert ObservabilityConfig.from_env().domains == ("a", "b")

    def test_excluded_domains_come_from_the_environment(self, monkeypatch):
        monkeypatch.setenv("OBSERVABILITY_EXCLUDED_DOMAINS", " build , ,plumbing")
        assert ObservabilityConfig.from_env().excluded_domains == ("build", "plumbing")

    def test_build_is_excluded_by_default(self, monkeypatch):
        monkeypatch.delenv("OBSERVABILITY_EXCLUDED_DOMAINS", raising=False)
        assert ObservabilityConfig.from_env().excluded_domains == ("build",)

    def test_the_config_is_hashable(self):
        assert hash(_config()) == hash(_config())


class TestOneBatchedCall:
    def test_the_whole_window_is_one_get_metric_data(self):
        """SEARCH expressions are what keep the call count independent of how many
        *functions* exist — and what stops a new Lambda needing a code change to be
        counted. The call count does grow with domains, in steps of the 100-SEARCH
        cap; below it, one window is one request."""
        cloudwatch = FakeCloudWatch()
        _composer(cloudwatch=cloudwatch).compose("1h")
        assert len(cloudwatch.calls) == 1

    def test_the_query_and_search_counts_stay_inside_the_aws_caps(self):
        """450 queries and 100 SEARCH functions per call are hard AWS limits;
        discovering either at runtime means a blank page. The SEARCH cap is the one
        a real sweep hits first — 23 domains x 5 SEARCH each is 115, CloudWatch
        rejects the oversized call *whole*, and every domain rendered "unknown" on a
        live deployment while the suite was green. The sweep must therefore split."""
        # Tagged with a configured domain so the union does not add a 24th and
        # change the arithmetic this test is pinning.
        many_queues = [_queue(f"ml2-dev-q{i}", "d0") for i in range(60)]
        config = _config(domains=tuple(f"d{i}" for i in range(23)))
        composer = _composer(config=config, queues=many_queues)
        cloudwatch = FakeCloudWatch()
        composer._metrics = CloudWatchMetricsGateway(cloudwatch_client=cloudwatch)

        composer.compose("24h")

        assert len(cloudwatch.calls) > 1, "115 SEARCH functions cannot travel in one call"
        for call in cloudwatch.calls:
            queries = call["MetricDataQueries"]
            assert len(queries) <= CloudWatchMetricsGateway.MAX_QUERIES_PER_CALL
            searches = sum(str(q.get("Expression", "")).count("SEARCH(") for q in queries)
            assert searches <= CloudWatchMetricsGateway.MAX_SEARCH_PER_CALL

        submitted = sum(len(call["MetricDataQueries"]) for call in cloudwatch.calls)
        # Five per domain: four AWS/Lambda searches plus the reported health gauge.
        assert submitted == 23 * 5 + 60 * 3 + 4

    def test_a_second_compose_is_served_from_cache(self):
        cloudwatch = FakeCloudWatch()
        composer = _composer(cloudwatch=cloudwatch)
        composer.compose("1h")
        composer.compose("1h")
        assert len(cloudwatch.calls) == 1

    def test_the_panels_of_one_page_share_one_composition(self):
        """One page load asks for the timeline, the summary and the metrics over
        the same window. The gateway cache already made the CloudWatch half of a
        repeat cheap, but the pending-count DynamoDB fan-out and the scoring pass
        ran again for each panel — three derivations of an identical answer."""
        repository = FakeRepository([{"domain": "assets", "status": "pending"}])
        composer = _composer(repository=repository)
        first = composer.compose("1h")
        second = composer.compose("1h")
        assert second is first
        # The pending-count fan-out ran once, not once per panel.
        assert len(repository.calls) == len(_config().domains)

    def test_different_windows_compose_separately(self):
        composer = _composer()
        assert composer.compose("1h") is not composer.compose("6h")

    def test_clear_cache_forces_a_fresh_composition(self):
        composer = _composer()
        first = composer.compose("1h")
        HealthComposer.clear_cache()
        assert composer.compose("1h") is not first


class TestDomainList:
    def test_it_is_the_union_of_configured_and_discovered(self):
        """Configured-only would hide a queue whose domain tag does not match the
        layer list — a real misconfiguration worth seeing. Discovered-only would hide
        every domain that owns no queue, which is most of them."""
        composer = _composer(queues=[_queue("ml2-dev-x", "surprise")])
        composed = composer.compose("1h")
        assert {row.id for row in composed.rows} == {"assets", "pipelines", "surprise"}

    def test_rows_are_sorted_for_a_stable_timeline(self):
        composed = _composer().compose("1h")
        assert [row.id for row in composed.rows] == ["assets", "pipelines"]


class TestScoring:
    def test_errors_produce_an_error_band_with_a_reason(self):
        cloudwatch = FakeCloudWatch({"assets_invocations": [100.0], "assets_errors": [80.0]})
        composed = _composer(cloudwatch=cloudwatch).compose("1h")
        row = composed.row("assets")
        assert row is not None
        assert row.current.value == "error"
        # 80 errors is both a high rate and above the alarm-level count.
        assert [issue["type"] for issue in row.issues] == ["error_rate", "error_count"]

    def test_a_busy_domain_with_alarm_level_errors_is_red_on_timeline_and_card(self):
        """The reported symptom: 6 errors in 1000 invocations fires the function's
        alarm but is a 0.6% rate. The row, the summary card and the rollup all go red."""
        cloudwatch = FakeCloudWatch({"assets_invocations": [1000.0], "assets_errors": [6.0]})
        composer = _composer(cloudwatch=cloudwatch)
        composed = composer.compose("24h")

        assert composed.row("assets").current.value == "error"
        assert composed.platform.current.value == "error"
        card = next(
            s for s in composer.current_payload(composed)["subjects"] if s["id"] == "assets"
        )
        assert card["band"] == "error"
        assert any(issue["type"] == "error_count" for issue in card["issues"])

    def test_the_count_threshold_follows_the_window_bucket(self):
        """7d buckets are an hour wide; six errors in an hour is a warning, not red."""
        cloudwatch = FakeCloudWatch(
            {"assets_invocations": [1000.0], "assets_errors": [6.0]}, lag_seconds=3600
        )
        composed = _composer(cloudwatch=cloudwatch).compose("7d")
        assert composed.row("assets").current.value == "degraded"

    def test_a_domain_with_no_metrics_is_unknown(self):
        composed = _composer().compose("1h")
        assert composed.row("assets").current.value == "unknown"

    def test_the_platform_row_leads_the_payload(self):
        composed = _composer().compose("1h")
        payload = _composer().timeline_payload(composed)
        assert payload["rows"][0]["id"] == PLATFORM_ROW_ID

    def test_the_summary_and_the_timeline_agree(self):
        """They are two projections of one composition precisely so they cannot
        disagree during an incident, which is the only time both are on screen."""
        cloudwatch = FakeCloudWatch({"assets_invocations": [10.0], "assets_errors": [10.0]})
        composer = _composer(cloudwatch=cloudwatch)
        composed = composer.compose("1h")

        timeline = composer.timeline_payload(composed)
        current = composer.current_payload(composed)

        assert current["band"] == timeline["rows"][0]["current"]


class TestQueueAggregation:
    def test_depths_are_summed_and_ages_are_maxed(self):
        """Summing "oldest message age" across a domain's queues would be meaningless
        arithmetic; the worst queue is what determines whether it is behind."""
        queues = [_queue("ml2-dev-a", "assets"), _queue("ml2-dev-b", "assets")]
        cloudwatch = FakeCloudWatch(
            {
                "assets_invocations": [1.0],
                "q0_depth": [5.0],
                "q1_depth": [7.0],
                "q0_age": [10.0],
                "q1_age": [900.0],
            }
        )
        composer = _composer(cloudwatch=cloudwatch, queues=queues)
        composed = composer.compose("1h")
        series = composer._series_for(
            "assets", composed.inventory, composed.functions, composed.results
        )

        assert max(series.queue_depth.values()) == 12.0
        assert max(series.oldest_age_seconds.values()) == 900.0

    def test_a_dead_letter_queues_depth_is_kept_separate(self):
        queues = [_queue("ml2-dev-a", "assets"), _queue("ml2-dev-a-dlq", "assets", role="dlq")]
        cloudwatch = FakeCloudWatch(
            {"assets_invocations": [1.0], "q0_depth": [3.0], "q1_depth": [9.0]}
        )
        composer = _composer(cloudwatch=cloudwatch, queues=queues)
        composed = composer.compose("1h")
        series = composer._series_for(
            "assets", composed.inventory, composed.functions, composed.results
        )

        assert max(series.queue_depth.values()) == 3.0
        assert max(series.dlq_depth.values()) == 9.0

    def test_a_dlq_backlog_degrades_the_domain(self):
        queues = [_queue("ml2-dev-a-dlq", "assets", role="dlq")]
        cloudwatch = FakeCloudWatch({"assets_invocations": [1.0], "q0_depth": [4.0]})
        composed = _composer(cloudwatch=cloudwatch, queues=queues).compose("1h")
        assert any(issue["type"] == "dlq_backlog" for issue in composed.row("assets").issues)


class TestPendingCounts:
    def test_counts_are_grouped_by_domain(self):
        repository = FakeRepository(
            [{"domain": "assets"}, {"domain": "assets"}, {"domain": "pipelines"}]
        )
        composed = _composer(repository=repository).compose("1h")
        assert composed.pending_by_domain == {"assets": 2, "pipelines": 1}

    def test_a_domain_outside_the_composed_set_is_not_counted(self):
        """A consequence of per-domain queries worth pinning: the counts cover the
        domains on the page, because those queries are the only ones issued. A row
        that is not composed has no count — and no phantom "unknown" bucket."""
        repository = FakeRepository([{"domain": "not-a-domain"}])
        composed = _composer(repository=repository).compose("1h")
        assert composed.pending_by_domain == {}

    def test_every_query_is_domain_scoped(self):
        """The regression guard for the tenant-partition bug.

        A ``collect`` with no domain falls through to GSI1, whose partition key
        embeds a tenant scope — and no tenant resolves to ``PLATFORM``, so the count
        only ever saw unattributed failures. On a live deployment exactly one domain
        reported non-zero, and only because its messages happened to carry no tenant.
        Scoping by domain routes to GSI2, which spans tenants; this asserts no call
        can take the tenant-partitioned path again.
        """
        repository = FakeRepository()
        _composer(repository=repository).compose("1h")
        assert repository.calls, "pending counts issued no queries"
        for call in repository.calls:
            assert call.get("domain"), f"a pending-count query was not domain-scoped: {call}"

    def test_the_scan_is_capped_per_domain(self):
        """Per domain, not shared: a shared budget lets one domain in a dead-letter
        storm consume it and every other domain report a confident zero."""
        repository = FakeRepository()
        _composer(repository=repository).compose("1h")
        for call in repository.calls:
            assert call["cap"] == MAX_PENDING_SCAN_PER_DOMAIN

    def test_hitting_the_cap_is_reported_rather_than_hidden(self):
        repository = FakeRepository([{"domain": "assets"}] * MAX_PENDING_SCAN_PER_DOMAIN)
        composed = _composer(repository=repository).compose("1h")
        assert composed.pending_capped is True

    def test_a_store_failure_does_not_blank_the_health_page(self):
        """The CloudWatch half of the picture is still worth showing, and a missing
        count renders as absent rather than as zero."""
        repository = FakeRepository(error=RuntimeError("table gone"))
        composed = _composer(repository=repository).compose("1h")
        assert composed.pending_by_domain == {}
        assert composed.row("assets") is not None

    def test_no_repository_at_all_is_tolerated(self):
        composed = _composer(repository=None).compose("1h")
        assert composed.pending_by_domain == {}


class TestPayloads:
    def test_an_unknown_domain_has_no_detail_payload(self):
        composer = _composer()
        composed = composer.compose("1h")
        assert composer.domain_payload(composed, "nope") is None

    def test_the_domain_payload_carries_its_queues_and_series(self):
        composer = _composer(queues=[_queue("ml2-dev-a", "assets")])
        composed = composer.compose("1h")
        payload = composer.domain_payload(composed, "assets")

        assert [q["name"] for q in payload["queues"]] == ["ml2-dev-a"]
        assert {s["metric"] for s in payload["series"]} == {
            "invocations",
            "errors",
            "throttles",
            "durationP95",
        }

    def test_every_payload_reports_when_it_was_observed(self):
        """Staleness has to be visible rather than assumed — there is no polling, so
        a page can be arbitrarily old without this."""
        composer = _composer()
        composed = composer.compose("1h")
        assert composer.timeline_payload(composed)["observedAt"]
        assert composer.current_payload(composed)["observedAt"]
        assert composer.domain_payload(composed, "assets")["observedAt"]

    def test_the_api_payload_covers_the_edge_signals(self):
        composer = _composer()
        composed = composer.compose("1h")
        assert {s["metric"] for s in composer.api_payload(composed)} == {
            "apiCount",
            "api4xx",
            "api5xx",
            "apiLatencyP95",
        }


def _requested(cloudwatch: FakeCloudWatch) -> list[dict]:
    return [q for call in cloudwatch.calls for q in call["MetricDataQueries"]]


def _stat_functions(queries: list[dict]) -> set[str]:
    return {
        dim["Value"]
        for q in queries
        if "MetricStat" in q and q["MetricStat"]["Metric"]["Namespace"] == "AWS/Lambda"
        for dim in q["MetricStat"]["Metric"]["Dimensions"]
        if dim["Name"] == "FunctionName"
    }


class TestTagAttribution:
    """Lambda metrics reach a row by the function's ``medialake:domain`` tag."""

    def test_a_function_whose_name_lacks_the_domain_is_read_by_exact_name(self):
        """`applyembeddedmetadatafn` never matched the `assets` SEARCH token."""
        cloudwatch = FakeCloudWatch()
        _composer(
            cloudwatch=cloudwatch,
            tagged=[
                _fn("ml2-dev-assets-api", "assets"),
                _fn("ml2-dev-applyembeddedmetadatafn", "assets"),
            ],
        ).compose("1h")
        queries = _requested(cloudwatch)
        assert _stat_functions(queries) == {
            "ml2-dev-assets-api",
            "ml2-dev-applyembeddedmetadatafn",
        }
        errors = next(q for q in queries if q["Id"] == "assets_errors")
        assert errors["Expression"] == "SUM([assets_f0_errors,assets_f1_errors])"
        # Per-function stats are inputs to the sum, not returned series.
        assert all(not q["ReturnData"] for q in queries if q["Id"].startswith("assets_f"))
        # And the tagged domain no longer issues the name SEARCH.
        assert not any(
            "SEARCH(" in q.get("Expression", "") and "ml2-dev-assets" in q["Expression"]
            for q in queries
        )

    def test_p95_takes_the_worst_function_not_the_sum(self):
        cloudwatch = FakeCloudWatch()
        _composer(cloudwatch=cloudwatch, tagged=[_fn("ml2-dev-a", "assets")]).compose("1h")
        p95 = next(q for q in _requested(cloudwatch) if q["Id"] == "assets_duration_p95")
        assert p95["Expression"].startswith("MAX([")

    def test_errors_from_a_tagged_function_turn_the_row_and_card_red(self):
        cloudwatch = FakeCloudWatch({"pipelines_invocations": [1000.0], "pipelines_errors": [9.0]})
        composer = _composer(
            cloudwatch=cloudwatch, tagged=[_fn("ml2-dev-pipeline-deploy-worker", "pipelines")]
        )
        composed = composer.compose("24h")
        assert composed.row("pipelines").current.value == "error"
        card = next(
            s for s in composer.current_payload(composed)["subjects"] if s["id"] == "pipelines"
        )
        assert card["band"] == "error"

    def test_a_domain_with_no_tagged_functions_falls_back_to_the_name_search(self):
        """During a rollout a stack not yet redeployed carries no tag; its domain
        keeps the partial-but-nonzero coverage it had rather than going dark."""
        cloudwatch = FakeCloudWatch()
        _composer(cloudwatch=cloudwatch, tagged=[_fn("ml2-dev-assets-api", "assets")]).compose("1h")
        pipelines_errors = next(q for q in _requested(cloudwatch) if q["Id"] == "pipelines_errors")
        assert "SEARCH(" in pipelines_errors["Expression"]
        assert "ml2-dev-pipelines" in pipelines_errors["Expression"]

    def test_a_tagging_failure_degrades_to_the_name_search_instead_of_failing(self):
        cloudwatch = FakeCloudWatch({"assets_invocations": [1.0]})
        composed = _composer(
            cloudwatch=cloudwatch, tagging_error=RuntimeError("throttled")
        ).compose("1h")
        assert composed.row("assets").current.value == "healthy"
        assert all(
            "SEARCH(" in q["Expression"]
            for q in _requested(cloudwatch)
            if q["Id"] in ("assets_errors", "pipelines_errors")
        )

    def test_a_discovered_domain_without_a_layer_gets_a_row(self):
        """`auth` ships no domain layer, so it was never configured — its custom
        authorizer's errors had nowhere to go."""
        composed = _composer(tagged=[_fn("ml2-dev-custom-authorizer", "auth")]).compose("1h")
        assert composed.row("auth") is not None

    def test_build_plumbing_is_neither_queried_nor_a_row(self):
        cloudwatch = FakeCloudWatch()
        composed = _composer(
            cloudwatch=cloudwatch, tagged=[_fn("ml2-dev-node-build-trigger", "build")]
        ).compose("1h")
        assert composed.row("build") is None
        assert "ml2-dev-node-build-trigger" not in _stat_functions(_requested(cloudwatch))

    def test_another_deployments_functions_are_ignored(self):
        """GetResources is account-wide."""
        cloudwatch = FakeCloudWatch()
        composed = _composer(
            cloudwatch=cloudwatch, tagged=[_fn("ml2-prod-assets-api", "assets")]
        ).compose("1h")
        assert _stat_functions(_requested(cloudwatch)) == set()
        assert composed.row("assets") is not None

    def test_a_large_domain_is_split_into_groups_and_summed(self, monkeypatch):
        monkeypatch.setattr(HealthComposer, "MAX_FUNCTIONS_PER_GROUP", 2)
        cloudwatch = FakeCloudWatch(
            {
                "assets_invocations": [100.0],
                "assets_errors": [3.0],
                "assets__c1_invocations": [100.0],
                "assets__c1_errors": [4.0],
            }
        )
        composer = _composer(
            cloudwatch=cloudwatch,
            tagged=[_fn(f"ml2-dev-assets-{i}", "assets") for i in range(3)],
        )
        composed = composer.compose("24h")
        ids = {q["Id"] for q in _requested(cloudwatch)}
        assert {"assets_errors", "assets__c1_errors"} <= ids
        # 7 errors across the two groups is above the alarm-level count of 5.
        assert composed.row("assets").current.value == "error"
        series = {s["metric"]: s for s in composer.domain_payload(composed, "assets")["series"]}
        assert [dp["v"] for dp in series["errors"]["datapoints"]] == [7.0]

    def test_every_expression_travels_with_the_stats_it_sums(self):
        """Metric math can only reference ids in the same call. A sweep big enough to
        split must never separate a domain's SUM from its per-function inputs."""
        domains = tuple(f"d{i}" for i in range(20))
        tagged = [_fn(f"ml2-dev-{d}-fn{j}", d) for d in domains for j in range(15)]
        cloudwatch = FakeCloudWatch()
        _composer(
            config=_config(domains=domains),
            cloudwatch=cloudwatch,
            tagged=tagged,
            queues=[_queue(f"ml2-dev-q{i}", "d0") for i in range(40)],
        ).compose("24h")

        assert len(cloudwatch.calls) > 1
        for call in cloudwatch.calls:
            queries = call["MetricDataQueries"]
            assert len(queries) <= CloudWatchMetricsGateway.MAX_QUERIES_PER_CALL
            ids = {q["Id"] for q in queries}
            for q in queries:
                expression = q.get("Expression", "")
                if expression.startswith(("SUM([", "MAX([")):
                    referenced = expression[5:-2].split(",")
                    assert set(referenced) <= ids, q["Id"]


class TestAlarmAttribution:
    """Which timeline row an alarm marker belongs to."""

    def test_an_alarm_is_attributed_by_its_own_tag(self):
        composer = _composer(tagged=[_alarm("ml2-dev-q-depth", "pipelines")])
        assert composer.alarm_domain("ml2-dev-q-depth") == "pipelines"

    def test_an_untagged_function_alarm_falls_back_to_its_functions_domain(self):
        composer = _composer(tagged=[_fn("ml2-dev-applyembeddedmetadatafn", "assets")])
        assert composer.alarm_domain("ml2-dev-applyembeddedmetadatafn-errors") == "assets"
        assert composer.alarm_domain("ml2-dev-applyembeddedmetadatafn-throttles") == "assets"

    def test_a_reported_health_alarm_names_its_domain(self):
        assert _composer().alarm_domain("ml2-dev-entities-reported-health") == "entities"

    def test_build_alarms_and_unknown_alarms_are_unattributed(self):
        composer = _composer(tagged=[_alarm("ml2-dev-layer-build-failures", "build")])
        assert composer.alarm_domain("ml2-dev-layer-build-failures") == ""
        assert composer.alarm_domain("ml2-dev-something-else") == ""


class FakeCloudFormation:
    """``ListStacks`` paginator returning fixed stack creation times."""

    def __init__(self, stacks: dict[str, datetime]):
        self._stacks = stacks

    def get_paginator(self, name: str):
        assert name == "list_stacks"
        stacks = self._stacks

        class _Paginator:
            def paginate(self, **_kwargs):
                yield {
                    "StackSummaries": [
                        {"StackId": sid, "StackName": sid.split("/")[1], "CreationTime": when}
                        for sid, when in stacks.items()
                    ]
                }

        return _Paginator()


def _stack_id(name: str) -> str:
    return f"arn:aws:cloudformation:us-east-1:123456789012:stack/{name}/uuid-1"


def _fn_in_stack(name: str, domain: str, stack: str) -> dict:
    mapping = _fn(name, domain)
    mapping["Tags"].append({"Key": "aws:cloudformation:stack-id", "Value": _stack_id(stack)})
    return mapping


class TestPreviousDeploymentHistoryIsClipped:
    """A function recreated under a reused name must not show its predecessor's
    traffic: CloudWatch keys metrics by name, not by resource."""

    def _composer_with_stack(self, cloudwatch, created: datetime) -> HealthComposer:
        tagging = FakeTagging(
            tagged=[_fn_in_stack("ml2-dev-uploadcleanupfn", "assets", "ml2-dev-AssetServiceStack")]
        )
        return HealthComposer(
            config=_config(),
            metrics_gateway=CloudWatchMetricsGateway(cloudwatch_client=cloudwatch),
            discovery=QueueDiscovery(tagging_client=tagging),
            function_discovery=FunctionDiscovery(
                tagging_client=tagging,
                cloudformation_client=FakeCloudFormation(
                    {_stack_id("ml2-dev-AssetServiceStack"): created}
                ),
            ),
        )

    def test_buckets_before_the_stack_existed_are_dropped(self):
        # 6 hourly datapoints for the 6h window (300s period, lag 300s): the stack
        # was created after the first four, so only the last two are kept.
        cloudwatch = FakeCloudWatch(
            {"assets_invocations": [1.0] * 6, "assets_errors": [9.0, 9.0, 9.0, 9.0, 0.0, 0.0]}
        )
        now = datetime.now(UTC)
        aligned = datetime.fromtimestamp(int(now.timestamp()) // 300 * 300, tz=UTC)
        # Created 30s into the second-to-last datapoint's bucket (FakeCloudWatch
        # lags by one period), so that bucket and the last are kept.
        created = aligned - timedelta(seconds=300 * 2) + timedelta(seconds=30)
        composer = self._composer_with_stack(cloudwatch, created)
        composed = composer.compose("6h")

        payload = composer.domain_payload(composed, "assets")
        errors = next(s for s in payload["series"] if s["metric"] == "errors")
        assert [dp["v"] for dp in errors["datapoints"]] == [0.0, 0.0]
        # And the band: the predecessor's errors no longer colour any bucket.
        assert all(seg["band"] != "error" for seg in composed.row("assets").to_dict()["segments"])

    def test_without_a_creation_time_history_is_kept(self):
        """No stack id or ListStacks failure: degrade to the old, unclipped view."""
        cloudwatch = FakeCloudWatch({"assets_invocations": [1.0] * 3, "assets_errors": [9.0] * 3})
        composed = _composer(
            cloudwatch=cloudwatch, tagged=[_fn("ml2-dev-uploadcleanupfn", "assets")]
        ).compose("6h")
        assert composed.row("assets").current.value == "error"


class TestClipBefore:
    def test_keeps_the_bucket_that_contains_the_cutoff(self):
        from services.health_service import clip_before

        series = {
            "2026-10-02T22:40:00Z": 1.0,
            "2026-10-02T22:45:00Z": 2.0,
            "2026-10-02T22:50:00Z": 3.0,
        }
        cutoff = datetime(2026, 10, 2, 22, 47, tzinfo=UTC).timestamp()
        assert clip_before(series, cutoff, 300) == {
            "2026-10-02T22:45:00Z": 2.0,
            "2026-10-02T22:50:00Z": 3.0,
        }

    def test_no_cutoff_is_a_no_op(self):
        from services.health_service import clip_before

        series = {"2026-10-02T22:40:00Z": 1.0}
        assert clip_before(series, None, 300) is series
