"""Agent Fabric alarms and the ``{prefix}-{env}-agents-fabric`` dashboard.

Alerts, SLIs / SLOs and dashboards.

Every alarm is named ``{prefix}-{env}-agents-<signal>``, publishes to the
platform alarm topic, and treats missing data as ``NOT_BREACHING``. Ratio alarms
guard their denominator with ``IF(denominator > 0, ...)``, and every sum of
terms that can be sparse fills each term with ``FILL(term, 0)``: without the
fill, a period in which only one term has data reads as missing and stays OK.

Dimensioned metrics are summed over their bounded dimension values (``Kind``),
listed explicitly so the alarm stays a plain metric-math alarm. A metric with an
open dimension (``RunStartFailures``' ``Reason``) is read with one Metrics
Insights query, the most an alarm may hold.

This builds the alarms it has signals for. The gateway, OAuth and external
alarms (A4, A6 to A8, A12 to A15) land with their signals later, and A18
(missing terminal records) later still. A19 to A22 are the dead-letter depth alarms the queues already carry
(``ManagedQueue`` / ``ManagedDeadLetterQueue``).
"""

from __future__ import annotations

from dataclasses import dataclass

from aws_cdk import Duration
from aws_cdk import aws_cloudwatch as cloudwatch
from aws_cdk import aws_cloudwatch_actions as cloudwatch_actions
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_sns as sns

from constants import AgentsServiceConstants

from .._cdk import Construct

NAMESPACE = AgentsServiceConstants.METRIC_NAMESPACE
#: RunKind's values (backend ``domain.models.RunKind``): the bounded ``Kind``.
RUN_KINDS: tuple[str, ...] = ("chat", "task", "child", "external")
FIVE_MINUTES = Duration.minutes(5)

#: Cognito quota categories (AWS/Usage CallCount ``Resource``) and alarm levels:
#: 70 % of the default per-second quota over 5 minutes.
COGNITO_CLIENT_AUTH_THRESHOLD = 31_500  # ClientAuthentication: 150 RPS
COGNITO_USER_RESOURCE_READ_THRESHOLD = 10_500  # UserResourceRead: 50 RPS
RUNTIME_SESSIONS_THRESHOLD = 5_100  # 25 TPS session quota, 68 %


@dataclass
class AgentsFabricMonitoringProps:
    environment: str
    resource_prefix: str
    alarm_topic: sns.ITopic | None
    #: The gateway interceptor, whose throttles count as fail-closed refusals (A3).
    interceptor: lambda_.IFunction | None = None


def _metric(
    name: str, *, stat: str = "Sum", period: Duration = FIVE_MINUTES, **dims: str
) -> cloudwatch.Metric:
    return cloudwatch.Metric(
        namespace=NAMESPACE,
        metric_name=name,
        dimensions_map=dims or None,
        statistic=stat,
        period=period,
    )


def _by_kind(
    name: str, *, period: Duration = FIVE_MINUTES, prefix: str = "", **extra: str
) -> dict[str, cloudwatch.Metric]:
    return {
        f"{prefix}{kind}": _metric(name, period=period, Kind=kind, **extra) for kind in RUN_KINDS
    }


def _filled_sum(ids) -> str:
    return " + ".join(f"FILL({i}, 0)" for i in ids)


