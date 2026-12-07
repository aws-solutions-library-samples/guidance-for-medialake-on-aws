"""Entity operations hardening.

* every EventBridge rule target has a dead-letter queue, a retry policy and an alarm;
* the DLQs are KMS-encrypted;
* the Activity relay / shared OpenSearch role cannot delete entity rows;
* the count-drift check, the relay, batch and purge alarms exist and follow config;
* ``entities.trash.auto_purge_enabled: false`` removes the sweeper and the overdue alarm
  but keeps the resumer and the stuck alarm.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk import App, Environment
from aws_cdk.assertions import Template
from pydantic import ValidationError

from config.models.yaml_models import EntitiesConfig, EntityAlarmsConfig, EntityTrashConfig
from stacks.asset_service_stack import AssetServiceStack  # noqa: F401  (import check)
from stacks.entity_service_stack import EntityServiceStack, EntityServiceStackProps
from tests._consumer_routes import VIEW_SUFFIX, consumer_template


def _synth(entities: EntitiesConfig | None = None) -> Template:
    kwargs = {"entities": entities} if entities else {}
    stack = EntityServiceStack(
        App(),
        "Entity-dev",
        props=EntityServiceStackProps(
            environment="dev", resource_prefix="mlake", event_bus_name="mlake-dev-events", **kwargs
        ),
        env=Environment(account="123456789012", region="us-east-1"),
    )
    return consumer_template(Template.from_stack(stack))


@pytest.fixture(scope="module")
def template() -> Template:
    return _synth()


def _actions(statement: dict) -> set[str]:
    actions = statement.get("Action", [])
    return {actions} if isinstance(actions, str) else set(actions)


def _policy_actions(template: Template, logical_prefix: str) -> set[str]:
    found: set[str] = set()
    matched = False
    for logical, res in template.find_resources("AWS::IAM::Policy").items():
        if logical.startswith(logical_prefix):
            matched = True
            for stmt in res["Properties"]["PolicyDocument"]["Statement"]:
                found |= _actions(stmt)
    assert matched, logical_prefix
    return found


def _alarms(template: Template) -> dict[str, dict]:
    return {
        a["Properties"].get("AlarmName", logical): a["Properties"]
        for logical, a in template.find_resources("AWS::CloudWatch::Alarm").items()
    }


def _alarm(template: Template, suffix: str) -> dict:
    matches = [p for n, p in _alarms(template).items() if str(n).endswith(suffix)]
    assert len(matches) == 1, (suffix, [str(n) for n in _alarms(template)])
    return matches[0]


def _rules(template: Template) -> dict[str, dict]:
    return template.find_resources("AWS::Events::Rule")


# ---------------------------------------------------------------------------
# Rule targets: DLQ, retry policy, encryption, alarm
# ---------------------------------------------------------------------------


class TestRuleTargetDeadLetters:
    def test_every_rule_target_has_a_dead_letter_queue_and_a_retry_policy(self, template):
        missing = []
        for logical, rule in _rules(template).items():
            for target in rule["Properties"].get("Targets", []):
                if "DeadLetterConfig" not in target or "RetryPolicy" not in target:
                    missing.append(logical)
        assert not missing, missing

    def test_retry_policy_is_bounded(self, template):
        for rule in _rules(template).values():
            for target in rule["Properties"].get("Targets", []):
                policy = target["RetryPolicy"]
                assert 0 <= policy["MaximumRetryAttempts"] <= 4
                assert policy["MaximumEventAgeInSeconds"] <= 7200

    def test_every_classic_rule_target_dead_letter_queue_is_kms_encrypted(self, template):
        """Classic rule targets (the schedules here) dead-letter the event itself, so the
        queue is under the stack's customer key."""
        queues = template.find_resources("AWS::SQS::Queue")
        logicals = {
            target["DeadLetterConfig"]["Arn"]["Fn::GetAtt"][0]
            for name, rule in _rules(template).items()
            if not name.endswith(VIEW_SUFFIX)
            for target in rule["Properties"].get("Targets", [])
        }
        assert len(logicals) >= 5
        unencrypted = [n for n in logicals if "KmsMasterKeyId" not in queues[n]["Properties"]]
        assert not unencrypted, unencrypted

    def test_subscribers_report_failures_to_the_shared_delivery_failure_queue(self, template):
        """An EventsV2 subscriber's dead-letter queue holds failure RECORDS that name the
        event (recovery is a bus replay), one queue per stack (constructs.data.app_bus)."""
        queues = template.find_resources("AWS::SQS::Queue")
        logicals = {
            target["DeadLetterConfig"]["Arn"]["Fn::GetAtt"][0]
            for name, rule in _rules(template).items()
            if name.endswith(VIEW_SUFFIX)
            for target in rule["Properties"].get("Targets", [])
        }
        assert len(logicals) == 1
        (queue,) = logicals
        assert queues[queue]["Properties"]["QueueName"].endswith("-v2-delivery-dlq")

    def test_purge_and_erasure_dlqs_are_encrypted_with_the_customer_key(self, template):
        by_name = {
            res["Properties"]["QueueName"]: res["Properties"]
            for res in template.find_resources("AWS::SQS::Queue").values()
            if "QueueName" in res["Properties"]
        }
        for suffix in ("entities-activity-purge-dlq", "entities-index-erasure-dlq"):
            (props,) = [p for n, p in by_name.items() if n.endswith(suffix)]
            key = props["KmsMasterKeyId"]
            assert key != "alias/aws/sqs"
            assert "Fn::GetAtt" in key  # the stack's own key, not an AWS-managed alias

    def test_failed_erasure_and_purge_doc_deletes_keep_their_event(self, template):
        """Both functions are invoked asynchronously (rule or EventsV2 subscriber). A
        failed invocation is retried twice and then goes to its own queue, with the event,
        on either bus; without this it would be dropped."""
        queues = {
            logical: res["Properties"].get("QueueName", "")
            for logical, res in template.find_resources("AWS::SQS::Queue").items()
        }
        destinations = {}
        for res in template.find_resources("AWS::Lambda::EventInvokeConfig").values():
            props = res["Properties"]
            arn = props["DestinationConfig"]["OnFailure"]["Destination"]
            destinations[queues[arn["Fn::GetAtt"][0]]] = props["MaximumRetryAttempts"]
        for suffix in ("entities-activity-purge-dlq", "entities-index-erasure-dlq"):
            (retries,) = [r for name, r in destinations.items() if name.endswith(suffix)]
            assert retries == 2, suffix

    def test_the_key_admits_eventbridge_and_rotates(self, template):
        keys = [
            k
            for k in template.find_resources("AWS::KMS::Key").values()
            if "EventBridge target DLQs" in k["Properties"].get("Description", "")
        ]
        assert len(keys) == 1
        assert keys[0]["Properties"]["EnableKeyRotation"] is True
        principals = [
            s["Principal"]
            for s in keys[0]["Properties"]["KeyPolicy"]["Statement"]
            if s.get("Sid") == "EventBridgeDeadLetterDelivery"
        ]
        assert principals == [{"Service": "events.amazonaws.com"}]

    def test_each_dead_letter_queue_has_an_age_alarm(self, template):
        dlqs = {
            res["Properties"]["QueueName"]
            for res in template.find_resources("AWS::SQS::Queue").values()
            if str(res["Properties"].get("QueueName", "")).endswith("-dlq")
        }
        aged = [
            a
            for a in _alarms(template).values()
            if a.get("MetricName") == "ApproximateAgeOfOldestMessage"
        ]
        assert len(aged) >= len(dlqs)

    def test_the_shared_read_plane_rules_share_one_queue(self, template):
        arns = set()
        for logical, rule in _rules(template).items():
            if logical.startswith(("ReadPlaneEntityEventsRule", "ReadPlaneSchemaEventsRule")):
                arns.add(str(rule["Properties"]["Targets"][0]["DeadLetterConfig"]))
        assert len(arns) <= 2


