"""Per-domain CloudWatch dashboards, generated from the alarm metric definitions.

The assertions worth having here are not "a dashboard exists". They are that the
widgets measure the same thing the alarms do, that a new domain needs no change, and
that the health gauge — the only channel for a dependency CloudWatch cannot see — is
actually on the page.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Stack
from aws_cdk.assertions import Template

from constructs.core.service_alarms import ServiceAlarms, ServiceAlarmsProps
from constructs.core.service_dashboards import ServiceDashboards, ServiceDashboardsProps

DOMAINS = ["assets", "connectors", "platform_ops"]
PREFIX = "ml2"
ENV = "dev"
API_NAME = "ml2-dev-api"


@pytest.fixture
def template() -> Template:
    app = App()
    stack = Stack(app, "TestStack")
    ServiceDashboards(
        stack,
        "ServiceDashboards",
        props=ServiceDashboardsProps(
            environment=ENV,
            resource_prefix=PREFIX,
            domains=list(DOMAINS),
            rest_api_name=API_NAME,
        ),
    )
    return Template.from_stack(stack)


def _render(value: object) -> str:
    """Flatten a CloudFormation string that CDK emitted as an ``Fn::Join``.

    CDK always renders ``DashboardBody`` through ``Fn::Join`` even when every part is
    a literal, so reading it as a plain string fails. Unresolved tokens (a nested
    ``Ref`` or ``Fn::GetAtt``) are rendered as a placeholder rather than dropped, so a
    token creeping into a widget shows up as a JSON parse failure here instead of
    silently matching nothing.
    """
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and "Fn::Join" in value:
        separator, parts = value["Fn::Join"]
        return separator.join(_render(part) for part in parts)
    return "<token>"


def _bodies(template: Template) -> dict[str, dict]:
    """Every dashboard's parsed body, keyed by dashboard name."""
    bodies = {}
    for resource in template.find_resources("AWS::CloudWatch::Dashboard").values():
        properties = resource["Properties"]
        name = _render(properties["DashboardName"])
        bodies[name] = json.loads(_render(properties["DashboardBody"]))
    return bodies


class TestDashboardsExistPerDomain:
    def test_one_dashboard_per_domain_plus_the_platform_overview(self, template):
        names = set(_bodies(template))
        assert names == {
            f"{PREFIX}-{ENV}-platform",
            f"{PREFIX}-{ENV}-assets-domain",
            f"{PREFIX}-{ENV}-connectors-domain",
            f"{PREFIX}-{ENV}-platform_ops-domain",
        }

    def test_a_domain_added_to_the_list_gets_a_dashboard_with_no_other_change(self):
        app = App()
        stack = Stack(app, "GrowStack")
        ServiceDashboards(
            stack,
            "ServiceDashboards",
            props=ServiceDashboardsProps(
                environment=ENV,
                resource_prefix=PREFIX,
                domains=[*DOMAINS, "brand_new"],
            ),
        )
        names = set(_bodies(Template.from_stack(stack)))
        assert f"{PREFIX}-{ENV}-brand_new-domain" in names

    def test_no_domains_still_produces_the_platform_dashboard(self):
        app = App()
        stack = Stack(app, "EmptyStack")
        ServiceDashboards(
            stack,
            "ServiceDashboards",
            props=ServiceDashboardsProps(environment=ENV, resource_prefix=PREFIX),
        )
        assert set(_bodies(Template.from_stack(stack))) == {f"{PREFIX}-{ENV}-platform"}