class AgentsFabricMonitoring(Construct):
    def __init__(
        self, scope: Construct, construct_id: str, *, props: AgentsFabricMonitoringProps
    ) -> None:
        super().__init__(scope, construct_id)
        self._props = props
        self._base = f"{props.resource_prefix}-{props.environment}-agents"
        self.alarms: dict[str, cloudwatch.Alarm] = {}

        self._a1_run_start_failures()
        self._a2_runtime_not_started()
        self._a3_fail_closed()
        self._a5_interrupts_expired()
        self._a9_a10_cognito_quotas()
        self._a11_runtime_sessions()
        self._a16_outcome_unknown()
        self._a17_price_unavailable()
        self._a18_missing_terminal_records()
        self._unhealthy_deployments()
        self.dashboard = self._dashboard()

    # ------------------------------------------------------------------

    def _alarm(
        self,
        key: str,
        signal: str,
        metric: cloudwatch.IMetric,
        *,
        threshold: float,
        evaluation_periods: int = 1,
        datapoints_to_alarm: int | None = None,
        comparison: cloudwatch.ComparisonOperator = cloudwatch.ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
        description: str,
    ) -> cloudwatch.Alarm:
        alarm = cloudwatch.Alarm(
            self,
            key,
            alarm_name=f"{self._base}-{signal}",
            alarm_description=description,
            metric=metric,
            threshold=threshold,
            evaluation_periods=evaluation_periods,
            datapoints_to_alarm=datapoints_to_alarm or evaluation_periods,
            comparison_operator=comparison,
            treat_missing_data=cloudwatch.TreatMissingData.NOT_BREACHING,
        )
        if self._props.alarm_topic is not None:
            alarm.add_alarm_action(cloudwatch_actions.SnsAction(self._props.alarm_topic))
        self.alarms[signal] = alarm
        return alarm

    def _a1_run_start_failures(self) -> None:
        """A1: failures ≥ 10, or > 5 % of starts, 5 min, 3 of 3 (P2)."""
        starts = _by_kind("RunStarts", prefix="s_")
        failures = cloudwatch.MathExpression(
            expression=f'SELECT SUM(RunStartFailures) FROM SCHEMA("{NAMESPACE}", Kind, Reason)',
            period=FIVE_MINUTES,
            label="RunStartFailures",
        )
        total = _filled_sum(starts)
        expression = (
            "IF(FILL(fails, 0) >= 10, 1, "
            f"IF(({total}) > 0, IF(100 * FILL(fails, 0) / ({total}) > 5, 1, 0), 0))"
        )
        metric = cloudwatch.MathExpression(
            expression=expression,
            using_metrics={"fails": failures, **starts},
            period=FIVE_MINUTES,
            label="Run start failures breach (count or ratio)",
        )
        self._alarm(
            "A1RunStartFailures",
            "run-start-failures",
            metric,
            threshold=1,
            evaluation_periods=3,
            description="A1 (P2): run start failures >= 10, or > 5 % of starts, in 3 of 3 five-minute periods",
        )

    def _a2_runtime_not_started(self) -> None:
        """A2: RuntimeNotStarted + RuntimeNotResumed ≥ 3 in 5 min (P2)."""
        terms = {
            **_by_kind("RuntimeNotStarted", prefix="ns_"),
            **_by_kind("RuntimeNotResumed", prefix="nr_"),
        }
        metric = cloudwatch.MathExpression(
            expression=_filled_sum(terms),
            using_metrics=terms,
            period=FIVE_MINUTES,
            label="Runtime not started or resumed",
        )
        self._alarm(
            "A2RuntimeNotStarted",
            "runtime-not-started",
            metric,
            threshold=3,
            description="A2 (P2): runs whose runtime never started or never resumed, >= 3 in 5 minutes",
        )

    def _a3_fail_closed(self) -> None:
        """A3: FILL(FailClosedRefusals, 0) + FILL(Throttles, 0) ≥ 1 in 5 min (P2)."""
        terms: dict[str, cloudwatch.IMetric] = {
            "fc_interceptor": _metric("FailClosedRefusals", Component="interceptor"),
            "fc_authorizer": _metric("FailClosedRefusals", Component="authorizer"),
        }
        if self._props.interceptor is not None:
            terms["throttles"] = self._props.interceptor.metric_throttles(
                period=FIVE_MINUTES, statistic="Sum"
            )
        metric = cloudwatch.MathExpression(
            expression=_filled_sum(terms),
            using_metrics=terms,
            period=FIVE_MINUTES,
            label="Fail-closed refusals",
        )
        self._alarm(
            "A3FailClosed",
            "fail-closed",
            metric,
            threshold=1,
            description="A3 (P2): a tool call refused fail-closed (503) or an interceptor throttle",
        )

    def _a5_interrupts_expired(self) -> None:
        """A5: InterruptsResolved{Outcome: expired} ≥ 5 per day (P3)."""
        day = Duration.days(1)
        terms = _by_kind("InterruptsResolved", period=day, prefix="ex_", Outcome="expired")
        metric = cloudwatch.MathExpression(
            expression=_filled_sum(terms),
            using_metrics=terms,
            period=day,
            label="Interrupts expired",
        )
        self._alarm(
            "A5InterruptsExpired",
            "interrupts-expired",
            metric,
            threshold=5,
            description="A5 (P3): interrupts that expired unanswered, >= 5 in a day",
        )

    def _a9_a10_cognito_quotas(self) -> None:
        def usage(resource: str) -> cloudwatch.Metric:
            return cloudwatch.Metric(
                namespace="AWS/Usage",
                metric_name="CallCount",
                dimensions_map={
                    "Service": "Cognito User Pool",
                    "Type": "API",
                    "Resource": resource,
                    "Class": "None",
                },
                statistic="Sum",
                period=FIVE_MINUTES,
            )

        self._alarm(
            "A9CognitoClientAuth",
            "quota-cognito-client-auth",
            usage("ClientAuthentication"),
            threshold=COGNITO_CLIENT_AUTH_THRESHOLD,
            description="A9 (P2): Cognito ClientAuthentication calls at 70 % of the quota, which cannot be raised",
        )
        self._alarm(
            "A10CognitoListGroups",
            "quota-cognito-list-groups",
            usage("UserResourceRead"),
            threshold=COGNITO_USER_RESOURCE_READ_THRESHOLD,
            description="A10 (P3): Cognito UserResourceRead (AdminListGroupsForUser) calls at 70 % of the quota",
        )

    def _a11_runtime_sessions(self) -> None:
        self._alarm(
            "A11RuntimeSessions",
            "quota-runtime-sessions",
            _metric("RuntimeSessionsStarted"),
            threshold=RUNTIME_SESSIONS_THRESHOLD,
            description="A11 (P3): runtime sessions started near the 25 TPS quota",
        )

    def _a16_outcome_unknown(self) -> None:
        self._alarm(
            "A16OutcomeUnknown",
            "outcome-unknown-actions",
            _metric("OutcomeUnknownActions"),
            threshold=1,
            description="A16 (P2): an action whose outcome is unknown after its grace period",
        )

    def _a17_price_unavailable(self) -> None:
        self._alarm(
            "A17PriceUnavailable",
            "price-unavailable-facts",
            _metric("PriceUnavailableFacts", period=Duration.hours(1)),
            threshold=1,
            description="A17 (P3): a cost fact stayed unpriced for 7 days (a providerModelId typo?)",
        )

    def _a18_missing_terminal_records(self) -> None:
        """A18 (P2): reconciliation closed a run or action with no terminal
        record 24 hours past its deadline; 1 hour, 1 of 1."""
        hour = Duration.hours(1)
        targets = {
            t: _metric("MissingTerminalRecords", period=hour, Target=t) for t in ("run", "action")
        }
        self._alarm(
            "A18MissingTerminalRecords",
            "missing-terminal-records",
            cloudwatch.MathExpression(
                expression=_filled_sum(targets),
                using_metrics=targets,
                period=hour,
                label="Records closed by reconciliation",
            ),
            threshold=1,
            description=(
                "A18 (P2): reconciliation closed a run or action that had no terminal record 24 h "
                "past its deadline; something upstream lost an end"
            ),
        )

    # ------------------------------------------------------------------
    # Dashboard: the ten groups
    # ------------------------------------------------------------------

    def _unhealthy_deployments(self) -> None:
        """Deployment health: an unhealthy deployment for two
        health cycles in a row. Router already sends no runs to it; the
        alarm says a runtime or its run starts need attention."""
        self._alarm(
            "UnhealthyDeployments",
            "unhealthy-deployments",
            _metric("UnhealthyDeployments", stat="Maximum"),
            threshold=1,
            evaluation_periods=2,
            description=(
                "One or more agent deployments unhealthy for 2 health cycles: the runtime "
                "is not READY, or its last 5 run starts failed. Router sends it no new runs."
            ),
        )

    def _dashboard(self) -> cloudwatch.Dashboard:
        def insights(
            query: str, label: str, period: Duration = FIVE_MINUTES
        ) -> cloudwatch.MathExpression:
            return cloudwatch.MathExpression(expression=query, period=period, label=label)

        def graph(title: str, metrics: list[cloudwatch.IMetric], **kw) -> cloudwatch.GraphWidget:
            return cloudwatch.GraphWidget(title=title, left=metrics, width=12, height=6, **kw)

        ns = f'"{NAMESPACE}"'
        widgets = [
            graph(
                "1. Runs ended by status and kind",
                [
                    insights(
                        f"SELECT SUM(RunsEnded) FROM SCHEMA({ns}, Kind, Status, Reason) GROUP BY Kind, Status",
                        "RunsEnded",
                    )
                ],
            ),
            graph(
                "2. Overheads (p50, p95) and model first token",
                [
                    _metric("FirstTokenOverheadMs", stat="p50"),
                    _metric("FirstTokenOverheadMs", stat="p95"),
                    insights(
                        f"SELECT AVG(ModelFirstTokenMs) FROM SCHEMA({ns}, ModelProfileId) GROUP BY ModelProfileId",
                        "ModelFirstTokenMs",
                    ),
                ],
                right=[
                    insights(
                        f"SELECT AVG(ToolCallOverheadMs) FROM SCHEMA({ns}, Gateway)",
                        "ToolCallOverheadMs",
                    )
                ],
            ),
            graph(
                "3. Tool calls allowed and denied per minute",
                [
                    insights(
                        f"SELECT SUM(ToolCallsAllowed) FROM SCHEMA({ns}, TenantId, Gateway)",
                        "Allowed",
                        Duration.minutes(1),
                    ),
                    insights(
                        f"SELECT SUM(ToolCallsDenied) FROM SCHEMA({ns}, TenantId, Gateway, Code) GROUP BY Code",
                        "Denied by code",
                        Duration.minutes(1),
                    ),
                ],
            ),
            graph(
                "4. Interrupts open and oldest age",
                [_metric("InterruptsOpen", stat="Maximum")],
                right=[_metric("InterruptOldestAgeSeconds", stat="Maximum")],
            ),
            graph(
                "5. Deployment and server health",
                [
                    _metric("UnhealthyDeployments", stat="Maximum"),
                    _metric("UnhealthyServers", stat="Maximum"),
                ],
            ),
            graph(
                "6. Quota gauges",
                [
                    _metric("RuntimeSessionsStarted"),
                    insights(
                        f"SELECT SUM(SemanticSearches) FROM SCHEMA({ns}, Gateway)",
                        "SemanticSearches",
                    ),
                    insights(
                        f"SELECT MAX(GatewayTargets) FROM SCHEMA({ns}, Gateway)", "GatewayTargets"
                    ),
                ],
                left_annotations=[
                    cloudwatch.HorizontalAnnotation(
                        value=RUNTIME_SESSIONS_THRESHOLD, label="Runtime sessions (A11)"
                    )
                ],
            ),
            graph(
                "7. Top ten tenants by 7-day run cost",
                [
                    insights(
                        f"SELECT SUM(RunCost) FROM SCHEMA({ns}, TenantId, Currency) "
                        "GROUP BY TenantId ORDER BY SUM() DESC LIMIT 10",
                        "RunCost",
                        Duration.days(7),
                    )
                ],
            ),
            graph(
                "8. SLI: run starts reaching running",
                [self._run_start_sli()],
            ),
            graph(
                "9. Fail-closed and gateway refusals",
                [
                    insights(
                        f"SELECT SUM(FailClosedRefusals) FROM SCHEMA({ns}, Component) GROUP BY Component",
                        "FailClosed",
                    ),
                    insights(
                        f"SELECT SUM(GatewayAuthRefusals) FROM SCHEMA({ns}, Component, Code) GROUP BY Code",
                        "GatewayAuthRefusals",
                    ),
                ],
            ),
            graph(
                "10. Run content writes refused and reads",
                [_metric("RunContentWriteRefused"), _metric("RunContentReads")],
            ),
        ]
        dashboard = cloudwatch.Dashboard(
            self,
            "FabricDashboard",
            dashboard_name=f"{self._base}-fabric",
            default_interval=Duration.days(1),
        )
        for i in range(0, len(widgets), 2):
            dashboard.add_widgets(*widgets[i : i + 2])
        return dashboard

    def _run_start_sli(self) -> cloudwatch.MathExpression:
        """SLI 2: run starts not failed ÷ run starts, with the guard and fills."""
        starts = _by_kind("RunStarts", prefix="s_", period=Duration.hours(1))
        not_started = _by_kind("RuntimeNotStarted", prefix="ns_", period=Duration.hours(1))
        total = _filled_sum(starts)
        failed = _filled_sum(not_started)
        return cloudwatch.MathExpression(
            expression=f"IF(({total}) > 0, 100 * (({total}) - ({failed})) / ({total}))",
            using_metrics={**starts, **not_started},
            period=Duration.hours(1),
            label="Run starts reaching running (%)",
        )