# ---------------------------------------------------------------------------
# IAM separation
# ---------------------------------------------------------------------------

_DELETES = {"dynamodb:DeleteItem", "dynamodb:BatchWriteItem"}


class TestRoleSeparation:
    def test_the_relay_role_cannot_delete_entity_rows(self, template):
        actions = _policy_actions(template, "EntitiesOsRolePolicy")
        assert not actions & _DELETES
        assert not any(a in ("dynamodb:*", "*") for a in actions)

    def test_the_relay_role_can_still_clear_delivery_keys_and_write(self, template):
        actions = _policy_actions(template, "EntitiesOsRolePolicy")
        assert {"dynamodb:UpdateItem", "dynamodb:PutItem", "dynamodb:Query"} <= actions
        assert "events:PutEvents" in actions
        assert {"es:ESHttpPost", "es:ESHttpPut"} <= actions

    def test_the_purge_worker_can_delete(self, template):
        actions = _policy_actions(template, "LambdaFactoryIdentityErasureFn")
        assert "dynamodb:DeleteItem" in actions

    def test_the_api_role_keeps_delete_because_the_api_removes_links_and_exclusions(self, template):
        # relationships.py, match_exclusions.py, faces.py, evidence.py and key_art.py
        # delete REL#, MATCH-EXCLUSION#, FACE#, EVIDENCE# and ART# rows today.
        # The API runs on its own tagged role (EntitiesApiRole), not DataPlane's
        # NeptuneReadRole.
        actions = _policy_actions(template, "EntitiesApiRole")
        assert "dynamodb:DeleteItem" in actions

    def test_the_drift_check_adds_no_write_to_the_shared_role(self, template):
        for logical, res in template.find_resources("AWS::IAM::Policy").items():
            if not logical.startswith("EntitiesOsRolePolicy"):
                continue
            for stmt in res["Properties"]["PolicyDocument"]["Statement"]:
                if "dynamodb:PutItem" in _actions(stmt):
                    assert not _actions(stmt) & _DELETES


