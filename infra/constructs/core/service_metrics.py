"""The metric definitions behind both the service alarms and the service dashboards.

These live in one module because an alarm and the graph an operator opens to explain
it must be the same measurement. When they are defined twice — once for the alarm,
once for the widget — they drift, and the drift surfaces at the worst possible
moment: an alarm fires, somebody opens the dashboard, the graph looks fine, and the
alarm gets dismissed as flaky. The graph was measuring something slightly different.

**Why a name pattern rather than per-function metrics.** Naming functions explicitly
would mean either enumerating them here — a list that goes stale the first time
somebody deploys one — or reaching into all 22 service stacks. Matching on the
function-name prefix covers every function a domain owns today and every function it
gains tomorrow, with no change here. The cost is granularity: these say *the domain*
is failing, not which function. That is the right resolution for an alarm and for a
domain overview, and it is the only resolution that cannot silently miss a new
function.

**Why no alarm watches these Lambda metrics at all.** None can, and this was learned
the hard way on a greenfield deploy, after every unit test and every synth had passed.
Two CloudWatch restrictions compose into a wall:

* ``SEARCH`` is graph-only. An alarm that spans multiple time series must use a
  Metrics Insights SQL query instead
  (https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/Create-alarm-on-metric-math-expression.html).
  Wrapping the search in ``SUM(...)`` does not help — the restriction is on ``SEARCH``
  itself, not on the number of series it returns.
* Metrics Insights ``WHERE`` supports only ``=``, ``!=`` and ``AND``
  (https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/cloudwatch-metrics-insights-querylanguage.html).
  There is no ``LIKE`` and no wildcard, so it cannot express "every function whose name
  begins with this prefix".

Between the two, **no single CloudWatch alarm can watch a Lambda metric across a name
pattern.** Both dead ends were found by a deploy failing, not by a test.

**Where the alarms went instead.** Two places, for two different questions.

Lambda errors and throttles are alarmed **per function**, by ``BaseLambdaConstruct``
at the point each Lambda is defined. One alarm per function needs no pattern, so the
restriction above simply does not apply — and it cannot go stale, because being defined
is what creates the alarm. It also attributes to the function rather than to the domain
the function happens to live in.

The definitions in *this* module remain the domain-level view: the graphs below, and
:func:`health_gauge_alarm_metric` for the one alarm a domain rollup can express — the
health gauge, selected by an exact ``Domain`` dimension value, which needs no
pattern and so stays inside what Metrics Insights allows. The gauge carries what a
domain *reported* about its dependencies, which is a different claim from "this function
is throwing": a domain can trip either one without the other, which is why both exist.

Metrics Insights has no percentile aggregate either, so the p95 duration graph stays on
``SEARCH`` and there is deliberately no p95 *alarm* over a domain's functions.
"""

from __future__ import annotations

from aws_cdk import Duration
from aws_cdk import aws_cloudwatch as cloudwatch

from constants import PlatformObservability

__all__ = [
    "AWS_LAMBDA_NAMESPACE",
    "api_metric",
    "function_name_prefix",
    "health_gauge_alarm_metric",
    "health_gauge_metric",
    "lambda_domain_metric",
]

AWS_LAMBDA_NAMESPACE = "AWS/Lambda"
AWS_APIGATEWAY_NAMESPACE = "AWS/ApiGateway"


def function_name_prefix(resource_prefix: str, environment: str) -> str:
    """The prefix every Media Lake Lambda name starts with."""
    return f"{resource_prefix}-{environment}-lambda-"


def _period(period_seconds: int | None = None) -> Duration:
    return Duration.seconds(period_seconds or PlatformObservability.SERVICE_ALARM_PERIOD_SECONDS)


def lambda_domain_metric(
    *,
    resource_prefix: str,
    environment: str,
    domain: str,
    metric_name: str,
    stat: str = "Sum",
    wrapper: str = "SUM",
    label: str | None = None,
    period_seconds: int | None = None,
) -> cloudwatch.IMetric:
    """``{wrapper}(SEARCH(...))`` across every Lambda owned by ``domain``.

    The quoting matters: the search term is the function-name prefix, and CloudWatch
    treats a quoted term as a literal substring match rather than a tokenised one.
    Without the quotes ``assets`` would also match an unrelated function whose name
    merely contains that word.

    ``wrapper`` reduces the multiple series a bare ``SEARCH`` returns to the single
    series an alarm requires. ``SUM`` for counts; ``MAX`` for gauges and percentiles,
    where the worst function is the answer and an average across functions would hide
    it.
    """
    prefix = f"{function_name_prefix(resource_prefix, environment)}{domain}"
    expression = (
        f"{wrapper}(SEARCH('{{{AWS_LAMBDA_NAMESPACE},FunctionName}} "
        f'MetricName="{metric_name}" "{prefix}"\', \'{stat}\'))'
    )
    return cloudwatch.MathExpression(
        expression=expression,
        label=label or f"{domain} {metric_name.lower()}",
        period=_period(period_seconds),
        using_metrics={},
    )


