"""One CloudWatch dashboard per domain, generated from the alarm metric definitions.

**What this is for.** An alarm says a domain is failing. It does not say whether
errors climbed gradually or spiked, whether throughput collapsed at the same moment,
whether latency moved, or whether a dependency went red first. Answering that from
the CloudWatch console means hand-building a graph during an incident, from memory,
against function names you have to look up. These dashboards are that graph, already
built, per domain.

**Why generated rather than authored.** Every widget's metric comes from
:mod:`constructs.core.service_metrics`, the same module the alarms use. That is the
whole point of the construct: a hand-authored dashboard beside a generated alarm
drifts, and the drift shows up when an operator compares a firing alarm against a
graph that says nothing is wrong. Generating both from one definition makes that
class of disagreement impossible rather than merely unlikely.

It also means a new domain gets a dashboard by appearing in
``LambdaLayers.DOMAIN_LAYER_NAMES``, and a new Lambda inside a domain is picked up
with no change at all — the widgets search on a name prefix, like the alarms.

**Relationship to the product's own "dashboards".** Unrelated, despite the name.
``infra/constructs/domain/dashboard_service.py`` is the user-facing dashboard feature
Media Lake ships to tenants. This is CloudWatch, for operators.

**Why this is not the primary view.** The platform band timeline is
(the platform band timeline). These are the drill-down for one domain once the timeline has
told you which domain to look at, and the deep link to them lives on the domain
detail panel alongside the other AWS console links.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from aws_cdk import aws_cloudwatch as cloudwatch

from constants import PlatformObservability
from constructs._cdk import Construct
from constructs.core.service_metrics import (
    api_metric,
    health_gauge_metric,
    lambda_domain_metric,
)

__all__ = ["ServiceDashboards", "ServiceDashboardsProps"]

#: Widget geometry. A CloudWatch dashboard grid is 24 columns wide, so 12 gives two
#: widgets per row and 6 gives four — wide enough to read a five-minute period across
#: a day without horizontal scrolling.
_WIDGET_WIDTH = 12
_WIDGET_HEIGHT = 6


@dataclass
class ServiceDashboardsProps:
    """Properties for :class:`ServiceDashboards`.

    Attributes:
        environment: Deployment environment.
        resource_prefix: Deployment resource prefix.
        domains: Domain names to build dashboards for. Pass
            ``LambdaLayers.DOMAIN_LAYER_NAMES`` with the ``domain-`` prefix stripped,
            so there is one source of truth for what a domain is.
        rest_api_name: REST API name for the edge row on the platform dashboard.
            When empty the edge widgets are skipped, which is correct for a stack
            that owns no API.
    """

    environment: str
    resource_prefix: str
    domains: list[str] = field(default_factory=list)
    rest_api_name: str = ""


class ServiceDashboards(Construct):
    """A platform overview dashboard plus one dashboard per domain."""

    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        props: ServiceDashboardsProps,
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._dashboards: dict[str, cloudwatch.Dashboard] = {}

        domains = sorted(set(props.domains))

        self._build_platform_dashboard(domains)
        for domain in domains:
            self._build_domain_dashboard(domain)

    @property
    def dashboards(self) -> dict[str, cloudwatch.Dashboard]:
        """Every dashboard this construct created, keyed by its logical name."""
        return dict(self._dashboards)

    # -----------------------------------------------------------------
    # Internals
    # -----------------------------------------------------------------

    def _name(self, suffix: str) -> str:
        props = self._props
        return f"{props.resource_prefix}-{props.environment}-{suffix}"

    def _dashboard(self, construct_id: str, name_suffix: str) -> cloudwatch.Dashboard:
        dashboard = cloudwatch.Dashboard(
            self,
            construct_id,
            dashboard_name=self._name(name_suffix),
            # Matches the timeline's default window, so opening a dashboard from the
            # timeline does not silently change the range being compared.
            default_interval=None,
        )
        self._dashboards[dashboard.dashboard_name] = dashboard
        return dashboard

    def _lambda(
        self,
        domain: str,
        metric_name: str,
        *,
        stat: str = "Sum",
        wrapper: str = "SUM",
        label: str | None = None,
    ) -> cloudwatch.IMetric:
        return lambda_domain_metric(
            resource_prefix=self._props.resource_prefix,
            environment=self._props.environment,
            domain=domain,
            metric_name=metric_name,
            stat=stat,
            wrapper=wrapper,
            label=label,
        )

    def _build_domain_dashboard(self, domain: str) -> None:
        """One domain: throughput, failure, latency, and its reported dependencies."""
        dashboard = self._dashboard(f"Dashboard{_pascal(domain)}", f"{domain}-domain")

        dashboard.add_widgets(
            cloudwatch.GraphWidget(
                title=f"{domain} — invocations and errors",
                # On one axis deliberately. An error count is only interpretable
                # against the traffic that produced it: five errors in fifty
                # invocations is an outage, five in fifty thousand is noise, and two
                # separate widgets make the reader do that division from memory.
                left=[
                    self._lambda(domain, "Invocations", label=f"{domain} invocations"),
                    self._lambda(domain, "Errors", label=f"{domain} errors"),
                ],
                width=_WIDGET_WIDTH,
                height=_WIDGET_HEIGHT,
            ),
            cloudwatch.GraphWidget(
                title=f"{domain} — throttles",
                left=[self._lambda(domain, "Throttles", label=f"{domain} throttles")],
                # Separate from errors because it is a different failure: throttled
                # work was refused rather than attempted and failed, and the fix is
                # a concurrency limit rather than a code change.
                width=_WIDGET_WIDTH,
                height=_WIDGET_HEIGHT,
            ),
        )

        dashboard.add_widgets(
            cloudwatch.GraphWidget(
                title=f"{domain} — duration p95",
                left=[
                    self._lambda(
                        domain,
                        "Duration",
                        stat="p95",
                        wrapper="MAX",
                        label=f"{domain} p95 duration",
                    )
                ],
                width=_WIDGET_WIDTH,
                height=_WIDGET_HEIGHT,
            ),
            cloudwatch.GraphWidget(
                title=f"{domain} — reported band (0 healthy, 3 error)",
                left=[health_gauge_metric(domain=domain)],
                # The health gauge. Everything else on this dashboard is something
                # CloudWatch measures on its own; this row is the only place a
                # dependency that CloudWatch cannot see shows up at all.
                left_y_axis=cloudwatch.YAxisProps(min=0, max=3),
                width=_WIDGET_WIDTH,
                height=_WIDGET_HEIGHT,
            ),
        )

    def _build_platform_dashboard(self, domains: list[str]) -> None:
        """The cross-domain view: every domain's errors together, then the edge."""
        dashboard = self._dashboard("DashboardPlatform", "platform")

        if domains:
            dashboard.add_widgets(
                cloudwatch.GraphWidget(
                    title="Errors by domain",
                    left=[self._lambda(domain, "Errors", label=domain) for domain in domains],
                    width=_WIDGET_WIDTH * 2,
                    height=_WIDGET_HEIGHT,
                ),
            )
            dashboard.add_widgets(
                cloudwatch.GraphWidget(
                    title="Reported band by domain (0 healthy, 3 error)",
                    left=[health_gauge_metric(domain=domain, label=domain) for domain in domains],
                    left_y_axis=cloudwatch.YAxisProps(min=0, max=3),
                    width=_WIDGET_WIDTH * 2,
                    height=_WIDGET_HEIGHT,
                ),
            )

        if not self._props.rest_api_name:
            return

        rest_api_name = self._props.rest_api_name
        dashboard.add_widgets(
            cloudwatch.GraphWidget(
                title="API requests and errors",
                left=[
                    api_metric(rest_api_name=rest_api_name, metric_name="Count"),
                    api_metric(rest_api_name=rest_api_name, metric_name="4XXError"),
                    api_metric(rest_api_name=rest_api_name, metric_name="5XXError"),
                ],
                width=_WIDGET_WIDTH,
                height=_WIDGET_HEIGHT,
            ),
            cloudwatch.GraphWidget(
                title="API latency p95",
                left=[
                    api_metric(
                        rest_api_name=rest_api_name,
                        metric_name="Latency",
                        stat="p95",
                    )
                ],
                left_annotations=[
                    cloudwatch.HorizontalAnnotation(
                        value=PlatformObservability.API_LATENCY_P95_THRESHOLD_MS,
                        label="alarm threshold",
                    )
                ],
                width=_WIDGET_WIDTH,
                height=_WIDGET_HEIGHT,
            ),
        )


def _pascal(value: str) -> str:
    """``platform_ops`` → ``PlatformOps``, for a CDK construct id.

    Construct ids must be alphanumeric to keep logical ids stable and readable; an
    underscore or hyphen would end up in the CloudFormation logical id.
    """
    return "".join(part.capitalize() for part in value.replace("-", "_").split("_") if part)