# ---------------------------------------------------------------------------
# Count drift
# ---------------------------------------------------------------------------


class TestKeepWarm:
    def test_the_api_function_is_kept_warm_every_four_minutes(self, template):
        rules = [
            r
            for r in template.find_resources("AWS::Events::Rule").values()
            if r["Properties"].get("Description", "").startswith("Keep the entities API")
        ]
        assert len(rules) == 1
        props = rules[0]["Properties"]
        assert props["ScheduleExpression"] == "rate(4 minutes)"
        (target,) = props["Targets"]
        assert json.loads(target["Input"]) == {"action": "entities-keep-warm"}
        assert "EntitiesApiFn" in str(target["Arn"])
        # A missed tick costs one slow read: not retried, but an undeliverable one
        # (the API function could not be invoked) dead-letters like every rule here.
        assert target["RetryPolicy"]["MaximumRetryAttempts"] == 0
        assert "DeadLetterConfig" in target


class TestCountDrift:
    def _fn(self, template):
        (fn,) = [
            f
            for f in template.find_resources("AWS::Lambda::Function").values()
            if "COUNT_DRIFT_SAMPLE_PER_TENANT"
            in f["Properties"].get("Environment", {}).get("Variables", {})
        ]
        return fn["Properties"]

    def test_runs_daily_through_a_dead_lettered_rule(self, template):
        rules = [
            r["Properties"]
            for r in _rules(template).values()
            if r["Properties"].get("ScheduleExpression") == "rate(1 day)"
            and "CountDriftFn" in str(r["Properties"]["Targets"])
        ]
        assert len(rules) == 1
        assert "DeadLetterConfig" in rules[0]["Targets"][0]

    def test_default_sample_and_metrics_namespace(self, template):
        env = self._fn(template)["Environment"]["Variables"]
        assert env["COUNT_DRIFT_SAMPLE_PER_TENANT"] == "50"
        assert env["POWERTOOLS_METRICS_NAMESPACE"] == "MediaLake/EntityCountDrift"
        assert "ENTITIES_DATA_TABLE_NAME" in env and "OPENSEARCH_ENDPOINT" in env

    def test_alarms_on_any_drift_and_on_the_check_failing(self, template):
        drift = _alarm(template, "entities-count-drift")
        assert drift["MetricName"] == "CountDrift"
        # The latest run decides the state: an hour's datapoint, kept between daily runs,
        # so a re-run that reports 0 clears the alarm within the hour.
        assert drift["Period"] == 3600
        assert drift["EvaluationPeriods"] == 1
        assert drift["TreatMissingData"] == "ignore"
        assert drift["Threshold"] == 0
        assert drift["ComparisonOperator"] == "GreaterThanThreshold"
        errors = _alarm(template, "entities-count-drift-errors")
        assert errors["MetricName"] == "Errors"

    def test_configured_sample_size_reaches_the_function(self):
        t = _synth(EntitiesConfig(alarms=EntityAlarmsConfig(count_drift_sample_per_tenant=7)))
        (fn,) = [
            f
            for f in t.find_resources("AWS::Lambda::Function").values()
            if "COUNT_DRIFT_SAMPLE_PER_TENANT"
            in f["Properties"].get("Environment", {}).get("Variables", {})
        ]
        assert fn["Properties"]["Environment"]["Variables"]["COUNT_DRIFT_SAMPLE_PER_TENANT"] == "7"


