"""Platform-wide domain and API Gateway alarms.

Before this construct there were no Lambda error, throttle, API 5XX or latency
alarms anywhere in the repo. These tests pin the properties that make the set
trustworthy: every alarm notifies somebody, the metric math actually reduces to a
single series, and the selector cannot silently match another deployment.

They also pin the *shape of the gap*. Two attempts to alarm on Lambda error counts
across a function-name prefix were rejected by CloudWatch at deploy time, and both
had passed every test in this file. The tests here now assert the mechanism, not just
the target, and one test asserts out loud that the Lambda-count alarms do not exist —
so the gap cannot quietly close over into an assumption that they do.
"""

from __future__ import annotations

import pytest
from aws_cdk import App, Environment, Stack
from aws_cdk import aws_sns as sns
from aws_cdk.assertions import Template

from constants import PlatformObservability
from constructs.core import ServiceAlarms, ServiceAlarmsProps

PREFIX = "ml2"
ENV = "dev"
ACCOUNT = "123456789012"
REGION = "us-east-1"
DOMAINS = ["assets", "platform_ops"]

GAUGE_NAMESPACE = "MediaLake/Health"
GAUGE_METRIC = "HealthBandRank"


def _template(
    *, domains: list[str] | None = None, rest_api_name: str = "ml2-dev-api", topic: bool = True
) -> Template:
    app = App()
    stack = Stack(app, "T", env=Environment(account=ACCOUNT, region=REGION))
    alarm_topic = sns.Topic(stack, "AlarmTopic") if topic else None
    ServiceAlarms(
        stack,
        "ServiceAlarms",
        props=ServiceAlarmsProps(
            environment=ENV,
            resource_prefix=PREFIX,
            domains=DOMAINS if domains is None else domains,
            alarm_topic=alarm_topic,
            rest_api_name=rest_api_name,
        ),
    )
    return Template.from_stack(stack)


def _alarms(template: Template) -> dict[str, dict]:
    return {
        body["Properties"].get("AlarmName", key): body["Properties"]
        for key, body in template.find_resources("AWS::CloudWatch::Alarm").items()
    }


def _health_alarm(alarms: dict[str, dict], domain: str) -> dict:
    return alarms[f"{PREFIX}-{ENV}-{domain}-reported-health"]


def _expression(alarms: dict[str, dict], domain: str) -> str:
    return _health_alarm(alarms, domain)["Metrics"][0]["Expression"]


@pytest.fixture(scope="module")
def template() -> Template:
    return _template()


@pytest.fixture(scope="module")
def alarms(template: Template) -> dict[str, dict]:
    return _alarms(template)


class TestTheAlarmSet:
    def test_every_domain_gets_a_reported_health_alarm(self, alarms):
        for domain in DOMAINS:
            assert f"{PREFIX}-{ENV}-{domain}-reported-health" in alarms

    def test_the_edge_gets_a_5xx_and_a_latency_alarm(self, alarms):
        assert f"{PREFIX}-{ENV}-api-5xx" in alarms
        assert f"{PREFIX}-{ENV}-api-latency-p95" in alarms

    def test_the_count_is_one_per_domain_plus_two(self, alarms):
        assert len(alarms) == len(DOMAINS) + 2

    def test_no_api_name_means_no_edge_alarms(self):
        """Correct for a stack that owns no API rather than an alarm on an empty
        dimension, which would never fire and would look like coverage."""
        alarms = _alarms(_template(rest_api_name=""))
        assert len(alarms) == len(DOMAINS)

    def test_duplicate_domains_do_not_duplicate_alarms(self):
        """A duplicate would be a CDK id collision and fail synth outright."""
        alarms = _alarms(_template(domains=["assets", "assets"]))
        assert len(alarms) == 1 + 2


class TestTheKnownGap:
    """No alarm watches raw Lambda error or throttle counts. That is not an oversight.

    CloudWatch cannot express it: ``SEARCH`` is rejected on alarms outright, and
    Metrics Insights — the supported way for one alarm to span many series — has no
    ``LIKE`` and no wildcard in its ``WHERE``, so it cannot select "every function
    whose name starts with this prefix". Both were discovered by a deploy failing
    after this file was green.

    These tests exist so nobody reads the alarm list and concludes the counts are
    covered.
    """

    def test_there_is_no_lambda_error_or_throttle_alarm(self, alarms):
        for name in alarms:
            assert "lambda-errors" not in name
            assert "lambda-throttles" not in name

    def test_the_health_alarm_says_it_is_not_a_lambda_error_alarm(self, alarms):
        """The description has to carry the caveat, because the alarm name reads like
        general domain health and an operator will not come here to read this test."""
        description = _health_alarm(alarms, "assets")["AlarmDescription"]
        assert "Lambda error rate" in description