def health_gauge_alarm_metric(
    *,
    domain: str,
    label: str | None = None,
    period_seconds: int | None = None,
) -> cloudwatch.IMetric:
    """The alarm-safe form of :func:`health_gauge_metric` for one domain.

    A Metrics Insights query rather than a ``SEARCH``, because CloudWatch refuses
    ``SEARCH`` on an alarm. This one is expressible where a Lambda-name-prefix query
    is not: the gauge carries ``Domain`` as its own dimension, so the filter is an
    exact ``=`` and needs none of the pattern matching Metrics Insights lacks. That
    property is the reason the alarms hang off the gauge at all — see the module
    docstring for the gap this leaves and the follow-up that closes it.

    ``MAX`` because the ranks are ordered worst-last, so the maximum is the worst band
    any signal in the domain reported. No ``GROUP BY``: an alarm watches exactly one
    time series, and grouping is what would return several.

    Every dimension name is double-quoted, including in the ``WHERE``. ``Domain`` is a
    reserved keyword in the Metrics Insights dialect and an unquoted one is a syntax
    error — a deploy-time one, found the same way as the two restrictions above.
    Quoting is always legal for an identifier, so ``Signal`` is quoted too rather than
    left to depend on whether it happens to be reserved today.
    """
    expression = (
        f'SELECT MAX("{_GAUGE_METRIC}") '
        f'FROM SCHEMA("{_GAUGE_NAMESPACE}", "Domain", "Signal") '
        f"WHERE \"Domain\" = '{domain}'"
    )
    return cloudwatch.MathExpression(
        expression=expression,
        label=label or f"{domain} reported band",
        period=_period(period_seconds),
        using_metrics={},
    )


def health_gauge_metric(
    *,
    domain: str,
    label: str | None = None,
    period_seconds: int | None = None,
) -> cloudwatch.IMetric:
    """The worst band this domain reported through the health gauge.

    ``MAX`` over the canonical band ranks is exactly worst-band-wins, which is why
    the gauge publishes a rank rather than a word — see
    ``shared_utilities.health_gauge``. On a graph the y-axis reads
    ``0 healthy, 1 unknown, 2 degraded, 3 error``, so a step up is a step worse.

    This is the only channel on the dashboard for a dependency CloudWatch does not
    measure by itself: an OpenSearch colour, a Neptune round trip, a cross-account
    satellite probe. Without it a domain whose sole dependency is down graphs as a
    flat set of zeroes.
    """
    expression = (
        f"MAX(SEARCH('{{{_GAUGE_NAMESPACE},Domain,Signal}} "
        f'MetricName="{_GAUGE_METRIC}" "{domain}"\', \'Maximum\'))'
    )
    return cloudwatch.MathExpression(
        expression=expression,
        label=label or f"{domain} reported band",
        period=_period(period_seconds),
        using_metrics={},
    )


def api_metric(
    *,
    rest_api_name: str,
    metric_name: str,
    stat: str = "Sum",
    period_seconds: int | None = None,
) -> cloudwatch.IMetric:
    """One edge-level ``AWS/ApiGateway`` metric for the shared REST API."""
    return cloudwatch.Metric(
        namespace=AWS_APIGATEWAY_NAMESPACE,
        metric_name=metric_name,
        dimensions_map={"ApiName": rest_api_name},
        statistic=stat,
        period=_period(period_seconds),
    )


# The gauge's namespace and metric name are duplicated here as literals rather than
# imported from the backend layer: infra cannot import from
# ``layers/shared-utilities`` (it is packaged for the Lambda runtime, not for CDK).
# The pair is asserted identical by a test, which is what keeps the two in step.
_GAUGE_NAMESPACE = "MediaLake/Health"
_GAUGE_METRIC = "HealthBandRank"