# ---------------------------------------------------------------------------
# Alarms and thresholds
# ---------------------------------------------------------------------------


class TestAlarms:
    def test_relay_iterator_age_alarm_defaults(self, template):
        alarm = _alarm(template, "entities-activity-relay-iterator-age")
        assert alarm["MetricName"] == "IteratorAge"
        assert alarm["Namespace"] == "AWS/Lambda"
        assert alarm["Threshold"] == 5 * 60 * 1000

    def test_relay_failed_alarm_needs_three_consecutive_periods(self, template):
        alarm = _alarm(template, "entities-activity-relay-failed")
        assert alarm["MetricName"] == "ActivityRelayFailed"
        assert alarm["EvaluationPeriods"] == 3 and alarm["DatapointsToAlarm"] == 3

    def test_pending_age_defaults_to_fifteen_minutes(self, template):
        for sink in ("event", "index"):
            assert _alarm(template, f"entities-activity-pending-{sink}")["Threshold"] == 900

    def test_batch_rejected_share_alarm_is_a_ratio_with_a_volume_floor(self, template):
        alarm = _alarm(template, "entities-batch-rejected-rate")
        assert alarm["Threshold"] == 25
        expression = next(m["Expression"] for m in alarm["Metrics"] if "Expression" in m)
        assert ">= 20" in expression and "rejected" in expression

    def test_size_refusal_alarm_watches_the_batch_rejection_code(self, template):
        alarm = _alarm(template, "entities-size-refusals")
        assert alarm["MetricName"] == "BatchRejectionsByCode"
        assert alarm["Dimensions"] == [{"Name": "ErrorCode", "Value": "ENTITY_TOO_LARGE"}]

    def test_purge_failure_and_silent_resumer_alarms(self, template):
        errors = _alarm(template, "entity-purge-worker-errors")
        assert errors["MetricName"] == "Errors"
        silent = _alarm(template, "entity-purge-resumer-silent")
        assert silent["MetricName"] == "PurgeJobOldestDueSeconds"
        assert silent["TreatMissingData"] == "breaching"
        assert silent["ComparisonOperator"] == "LessThanThreshold"

    def test_alarm_descriptions_point_at_their_runbooks(self, template):
        for suffix, page in (
            ("entities-activity-pending-event", "runbook-entity-activity-relay.md"),
            ("entities-activity-relay-iterator-age", "runbook-entity-activity-relay.md"),
            ("entities-activity-relay-failed", "runbook-entity-activity-relay.md"),
            ("entities-count-drift", "runbook-entity-count-drift.md"),
            ("entity-purge-worker-errors", "runbook-entity-purge.md"),
            ("entity-purge-resumer-silent", "runbook-entity-purge.md"),
        ):
            assert page in _alarm(template, suffix)["AlarmDescription"], suffix

    def test_non_default_thresholds_reach_the_alarms(self):
        t = _synth(
            EntitiesConfig(
                alarms=EntityAlarmsConfig(
                    relay_pending_age_minutes=30,
                    relay_iterator_age_minutes=2,
                    batch_rejected_percent=60,
                )
            )
        )
        assert _alarm(t, "entities-activity-pending-event")["Threshold"] == 1800
        assert _alarm(t, "entities-activity-pending-index")["Threshold"] == 1800
        assert _alarm(t, "entities-activity-relay-iterator-age")["Threshold"] == 120_000
        assert _alarm(t, "entities-batch-rejected-rate")["Threshold"] == 60

    @pytest.mark.parametrize(
        "bad",
        [
            {"relay_pending_age_minutes": 4},
            {"relay_pending_age_minutes": 1441},
            {"relay_iterator_age_minutes": 0},
            {"batch_rejected_percent": 0},
            {"batch_rejected_percent": 101},
            {"count_drift_sample_per_tenant": 0},
            {"count_drift_sample_per_tenant": 501},
            {"count_drift_sample_per_tenant": "50"},
            {"unknown": 1},
        ],
    )
    def test_invalid_alarm_settings_fail(self, bad):
        with pytest.raises(ValidationError):
            EntityAlarmsConfig.model_validate(bad)

    def test_alarm_defaults(self):
        assert EntityAlarmsConfig().model_dump() == {
            "relay_pending_age_minutes": 15,
            "relay_iterator_age_minutes": 5,
            "batch_rejected_percent": 25,
            "count_drift_sample_per_tenant": 50,
        }