class TestEveryAlarmNotifiesSomebody:
    def test_all_alarms_have_an_sns_action(self, alarms):
        """The repo already contains an alarm with no action wired, which notifies
        nobody and is indistinguishable from having no alarm at all."""
        for name, properties in alarms.items():
            assert properties.get("AlarmActions"), f"{name} has no alarm action"

    def test_alarms_are_created_even_with_no_topic(self):
        """So a test or a standalone stack can build the construct — but this is not
        a production configuration."""
        assert len(_alarms(_template(topic=False))) == len(DOMAINS) + 2


class TestTheMetricMath:
    """The domain alarms are backed by Metrics Insights SQL, not by SEARCH.

    CloudWatch rejects an alarm built on a SEARCH expression — "SEARCH is not
    supported on Metric Alarms" — and wrapping it in SUM() does not change that. An
    earlier version of this construct did exactly that, passed every test here, and
    failed the first deploy that had to create these alarms from scratch. A second
    version moved to Metrics Insights but filtered with ``LIKE``, which that dialect
    does not have, and failed the next deploy the same way. A third left ``Domain``
    unquoted, which is a reserved keyword there, and failed the deploy after that.

    Three deploy-time failures from one expression string is the argument for pinning
    the mechanism here rather than only the intent: nothing short of CloudWatch parsing
    the string will tell you it is wrong, so these assertions are the only local check
    that exists.
    """

    def test_domain_alarms_never_use_a_search_expression(self, alarms):
        """The regression guard for the first failure."""
        for name, alarm in alarms.items():
            for query in alarm.get("Metrics", []):
                assert "SEARCH(" not in query.get("Expression", ""), (
                    f"{name} alarms on a SEARCH expression"
                )

    def test_domain_alarms_never_use_like_or_a_wildcard(self, alarms):
        """The regression guard for the second. Metrics Insights ``WHERE`` supports
        only ``=``, ``!=`` and ``AND``."""
        for name, alarm in alarms.items():
            for query in alarm.get("Metrics", []):
                expression = query.get("Expression", "")
                assert "LIKE" not in expression.upper(), f"{name} uses LIKE"
                assert "%" not in expression, f"{name} uses a wildcard"

    def test_every_dimension_name_is_double_quoted(self, alarms):
        """The regression guard for the third failure. ``Domain`` is a reserved keyword
        in the Metrics Insights dialect, so an unquoted one is a syntax error — and the
        error only appears when CloudWatch parses the expression, which is at deploy
        time. Quoting is always legal, so this is asserted for every dimension rather
        than only for the one known to be reserved."""
        for name, alarm in alarms.items():
            for query in alarm.get("Metrics", []):
                expression = query.get("Expression", "")
                if not expression:
                    continue
                for dimension in ("Domain", "Signal"):
                    assert dimension not in expression.replace(f'"{dimension}"', ""), (
                        f"{name} references {dimension} unquoted"
                    )

    def test_domain_alarms_use_a_metrics_insights_query(self, alarms):
        expression = _expression(alarms, "assets")
        assert expression.startswith("SELECT ")
        assert f'FROM SCHEMA("{GAUGE_NAMESPACE}", "Domain", "Signal")' in expression

    def test_the_alarm_watches_the_health_gauge(self, alarms):
        """Not a Lambda metric. The gauge is the only per-domain signal CloudWatch can
        select with an exact match, because ``Domain`` is one of its dimensions."""
        assert f'MAX("{GAUGE_METRIC}")' in _expression(alarms, "assets")

    def test_max_is_worst_band_wins(self, alarms):
        """The ranks are ordered worst-last, so the maximum across a domain's signals
        is its worst reported band. An average would let one healthy signal cancel a
        failing one."""
        assert "MAX(" in _expression(alarms, "assets")
        assert "AVG(" not in _expression(alarms, "assets")

    def test_the_query_returns_one_series_so_an_alarm_can_watch_it(self, alarms):
        """A GROUP BY would return several series; an alarm can only watch one."""
        assert "GROUP BY" not in _expression(alarms, "assets").upper()

    def test_the_domain_is_matched_exactly(self, alarms):
        """An exact match is what makes this expressible at all — and it also means
        ``assets`` cannot pick up a hypothetical ``assets_review`` domain."""
        assert "WHERE \"Domain\" = 'assets'" in _expression(alarms, "assets")

    def test_a_domain_with_an_underscore_still_produces_a_valid_construct(self, alarms):
        """`platform_ops` would otherwise put an underscore in a logical id."""
        assert "WHERE \"Domain\" = 'platform_ops'" in _expression(alarms, "platform_ops")


