"""CDK assertions for the cost reconciler and its alarms.

Four things here would each silently disable cost verification while looking
deployed, and none of them are visible without asserting the synthesized template:

* the alarm watching a metric namespace the Lambda does not publish into;
* the drift alarm treating a missing datapoint as breaching (so a late run pages)
  or the staleness alarm treating it as not-breaching (so a dead reconciler looks
  healthy) — the two need OPPOSITE settings;
* the reconciler holding any write permission on the data it audits;
* the Glue ARNs using the plain ``database/{name}`` shape, which grants nothing on
  a federated S3 Tables catalog and surfaces as ``TABLE_NOT_FOUND``.

"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk.assertions import Match, Template

from constants import ColdTier, PlatformCost
from stacks.platform_console_service_stack import (
    PlatformConsoleServiceStack,
    PlatformConsoleServiceStackProps,
)

PREFIX = "ml2"
ENV = "dev"
ACCOUNT = "123456789012"
REGION = "us-east-1"


def _create_stack() -> Stack:
    app = App()
    return PlatformConsoleServiceStack(
        app,
        "TestCostReconciler",
        props=PlatformConsoleServiceStackProps(
            environment=ENV,
            resource_prefix=PREFIX,
            event_bus_name=f"{PREFIX}-{ENV}-events",
            removal_policy=RemovalPolicy.DESTROY,
        ),
        env=Environment(account=ACCOUNT, region=REGION),
    )


@pytest.fixture(scope="module")
def template() -> Template:
    return Template.from_stack(_create_stack())


def _reconciler(template: Template) -> dict:
    functions = template.find_resources(
        "AWS::Lambda::Function",
        {"Properties": {"FunctionName": f"{PREFIX}-{ENV}-cost-reconciler"}},
    )
    assert len(functions) == 1, "expected exactly one cost reconciler function"
    return next(iter(functions.values()))["Properties"]


def _alarm(template: Template, name: str) -> dict:
    alarms = template.find_resources("AWS::CloudWatch::Alarm", {"Properties": {"AlarmName": name}})
    assert len(alarms) == 1, f"expected exactly one alarm named {name}"
    return next(iter(alarms.values()))["Properties"]


def _named_query(template: Template) -> dict:
    queries = template.find_resources("AWS::Athena::NamedQuery")
    assert len(queries) == 1, "expected exactly one conformed named query"
    return next(iter(queries.values()))["Properties"]


class TestTheConformedQuery:
    """Athena forbids a VIEW over the federated S3 Tables catalog, so the conformed
    surface is a saved query. Verified live: CREATE VIEW is rejected with
    "not yet supported for Cross-Account Glue DataCatalogs", while a trivial view in
    the same database succeeds and the union itself runs fine as a plain SELECT."""

    def test_a_conformed_query_is_saved(self, template: Template) -> None:
        assert _named_query(template)["Name"] == f"{PREFIX}-{ENV}-conformed-cost-facts"

    def test_it_is_saved_into_the_conformed_database(self, template: Template) -> None:
        assert _named_query(template)["Database"] == f"{PREFIX}_{ENV}_cost_conformed"

    def test_nothing_is_materialised(self, template: Template) -> None:
        # The query IS the merge. A CTAS table would be a second source of truth for
        # money, which is what this whole design exists to avoid.
        sql = _named_query(template)["QueryString"].upper()
        for forbidden in ("CREATE TABLE", "CREATE OR REPLACE TABLE", "INSERT INTO"):
            assert forbidden not in sql

    def test_it_reads_the_federated_catalog(self, template: Template) -> None:
        assert ColdTier.catalog_id(PREFIX, ENV) in _named_query(template)["QueryString"]

    def test_it_deduplicates_on_the_documented_key(self, template: Template) -> None:
        assert "PARTITION BY fact_id, dimension" in _named_query(template)["QueryString"]

    def test_the_dedup_survivor_is_deterministic(self, template: Template) -> None:
        assert "ORDER BY domain" in _named_query(template)["QueryString"]

    def test_it_projects_columns_explicitly(self, template: Template) -> None:
        # SELECT * would make a domain adding a column to its own cold table
        # silently change the cross-domain shape.
        sql = _named_query(template)["QueryString"]
        assert "SELECT *" not in sql
        assert "amount" in sql and "cost_status" in sql


class TestTheFunction:
    def test_the_reconciler_exists(self, template: Template) -> None:
        assert _reconciler(template)

    def test_it_runs_the_worker_handler(self, template: Template) -> None:
        assert _reconciler(template)["Handler"] == "workers.cost_reconciler.handler.handler"

    def test_it_gets_a_background_timeout_not_an_api_one(self, template: Template) -> None:
        # An Athena query plus a Cost Explorer call cannot finish in an API budget.
        assert _reconciler(template)["Timeout"] > 60

    def test_it_reads_the_cost_facts_table(self, template: Template) -> None:
        env = _reconciler(template)["Environment"]["Variables"]
        assert env["COST_TABLE"] == ColdTier.COST_FACTS_TABLE
        assert env["COST_DATABASES"] == ColdTier.namespace(PREFIX, ENV, "agents", "cost")

    def test_the_reconciler_sums_exactly_what_the_conformed_query_unions(
        self, template: Template
    ) -> None:
        # One publisher list, two consumers. If these diverge, the reconciler and
        # the conformed surface answer "what did we spend" differently and neither
        # can be shown to be right.
        env = _reconciler(template)["Environment"]["Variables"]
        named = _named_query(template)
        for database in env["COST_DATABASES"].split(","):
            assert f'"{database}"."{ColdTier.COST_FACTS_TABLE}"' in named["QueryString"]

    def test_it_queries_the_federated_catalog(self, template: Template) -> None:
        # The bare catalog resolves to no bucket and every query fails with a
        # confusing "database not found".
        env = _reconciler(template)["Environment"]["Variables"]
        assert env["COST_CATALOG"] == ColdTier.catalog_id(PREFIX, ENV)

    def test_policy_travels_as_configuration(self, template: Template) -> None:
        env = _reconciler(template)["Environment"]["Variables"]
        assert env["COST_SETTLEMENT_DAYS"] == str(PlatformCost.SETTLEMENT_DAYS)
        assert env["COST_DRIFT_TOLERANCE"] == PlatformCost.DRIFT_TOLERANCE
        assert env["COST_WINDOW_DAYS"] == str(PlatformCost.WINDOW_DAYS)
        assert env["BILLED_SERVICE"] == PlatformCost.BILLED_SERVICE

    def test_no_price_is_baked_into_the_environment(self, template: Template) -> None:
        # Rates are fetched at runtime from the domain that owns them. A rate here
        # would be a second, stale source of truth for money.
        env = _reconciler(template)["Environment"]["Variables"]
        assert not any("PRICE" in key or "RATE" in key for key in env)


class TestTheAlarmsCanActuallyFire:
    def test_the_reconciler_can_write_its_own_logs(self, template: Template) -> None:
        # Not a hygiene assertion. Powertools publishes metrics as EMF — structured
        # lines on STDOUT that CloudWatch extracts metrics from — so a role without
        # log permission emits no logs AND no metrics. The function still returns a
        # correct payload, so nothing looks broken while both alarms sit in
        # INSUFFICIENT_DATA: the staleness alarm fires forever, the drift alarm
        # never fires. Observed on a live invocation before this was granted.
        roles = template.find_resources(
            "AWS::IAM::Role",
            {"Properties": {"RoleName": f"{PREFIX}-{ENV}-cost-analytics-reader"}},
        )
        assert len(roles) == 1
        rendered = json.dumps(next(iter(roles.values()))["Properties"]["ManagedPolicyArns"])
        assert "AWSLambdaBasicExecutionRole" in rendered

    def test_the_lambda_publishes_into_the_namespace_the_alarms_watch(
        self, template: Template
    ) -> None:
        # The single most silent failure available here: an alarm pointed at a
        # namespace nothing writes sits in INSUFFICIENT_DATA forever, which is
        # indistinguishable from "no drift".
        env = _reconciler(template)["Environment"]["Variables"]
        assert env["POWERTOOLS_METRICS_NAMESPACE"] == PlatformCost.METRIC_NAMESPACE
        for name in (f"{PREFIX}-{ENV}-cost-drift", f"{PREFIX}-{ENV}-cost-reconciler-stale"):
            assert _alarm(template, name)["Namespace"] == PlatformCost.METRIC_NAMESPACE

    def test_the_alarms_name_the_dimension_powertools_attaches(self, template: Template) -> None:
        # The bug this exists for: Powertools always attaches ``service``, and a
        # CloudWatch alarm matches an EXACT dimension set — so a dimensionless
        # alarm never receives a dimensioned datapoint. Observed live: the metrics
        # were published and both alarms sat in INSUFFICIENT_DATA regardless. The
        # earlier version of this test only checked the namespace and passed.
        expected = [{"Name": "service", "Value": PlatformCost.FUNCTION_NAME}]
        for name in (f"{PREFIX}-{ENV}-cost-drift", f"{PREFIX}-{ENV}-cost-reconciler-stale"):
            assert _alarm(template, name)["Dimensions"] == expected

    def test_the_alarm_dimension_matches_the_function_name(self, template: Template) -> None:
        # Powertools derives the ``service`` dimension from POWERTOOLS_SERVICE_NAME,
        # which the factory defaults to the function name. If the two drift apart
        # the alarms silently stop matching.
        env = _reconciler(template)["Environment"]["Variables"]
        assert env["POWERTOOLS_SERVICE_NAME"] == PlatformCost.FUNCTION_NAME

    def test_the_drift_alarm_watches_the_actionable_metric(self, template: Template) -> None:
        # Not the raw ratio: the scope asymmetry is applied upstream, so the alarm
        # does not need to know whether a cost allocation tag exists.
        alarm = _alarm(template, f"{PREFIX}-{ENV}-cost-drift")
        assert alarm["MetricName"] == "ActionableDrift"
        assert alarm["ComparisonOperator"] == "GreaterThanThreshold"
        assert alarm["Threshold"] == 0

    def test_a_missing_run_does_not_trip_the_drift_alarm(self, template: Template) -> None:
        # Staleness is a different problem with a different fix. Folding them
        # together would make one alarm mean two things.
        alarm = _alarm(template, f"{PREFIX}-{ENV}-cost-drift")
        assert alarm["TreatMissingData"] == "notBreaching"

    def test_a_missing_run_does_trip_the_staleness_alarm(self, template: Template) -> None:
        # The opposite setting, and deliberately so: no runs means no drift
        # datapoints, and an absent metric otherwise reads as health.
        alarm = _alarm(template, f"{PREFIX}-{ENV}-cost-reconciler-stale")
        assert alarm["TreatMissingData"] == "breaching"
        assert alarm["MetricName"] == "ReconciliationRuns"
        assert alarm["ComparisonOperator"] == "LessThanThreshold"

    def test_no_alarm_period_exceeds_the_cloudwatch_ceiling(self, template: Template) -> None:
        # A CloudWatch alarm period cannot exceed 86,400s. CloudFormation ACCEPTS a
        # larger value and the alarm then never receives a datapoint — observed
        # live: a 48-hour period reported "no datapoints received" while the metric
        # plainly had them. Tolerance belongs in EvaluationPeriods, not the period.
        for name in (f"{PREFIX}-{ENV}-cost-drift", f"{PREFIX}-{ENV}-cost-reconciler-stale"):
            assert _alarm(template, name)["Period"] <= 86400

    def test_the_staleness_alarm_tolerates_exactly_one_missed_run(self, template: Template) -> None:
        # 8 x 6h = 48h, and every period must breach — so a single run anywhere in
        # the last 48 hours holds the alarm off.
        alarm = _alarm(template, f"{PREFIX}-{ENV}-cost-reconciler-stale")
        assert alarm["Period"] == 6 * 3600
        assert alarm["EvaluationPeriods"] == 8
        assert alarm["DatapointsToAlarm"] == 8

    def test_the_staleness_period_is_shorter_than_the_schedule(self, template: Template) -> None:
        # Deliberate. With a 24h period CloudWatch only evaluates COMPLETE periods,
        # so a freshly deployed reconciler sits in ALARM for up to two days before
        # its first run can land in a closed one — a guaranteed false page after
        # every deploy, which is how alarms get muted. Observed on a dev environment.
        stale = _alarm(template, f"{PREFIX}-{ENV}-cost-reconciler-stale")
        assert stale["Period"] < 24 * 3600

    def test_every_staleness_period_must_breach_to_alarm(self, template: Template) -> None:
        # A daily run leaves 3 of every 4 six-hour periods empty, and missing counts
        # as breaching here. If DatapointsToAlarm were left at its default of 1, the
        # alarm would fire within hours of every successful run.
        alarm = _alarm(template, f"{PREFIX}-{ENV}-cost-reconciler-stale")
        assert alarm["DatapointsToAlarm"] == alarm["EvaluationPeriods"]

    def test_the_drift_alarm_acts_on_a_single_day(self, template: Template) -> None:
        alarm = _alarm(template, f"{PREFIX}-{ENV}-cost-drift")
        assert alarm["Period"] == 86400
        assert alarm["EvaluationPeriods"] == 1

    def test_both_alarms_notify_somewhere(self, template: Template) -> None:
        for name in (f"{PREFIX}-{ENV}-cost-drift", f"{PREFIX}-{ENV}-cost-reconciler-stale"):
            assert _alarm(template, name)["AlarmActions"]


class TestTheSchedule:
    def test_it_runs_every_interval_anchored_on_the_schedule_hour(self, template: Template) -> None:
        # Derived from the constants rather than hardcoded, so changing the
        # interval cannot leave this test asserting a cadence the stack no longer
        # has. Every run reconciles the SAME settled window; repeating keeps the
        # published verdict fresh and stops one failed run from leaving a day
        # with no verdict at all.
        expected_hours = ",".join(
            str((PlatformCost.SCHEDULE_HOUR_UTC + offset) % 24)
            for offset in range(0, 24, PlatformCost.SCHEDULE_INTERVAL_HOURS)
        )
        template.has_resource_properties(
            "AWS::Events::Rule",
            {
                "Name": f"{PREFIX}-{ENV}-cost-reconciler",
                "ScheduleExpression": f"cron(0 {expected_hours} * * ? *)",
            },
        )

    def test_the_schedule_targets_the_reconciler(self, template: Template) -> None:
        rules = template.find_resources(
            "AWS::Events::Rule", {"Properties": {"Name": f"{PREFIX}-{ENV}-cost-reconciler"}}
        )
        targets = next(iter(rules.values()))["Properties"]["Targets"]
        assert len(targets) == 1


class TestTheReconcilerCannotEditItsOwnEvidence:
    """A drift detector that could rewrite the data it audits would be worthless."""

    @staticmethod
    def _reader_statements(template: Template) -> list[dict]:
        policies = template.find_resources("AWS::IAM::Policy")
        statements: list[dict] = []
        for policy in policies.values():
            role_refs = json.dumps(policy["Properties"].get("Roles", []))
            if "CostAnalyticsReaderRole" in role_refs or "cost-analytics-reader" in role_refs:
                statements += policy["Properties"]["PolicyDocument"]["Statement"]
        if not statements:
            # Fall back to scanning every statement: the assertions below are
            # about absence, so a wider net only makes them stricter.
            for policy in policies.values():
                statements += policy["Properties"]["PolicyDocument"]["Statement"]
        return statements

    def test_it_can_read_the_bill(self, template: Template) -> None:
        template.has_resource_properties(
            "AWS::IAM::Policy",
            {
                "PolicyDocument": {
                    "Statement": Match.array_with(
                        [Match.object_like({"Sid": "ReadTheBill", "Action": "ce:GetCostAndUsage"})]
                    )
                }
            },
        )

    def test_it_holds_no_s3tables_write_permission(self, template: Template) -> None:
        for statement in self._reader_statements(template):
            actions = statement.get("Action", [])
            actions = [actions] if isinstance(actions, str) else actions
            for action in actions:
                if not isinstance(action, str):
                    continue
                assert action not in (
                    "s3tables:PutTableData",
                    "s3tables:UpdateTableMetadataLocation",
                    "s3tables:DeleteTable",
                )

    def test_it_cannot_commit_an_iceberg_snapshot(self, template: Template) -> None:
        # glue:UpdateTable is how an Iceberg write lands. The archiver has it; the
        # reconciler must not.
        statements = [
            s
            for s in self._reader_statements(template)
            if s.get("Sid") in {"ReadPublishedNamespaces", "ReadPublishedTableData"}
        ]
        assert statements, "expected the reader statements to exist"
        for statement in statements:
            actions = statement.get("Action", [])
            actions = [actions] if isinstance(actions, str) else actions
            assert "glue:UpdateTable" not in actions


class TestFederatedArnShapes:
    """The plain ``database/{name}`` form grants nothing on a federated catalog."""

    @staticmethod
    def _read_namespaces_statement(template: Template) -> dict:
        for policy in template.find_resources("AWS::IAM::Policy").values():
            for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
                if statement.get("Sid") == "ReadPublishedNamespaces":
                    return statement
        pytest.fail("ReadPublishedNamespaces statement not found")

    def test_the_publisher_database_arn_embeds_the_catalog_path(self, template: Template) -> None:
        rendered = json.dumps(self._read_namespaces_statement(template)["Resource"])
        namespace = ColdTier.namespace(PREFIX, ENV, "agents", "cost")
        assert f"database/{ColdTier.catalog_id(PREFIX, ENV)}/{namespace}" in rendered

    def test_the_publisher_table_arn_embeds_the_catalog_path(self, template: Template) -> None:
        rendered = json.dumps(self._read_namespaces_statement(template)["Resource"])
        namespace = ColdTier.namespace(PREFIX, ENV, "agents", "cost")
        assert f"table/{ColdTier.catalog_id(PREFIX, ENV)}/{namespace}/*" in rendered

    def test_the_intermediate_catalog_is_granted(self, template: Template) -> None:
        # Granting the bare catalog alone then fails on ``catalog/s3tablescatalog``.
        rendered = json.dumps(self._read_namespaces_statement(template)["Resource"])
        assert f"catalog/{ColdTier.CATALOG}" in rendered

    def test_the_conformed_database_keeps_the_plain_shape(self, template: Template) -> None:
        # It is an ordinary Glue database in this account, not a federated one.
        rendered = json.dumps(self._read_namespaces_statement(template)["Resource"])
        assert f"database/{PREFIX}_{ENV}_cost_conformed" in rendered