class TestWidgetsMatchTheAlarmDefinitions:
    """The reason the metric factories were extracted into one module.

    The two forms cannot be string-equal: an alarm may not use ``SEARCH`` and Metrics
    Insights has no percentile, so the graph and the alarm are written differently on
    purpose. What must hold is that where both exist they resolve to the SAME
    measurement — same namespace, same metric, same domain — because that is what
    stops an operator dismissing a real alarm after glancing at a graph of something
    subtly different.

    Where both do *not* exist, that is pinned too. The Lambda error and throttle
    graphs have no alarm counterpart at all: CloudWatch will not alarm on ``SEARCH``,
    and Metrics Insights has no ``LIKE`` with which to select a function-name prefix.
    The last test here asserts that asymmetry out loud so it reads as a known gap
    rather than as a bug somebody should "fix" by unifying the two forms.
    """

    @staticmethod
    def _alarm_expressions(domain: str) -> set[str]:
        stack = Stack(App(), "AlarmStack")
        ServiceAlarms(
            stack,
            "ServiceAlarms",
            props=ServiceAlarmsProps(environment=ENV, resource_prefix=PREFIX, domains=[domain]),
        )
        alarms = Template.from_stack(stack).find_resources("AWS::CloudWatch::Alarm")
        return {
            query["Expression"]
            for alarm in alarms.values()
            for query in alarm["Properties"].get("Metrics", [])
            if "Expression" in query
        }

    @staticmethod
    def _widget_expressions(template: Template, domain: str) -> set[str]:
        body = _bodies(template)[f"{PREFIX}-{ENV}-{domain}-domain"]
        # A metric-math widget entry is a one-element list holding the expression
        # object; a plain metric entry is [namespace, name, ...] instead.
        return {
            part["expression"]
            for widget in body["widgets"]
            for entry in widget["properties"].get("metrics", [])
            for part in entry
            if isinstance(part, dict) and "expression" in part
        }

    def test_both_forms_of_the_gauge_target_the_same_measurement(self, template):
        alarm_gauge = next(e for e in self._alarm_expressions("assets") if "HealthBandRank" in e)
        assert 'FROM SCHEMA("MediaLake/Health", "Domain", "Signal")' in alarm_gauge
        assert "WHERE \"Domain\" = 'assets'" in alarm_gauge

        widget_gauge = next(
            e
            for e in self._widget_expressions(template, "assets")
            if 'MetricName="HealthBandRank"' in e
        )
        assert "MediaLake/Health,Domain,Signal" in widget_gauge
        assert '"assets"' in widget_gauge

    def test_the_graph_form_may_use_search_and_the_alarm_form_may_not(self, template):
        """Pins the asymmetry, so neither side gets 'unified' back into a broken one."""
        assert all("SEARCH(" not in e for e in self._alarm_expressions("assets"))
        assert any("SEARCH(" in e for e in self._widget_expressions(template, "assets"))

    def test_the_lambda_graphs_exist_and_have_no_alarm_behind_them(self, template):
        """The known gap, asserted rather than assumed.

        The graphs are real and correct — CloudWatch just will not let an alarm select
        the same series. Closing this means one alarm per function from
        ``LambdaFactory``; until then, nothing pages on these two graphs.
        """
        widgets = self._widget_expressions(template, "assets")
        assert any('MetricName="Errors"' in e for e in widgets)
        assert any('MetricName="Throttles"' in e for e in widgets)

        alarms = self._alarm_expressions("assets")
        assert not any("Errors" in e for e in alarms)
        assert not any("Throttles" in e for e in alarms)

    def test_the_search_term_is_quoted_so_a_domain_prefix_matches_literally(self, template):
        body = _bodies(template)[f"{PREFIX}-{ENV}-assets-domain"]
        rendered = json.dumps(body)
        assert f'\\"{PREFIX}-{ENV}-lambda-assets\\"' in rendered


class TestTheAd2GaugeIsOnThePage:
    def test_each_domain_dashboard_graphs_its_reported_band(self, template):
        for domain in DOMAINS:
            body = _bodies(template)[f"{PREFIX}-{ENV}-{domain}-domain"]
            rendered = json.dumps(body)
            assert "MediaLake/Health" in rendered
            assert "HealthBandRank" in rendered

    def test_the_band_axis_is_pinned_to_the_canonical_rank_range(self, template):
        body = _bodies(template)[f"{PREFIX}-{ENV}-assets-domain"]
        band_widgets = [
            widget
            for widget in body["widgets"]
            if "reported band" in widget["properties"].get("title", "")
        ]
        assert band_widgets, "the domain dashboard has no reported-band widget"
        # 0..3 is healthy..error. An unpinned axis would rescale to whatever range
        # happened to occur, so a flat line of 3s would look identical to a flat
        # line of 0s.
        assert band_widgets[0]["properties"]["yAxis"]["left"] == {"min": 0, "max": 3}

    def test_the_platform_dashboard_graphs_every_domains_band_together(self, template):
        body = _bodies(template)[f"{PREFIX}-{ENV}-platform"]
        rendered = json.dumps(body)
        for domain in DOMAINS:
            assert domain in rendered


class TestEdgeWidgets:
    def test_the_latency_widget_annotates_the_alarm_threshold(self, template):
        from constants import PlatformObservability

        body = _bodies(template)[f"{PREFIX}-{ENV}-platform"]
        annotations = [
            annotation
            for widget in body["widgets"]
            for annotation in widget["properties"].get("annotations", {}).get("horizontal", [])
        ]
        assert any(
            annotation["value"] == PlatformObservability.API_LATENCY_P95_THRESHOLD_MS
            for annotation in annotations
        )

    def test_no_rest_api_name_skips_the_edge_widgets(self):
        app = App()
        stack = Stack(app, "NoApiStack")
        ServiceDashboards(
            stack,
            "ServiceDashboards",
            props=ServiceDashboardsProps(
                environment=ENV, resource_prefix=PREFIX, domains=["assets"]
            ),
        )
        body = _bodies(Template.from_stack(stack))[f"{PREFIX}-{ENV}-platform"]
        assert "AWS/ApiGateway" not in json.dumps(body)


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