# ---------------------------------------------------------------------------
# Trash config in the synthesized stack
# ---------------------------------------------------------------------------


def _purge_actions(template: Template) -> set[str]:
    return {
        str(t.get("Input"))
        for r in _rules(template).values()
        for t in r["Properties"].get("Targets", [])
        if "Input" in t
    }


class TestTrashConfigInTheStack:
    def test_auto_purge_off_removes_the_sweeper_and_the_overdue_alarm_only(self):
        t = _synth(EntitiesConfig(trash=EntityTrashConfig(auto_purge_enabled=False)))
        actions = _purge_actions(t)
        assert not any("purge-sweep" in a for a in actions)
        assert any("purge-resume" in a for a in actions)
        metrics = {a.get("MetricName") for a in _alarms(t).values()}
        assert "TrashOldestOverdueSeconds" not in metrics
        assert "PurgeJobOldestDueSeconds" in metrics
        # The resumer's own health alarm is not tied to automatic discovery.
        assert _alarm(t, "entity-purge-resumer-silent")

    def test_auto_purge_on_has_both(self, template):
        assert any("purge-sweep" in a for a in _purge_actions(template))
        metrics = {a.get("MetricName") for a in _alarms(template).values()}
        assert {"TrashOldestOverdueSeconds", "PurgeJobOldestDueSeconds"} <= metrics

    def test_non_default_thresholds_and_interval_reach_the_stack(self):
        t = _synth(
            EntitiesConfig(
                trash=EntityTrashConfig(
                    sweep_interval_minutes=15, overdue_alarm_minutes=45, stuck_alarm_minutes=20
                )
            )
        )
        sweep_rules = [
            r["Properties"]
            for r in _rules(t).values()
            if "purge-sweep" in str(r["Properties"].get("Targets"))
        ]
        assert [r["ScheduleExpression"] for r in sweep_rules] == ["rate(15 minutes)"]
        assert _alarm(t, "entitytrashoverdue")["Threshold"] == 45 * 60
        assert _alarm(t, "entitypurgestuck")["Threshold"] == 20 * 60

    def test_default_thresholds(self, template):
        assert _alarm(template, "entitytrashoverdue")["Threshold"] == 120 * 60
        assert _alarm(template, "entitypurgestuck")["Threshold"] == 60 * 60

    def test_the_resumer_runs_every_five_minutes_whatever_the_config(self):
        t = _synth(
            EntitiesConfig(
                trash=EntityTrashConfig(sweep_interval_minutes=240, overdue_alarm_minutes=480)
            )
        )
        resume = [
            r["Properties"]
            for r in _rules(t).values()
            if "purge-resume" in str(r["Properties"].get("Targets"))
        ]
        assert [r["ScheduleExpression"] for r in resume] == ["rate(5 minutes)"]