class TestThresholds:
    def test_the_threshold_is_the_unknown_rank(self, alarms):
        assert (
            _health_alarm(alarms, "assets")["Threshold"]
            == PlatformObservability.REPORTED_HEALTH_ALARM_THRESHOLD
        )

    def test_unknown_does_not_page_but_degraded_does(self, alarms):
        """The gauge is emitted when a health route is called, not on a timer, so every
        un-probed domain reports ``unknown``. Paging on that would page for silence and
        the topic would be muted — which looks like coverage and is not."""
        properties = _health_alarm(alarms, "assets")
        threshold = properties["Threshold"]
        assert properties["ComparisonOperator"] == "GreaterThanThreshold"
        unknown, degraded, error = 1, 2, 3
        assert unknown <= threshold, "unknown would page"
        assert degraded > threshold, "degraded would not page"
        assert error > threshold, "error would not page"

    def test_health_needs_two_periods_so_one_bad_minute_does_not_page(self, alarms):
        assert _health_alarm(alarms, "assets")["EvaluationPeriods"] == (
            PlatformObservability.LAMBDA_ERROR_EVALUATION_PERIODS
        )

    def test_latency_is_the_least_twitchy_of_the_alarms(self, alarms):
        """Latency is the noisiest signal here, so it needs the most periods."""
        latency = alarms[f"{PREFIX}-{ENV}-api-latency-p95"]["EvaluationPeriods"]
        assert latency > _health_alarm(alarms, "assets")["EvaluationPeriods"]

    def test_the_edge_alarms_watch_the_right_dimension(self, alarms):
        """`ApiName` must match the REST API's actual name or the alarm watches
        nothing and reports OK forever."""
        properties = alarms[f"{PREFIX}-{ENV}-api-5xx"]
        assert properties["Namespace"] == "AWS/ApiGateway"
        assert properties["MetricName"] == "5XXError"
        assert {"Name": "ApiName", "Value": "ml2-dev-api"} in properties["Dimensions"]

    def test_latency_uses_p95_not_average(self, alarms):
        """An average hides the tail, which is the part users notice."""
        assert alarms[f"{PREFIX}-{ENV}-api-latency-p95"]["ExtendedStatistic"] == "p95"


class TestMissingData:
    def test_missing_data_is_not_breaching(self, alarms):
        """The edge metrics are counts and CloudWatch publishes nothing for a period in
        which nothing happened; the gauge is published on demand, so a gap means nobody
        asked. Note this is the opposite of the health composer, where an absent
        datapoint means "no evidence" because it is being used to infer that a service
        IS working."""
        for name, properties in alarms.items():
            assert properties["TreatMissingData"] == "notBreaching", name


class TestOperatorFacingCopy:
    def test_every_alarm_description_says_what_to_do(self, alarms):
        """An alarm that fires at 03:00 with no description is a puzzle, not a
        signal."""
        for name, properties in alarms.items():
            description = properties.get("AlarmDescription", "")
            assert len(description) > 40, f"{name} has no useful description"

    def test_domain_alarms_point_at_the_observability_page(self, alarms):
        assert "Observability" in _health_alarm(alarms, "assets")["AlarmDescription"]


class TestGaugeContractWithTheBackend:
    """infra cannot import the Lambda layer, so the pair is asserted instead.

    ``service_metrics`` carries the gauge's namespace and metric name as literals
    because ``layers/shared-utilities`` is packaged for the Lambda runtime and is not
    importable from CDK. That duplication is only safe if something fails when the
    two diverge — this is that something.
    """

    def test_the_namespace_and_metric_name_match_the_emitter(self):
        from pathlib import Path

        from constructs.core import service_metrics

        source = (
            Path(__file__).resolve().parents[2]
            / ".."
            / "layers"
            / "shared-utilities"
            / "python"
            / "shared_utilities"
            / "health_gauge.py"
        ).resolve()
        emitter = source.read_text()

        assert f'HEALTH_GAUGE_NAMESPACE = "{service_metrics._GAUGE_NAMESPACE}"' in emitter
        assert f'HEALTH_GAUGE_METRIC = "{service_metrics._GAUGE_METRIC}"' in emitter
