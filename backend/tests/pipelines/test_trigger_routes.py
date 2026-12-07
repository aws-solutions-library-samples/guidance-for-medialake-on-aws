"""Pipeline trigger routes on EventsV2 and EventBridge Scheduler.

Pins the runtime behaviour the design (eventsv2-fifo-event-fabric, P1-P5) relies on:

* subscribers are UNORDERED, target the STANDARD trigger queue, carry
  the platform retry/DLQ/logging defaults, and filter on the unchanged pattern;
* ``ensure_subscriber`` is idempotent: no call when nothing changed, an in-place
  update only when the filter changed, a replacement replayed from the deploy start
  only when the target changed;
* the bus's one-create-or-delete-at-a-time rule is waited out, within a budget;
* schedules are upserts in the CDK group, carry the timezone, and every fire's body
  is unique (the trigger hashes the body into the execution name);
* the provisioner and deploy worker dispatch on the route ARN's kind, delete routes
  the new deploy no longer uses, and fix defect P-1 (``cron_expression``).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError
from domain.models import TriggerConfig, TriggerRuleSpec
from infra.provisioner import PipelineProvisioner, scheduled_trigger_message
from infra.trigger_routes import (
    MIN_REPLAY_LAG,
    TriggerRouteConfig,
    TriggerRouteError,
    TriggerRoutes,
    replay_start,
    route_kind,
    split_schedule_arn,
    trigger_route_config_from_env,
)

BUS = "arn:aws:events:us-east-1:123456789012:event-busv2/mlake-dev-events/abcdefghijklmnopqrstuvwxy"
ROLE = "arn:aws:iam::123456789012:role/mlake-dev-trigger-delivery"
DLQ = "arn:aws:sqs:us-east-1:123456789012:mlake-dev-pipe-trigger-route-dlq"
QUEUE = "arn:aws:sqs:us-east-1:123456789012:mlake-dev-pipe-abc-trigger"
SUB = "arn:aws:events:us-east-1:123456789012:subscriber/mlake-dev-pipe-rule-abc-0/zzzzzzzzzzzzzzzzzzzzzzzzz"
SCHED = "arn:aws:scheduler:us-east-1:123456789012:schedule/mlake-dev-pipelines/mlake-dev-pipe-rule-abc-0"
PATTERN = {"source": ["media-lake.assets"], "detail": {"tenant_id": ["t-1"]}}


def _err(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "Op")


def _config(**overrides) -> TriggerRouteConfig:
    values = {
        "event_bus_arn": BUS,
        "delivery_role_arn": ROLE,
        "dlq_arn": DLQ,
        "schedule_group": "mlake-dev-pipelines",
    }
    values.update(overrides)
    return TriggerRouteConfig(**values)


def _routes(v2=None, scheduler=None, **config) -> TriggerRoutes:
    v2 = v2 or MagicMock()
    if not isinstance(v2.list_subscribers.return_value, dict):
        v2.list_subscribers.return_value = {"Subscribers": []}
    return TriggerRoutes(
        _config(**config),
        region="us-east-1",
        eventsv2_client=v2,
        scheduler_client=scheduler or MagicMock(),
        sleep=lambda _s: None,
    )


def _existing(v2: MagicMock, *, target=QUEUE, pattern=PATTERN) -> None:
    v2.list_subscribers.return_value = {
        "Subscribers": [{"Name": "mlake-dev-pipe-rule-abc-0", "SubscriberArn": SUB}]
    }
    v2.describe_subscriber.return_value = {
        "SubscriberArn": SUB,
        "InvokeConfiguration": {"TargetArn": target, "RoleArn": ROLE},
        "FilterConfiguration": {"Filters": [{"Scope": "DATA", "Pattern": json.dumps(pattern)}]},
    }


class TestRouteKinds:
    @pytest.mark.parametrize(
        ("arn", "kind"),
        [
            (SUB, "subscriber"),
            (SCHED, "schedule"),
            ("arn:aws:events:us-east-1:1:rule/mlake-dev-events/r", "rule"),
            ("arn:aws:events:us-east-1:1:rule/r", "rule"),
        ],
    )
    def test_route_kind(self, arn, kind):
        assert route_kind(arn) == kind

    def test_split_schedule_arn(self):
        assert split_schedule_arn(SCHED) == ("mlake-dev-pipelines", "mlake-dev-pipe-rule-abc-0")

    def test_config_from_env(self):
        config = trigger_route_config_from_env(
            {
                "EVENT_BUS_ARN": BUS,
                "PIPELINE_TRIGGER_DELIVERY_ROLE_ARN": ROLE,
                "PIPELINE_SCHEDULE_GROUP": "g",
            }
        )
        assert config.subscribers_enabled and config.scheduler_enabled

    def test_classic_bus_arn_does_not_enable_subscribers(self):
        config = _config(event_bus_arn="arn:aws:events:us-east-1:1:event-bus/mlake-dev-events")
        assert not config.subscribers_enabled


class TestEnsureSubscriber:
    def test_creates_an_unordered_subscriber_on_the_standard_queue(self):
        v2 = MagicMock()
        v2.list_subscribers.return_value = {"Subscribers": []}
        v2.create_subscriber.return_value = {"SubscriberArn": SUB}
        arn = _routes(v2).ensure_subscriber(
            name="mlake-dev-pipe-rule-abc-0",
            event_pattern=PATTERN,
            queue_arn=QUEUE,
            tags={"PipelineId": "abc"},
        )
        assert arn == SUB
        kwargs = v2.create_subscriber.call_args.kwargs
        assert kwargs["Type"] == "UNORDERED"
        assert kwargs["EventBusArn"] == BUS
        assert kwargs["InvokeConfiguration"] == {"TargetArn": QUEUE, "RoleArn": ROLE}
        assert "SqsParameters" not in kwargs["InvokeConfiguration"]  # standard queue
        assert kwargs["RetryPolicy"]["MaxRetryAttempts"] == 185
        assert kwargs["RetryPolicy"]["MaxEventAgeInSeconds"] == 86_400
        assert kwargs["OnFailureConfiguration"] == {"Arn": DLQ}
        (flt,) = kwargs["FilterConfiguration"]["Filters"]
        assert flt["Scope"] == "DATA" and json.loads(flt["Pattern"]) == PATTERN
        assert "StartingPosition" not in kwargs  # LATEST for a new route
        assert kwargs["Tags"] == {"PipelineId": "abc"}

    def test_unchanged_subscriber_is_left_alone(self):
        v2 = MagicMock()
        _existing(v2)
        assert (
            _routes(v2).ensure_subscriber(
                name="mlake-dev-pipe-rule-abc-0", event_pattern=PATTERN, queue_arn=QUEUE
            )
            == SUB
        )
        v2.create_subscriber.assert_not_called()
        v2.update_subscriber.assert_not_called()
        v2.delete_subscriber.assert_not_called()

    def test_a_reordered_but_equal_pattern_is_not_a_change(self):
        """Filter edits are budgeted at 24 per day; key order must not spend one."""
        v2 = MagicMock()
        _existing(v2, pattern={"detail": {"tenant_id": ["t-1"]}, "source": ["media-lake.assets"]})
        _routes(v2).ensure_subscriber(
            name="mlake-dev-pipe-rule-abc-0", event_pattern=PATTERN, queue_arn=QUEUE
        )
        v2.update_subscriber.assert_not_called()

    def test_changed_filter_updates_in_place(self):
        v2 = MagicMock()
        _existing(v2, pattern={"source": ["media-lake.other"]})
        _routes(v2).ensure_subscriber(
            name="mlake-dev-pipe-rule-abc-0", event_pattern=PATTERN, queue_arn=QUEUE
        )
        v2.update_subscriber.assert_called_once()
        v2.create_subscriber.assert_not_called()
        v2.delete_subscriber.assert_not_called()

    def test_changed_target_replaces_and_replays_from_the_deploy_start(self):
        v2 = MagicMock()
        _existing(v2, target="arn:aws:sqs:us-east-1:123456789012:old-queue")
        v2.create_subscriber.return_value = {"SubscriberArn": SUB + "2"}
        started = datetime(2026, 11, 11, 12, 0, tzinfo=UTC)
        _routes(v2).ensure_subscriber(
            name="mlake-dev-pipe-rule-abc-0",
            event_pattern=PATTERN,
            queue_arn=QUEUE,
            replay_from=started,
        )
        v2.delete_subscriber.assert_called_once_with(SubscriberArn=SUB)
        kwargs = v2.create_subscriber.call_args.kwargs
        assert kwargs["StartingPosition"] == "POINT_IN_TIME"
        assert kwargs["PointInTimeConfiguration"] == {
            "PointType": "TIMESTAMP",
            "StartingPoint": started,
        }

    def test_a_new_subscriber_starts_at_latest_even_with_a_deploy_start(self):
        """Regression (test deployment): every new trigger was created POINT_IN_TIME (a replay), and
        importing a package of pipelines hit the bus's concurrent-replay limit."""
        v2 = MagicMock()
        v2.list_subscribers.return_value = {"Subscribers": []}
        v2.create_subscriber.return_value = {"SubscriberArn": SUB}
        _routes(v2).ensure_subscriber(
            name="mlake-dev-pipe-rule-abc-0",
            event_pattern=PATTERN,
            queue_arn=QUEUE,
            replay_from=datetime(2026, 11, 11, 12, 0, tzinfo=UTC),
        )
        kwargs = v2.create_subscriber.call_args.kwargs
        assert "PointInTimeConfiguration" not in kwargs
        assert kwargs.get("StartingPosition", "LATEST") == "LATEST"

    def test_a_fresh_replay_start_is_pulled_back_past_the_service_minimum(self):
        """Regression (test deployment): a deploy passes its own start time, seconds old, and
        CreateSubscriber rejects it ("StartingPoint must be at least 5 minutes in
        the past")."""
        v2 = MagicMock()
        _existing(v2, target="arn:aws:sqs:us-east-1:123456789012:old-queue")
        v2.create_subscriber.return_value = {"SubscriberArn": SUB + "2"}
        before = datetime.now(UTC)
        _routes(v2).ensure_subscriber(
            name="mlake-dev-pipe-rule-abc-0",
            event_pattern=PATTERN,
            queue_arn=QUEUE,
            replay_from=before - timedelta(seconds=20),
        )
        point = v2.create_subscriber.call_args.kwargs["PointInTimeConfiguration"]["StartingPoint"]
        assert point <= before - timedelta(minutes=5)


class TestReplayStart:
    def test_an_old_start_is_kept(self):
        now = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
        old = now - timedelta(hours=1)
        assert replay_start(old, now) == old

    def test_a_recent_start_moves_back_to_the_minimum_lag(self):
        now = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
        assert replay_start(now - timedelta(seconds=5), now) == now - MIN_REPLAY_LAG

    def test_the_minimum_lag_exceeds_the_service_floor(self):
        assert timedelta(minutes=5) < MIN_REPLAY_LAG

    def test_waits_out_the_bus_create_delete_slot(self):
        v2 = MagicMock()
        v2.list_subscribers.return_value = {"Subscribers": []}
        v2.create_subscriber.side_effect = [
            _err("ConcurrentModificationException"),
            _err("ConcurrentModificationException"),
            {"SubscriberArn": SUB},
        ]
        assert (
            _routes(v2).ensure_subscriber(name="n", event_pattern=PATTERN, queue_arn=QUEUE) == SUB
        )
        assert v2.create_subscriber.call_count == 3

    def test_gives_up_after_the_budget(self, monkeypatch):
        import infra.trigger_routes as tr

        monkeypatch.setattr(tr, "SERIALISATION_BUDGET_SECONDS", 0.0)
        v2 = MagicMock()
        v2.list_subscribers.return_value = {"Subscribers": []}
        v2.create_subscriber.side_effect = _err("ConcurrentModificationException")
        with pytest.raises(TriggerRouteError) as exc:
            _routes(v2).ensure_subscriber(name="n", event_pattern=PATTERN, queue_arn=QUEUE)
        assert exc.value.code == "PIPE_SUBSCRIBER_CREATE"

    def test_losing_a_create_race_adopts_the_winner(self):
        v2 = MagicMock()
        v2.list_subscribers.side_effect = [
            {"Subscribers": []},
            {"Subscribers": [{"Name": "n", "SubscriberArn": SUB}]},
        ]
        v2.describe_subscriber.return_value = {"SubscriberArn": SUB}
        v2.create_subscriber.side_effect = _err("ResourceAlreadyExistsException")
        assert (
            _routes(v2).ensure_subscriber(name="n", event_pattern=PATTERN, queue_arn=QUEUE) == SUB
        )

    def test_name_prefix_matches_are_not_the_subscriber(self):
        v2 = MagicMock()
        v2.list_subscribers.return_value = {
            "Subscribers": [{"Name": "mlake-dev-pipe-rule-abc-01", "SubscriberArn": SUB}]
        }
        assert _routes(v2).find_subscriber("mlake-dev-pipe-rule-abc-0") is None

    def test_delete_of_a_missing_subscriber_is_false(self):
        v2 = MagicMock()
        v2.delete_subscriber.side_effect = _err("ResourceNotFoundException")
        assert _routes(v2).delete_subscriber(SUB) is False

    def test_count_pages(self):
        v2 = MagicMock()
        v2.list_subscribers.side_effect = [
            {"Subscribers": [{}, {}], "NextToken": "t"},
            {"Subscribers": [{}]},
        ]
        assert _routes(v2).count_subscribers() == 3


class TestSchedules:
    def test_creates_in_the_group_with_timezone_and_dlq(self):
        scheduler = MagicMock()
        scheduler.create_schedule.return_value = {"ScheduleArn": SCHED}
        arn = _routes(scheduler=scheduler).ensure_schedule(
            name="mlake-dev-pipe-rule-abc-0",
            expression="cron(0 12 * * ? *)",
            timezone="Europe/London",
            queue_arn=QUEUE,
            message={"k": "v"},
        )
        assert arn == SCHED
        kwargs = scheduler.create_schedule.call_args.kwargs
        assert kwargs["GroupName"] == "mlake-dev-pipelines"
        assert kwargs["ScheduleExpressionTimezone"] == "Europe/London"
        assert kwargs["Target"]["Arn"] == QUEUE and kwargs["Target"]["RoleArn"] == ROLE
        assert kwargs["Target"]["DeadLetterConfig"] == {"Arn": DLQ}
        assert kwargs["State"] == "ENABLED"

    def test_existing_schedule_is_updated(self):
        scheduler = MagicMock()
        scheduler.create_schedule.side_effect = _err("ConflictException")
        scheduler.update_schedule.return_value = {"ScheduleArn": SCHED}
        routes = _routes(scheduler=scheduler)
        assert (
            routes.ensure_schedule(
                name="n", expression="rate(1 hour)", timezone=None, queue_arn=QUEUE, message={}
            )
            == SCHED
        )
        assert "ScheduleExpressionTimezone" not in scheduler.update_schedule.call_args.kwargs

    def test_disabled_schedule(self):
        scheduler = MagicMock()
        scheduler.create_schedule.return_value = {"ScheduleArn": SCHED}
        _routes(scheduler=scheduler).ensure_schedule(
            name="n",
            expression="rate(1 hour)",
            timezone=None,
            queue_arn=QUEUE,
            message={},
            enabled=False,
        )
        assert scheduler.create_schedule.call_args.kwargs["State"] == "DISABLED"

    def test_delete_uses_the_group_in_the_arn(self):
        scheduler = MagicMock()
        _routes(scheduler=scheduler).delete_schedule(SCHED)
        scheduler.delete_schedule.assert_called_once_with(
            Name="mlake-dev-pipe-rule-abc-0", GroupName="mlake-dev-pipelines"
        )

    def test_every_fire_has_a_unique_body(self):
        """The trigger hashes the body into the execution name; a static body collides."""
        message = scheduled_trigger_message(pipeline_id="p", tenant_id="t", payload={"a": 1})
        assert message["id"] == "<aws.scheduler.execution-id>"
        assert message["time"] == "<aws.scheduler.scheduled-time>"
        assert message["detail"]["tenant_id"] == "t"
        assert message["detail"]["pipeline_id"] == "p"
        assert message["detail"]["payload_override"] == {"a": 1}
        envelope = message["detail"]["envelope"]
        assert envelope["schema"] == "trigger-output/3"
        assert envelope["origin"]["kind"] == "schedule"
        assert envelope["params"] == {"a": 1}
        assert envelope["subjects"] == []
        assert message["source"] == "aws.events" and message["detail-type"] == "Scheduled Event"


def _provisioner(routes) -> PipelineProvisioner:
    p = PipelineProvisioner(
        region="us-east-1",
        account_id="123456789012",
        sfn_client=MagicMock(),
        lambda_client=MagicMock(),
        iam_client=MagicMock(),
        sqs_client=MagicMock(),
        events_client=MagicMock(),
        s3_client=MagicMock(),
        logs_client=MagicMock(),
        resource_prefix="mlake",
        environment="dev",
        trigger_routes=routes,
    )
    p._sqs.create_queue.return_value = {"QueueUrl": "https://sqs/queue"}
    p._sqs.get_queue_attributes.return_value = {"Attributes": {"QueueArn": QUEUE}}
    p._events.list_targets_by_rule.return_value = {"Targets": []}
    p._events.put_rule.return_value = {"RuleArn": "arn:aws:events:us-east-1:1:rule/b/r"}
    return p


class TestProvisionerRoutes:
    def _routes(self):
        routes = MagicMock()
        routes.config = _config()
        routes.ensure_subscriber.return_value = SUB
        routes.ensure_schedule.return_value = SCHED
        return routes

    def test_event_and_schedule_triggers_become_subscribers_and_schedules(self):
        routes = self._routes()
        p = _provisioner(routes)
        triggers = [
            TriggerConfig(
                trigger_type="eventbridge",
                rules=[
                    TriggerRuleSpec(rule_id="c1", event_pattern=PATTERN),
                    TriggerRuleSpec(rule_id="c2", event_pattern=PATTERN),
                ],
            ),
            TriggerConfig(
                trigger_type="eventbridge",
                schedule_expression="cron(0 12 * * ? *)",
                schedule_timezone="Asia/Tokyo",
            ),
        ]
        started = datetime(2026, 11, 11, tzinfo=UTC)
        result = p.create_trigger_resources(
            "pipe-001", triggers, "mlake-dev-events", "sfn", tenant_id="t-1", replay_from=started
        )
        assert result.rule_arns_by_trigger == [[SUB, SUB], [SCHED]]
        assert routes.ensure_subscriber.call_count == 2
        assert routes.ensure_subscriber.call_args.kwargs["replay_from"] == started
        sched = routes.ensure_schedule.call_args.kwargs
        assert sched["timezone"] == "Asia/Tokyo"
        assert sched["message"]["detail"]["tenant_id"] == "t-1"
        p._events.put_rule.assert_not_called()
        # Subscribers/schedules deliver as the role: no queue policy is written.
        p._sqs.set_queue_attributes.assert_not_called()

    def test_a_pattern_that_matches_a_classic_produced_event_stays_a_classic_rule(self):
        """Connector functions publish ObjectIngested to the classic bus only; a
        subscriber would never fire (the bridge forwards V2 to classic only)."""
        routes = self._routes()
        p = _provisioner(routes)
        connector = {
            "source": ["media-lake.connectors"],
            "detail-type": ["ObjectIngested"],
            "detail": {"tenant_id": ["t-1"]},
        }
        result = p.create_trigger_resources(
            "pipe-001",
            [
                TriggerConfig(
                    trigger_type="eventbridge",
                    rules=[
                        TriggerRuleSpec(rule_id="c1", event_pattern=connector),
                        TriggerRuleSpec(rule_id="c2", event_pattern=PATTERN),
                    ],
                )
            ],
            "mlake-dev-events",
            "sfn",
        )
        (group,) = result.rule_arns_by_trigger
        assert [route_kind(a) for a in group] == ["rule", "subscriber"]
        assert routes.ensure_subscriber.call_count == 1
        assert json.loads(p._events.put_rule.call_args.kwargs["EventPattern"]) == connector
        # The classic rule still needs its queue policy.
        p._sqs.set_queue_attributes.assert_called_once()

    def test_a_disabled_pipeline_creates_its_schedule_disabled(self):
        routes = self._routes()
        p = _provisioner(routes)
        p.create_trigger_resources(
            "pipe-001",
            [TriggerConfig(trigger_type="eventbridge", schedule_expression="rate(1 hour)")],
            "bus",
            "sfn",
            enabled=False,
        )
        assert routes.ensure_schedule.call_args.kwargs["enabled"] is False

    def test_without_routes_everything_stays_classic(self):
        p = _provisioner(None)
        result = p.create_trigger_resources(
            "pipe-001",
            [TriggerConfig(trigger_type="eventbridge", event_pattern=PATTERN)],
            "mlake-dev-events",
            "sfn",
        )
        assert route_kind(result.rule_arns[0]) == "rule"
        p._sqs.set_queue_attributes.assert_called_once()

    def test_delete_trigger_route_dispatches_on_kind(self):
        routes = self._routes()
        p = _provisioner(routes)
        p.delete_trigger_route(SUB)
        p.delete_trigger_route(SCHED)
        p.delete_trigger_route("arn:aws:events:us-east-1:1:rule/mlake-dev-events/r")
        routes.delete_subscriber.assert_called_once_with(SUB)
        routes.delete_schedule.assert_called_once_with(SCHED)
        p._events.delete_rule.assert_called_once_with(Name="r", EventBusName="mlake-dev-events")

    def test_a_subscriber_without_a_route_client_is_an_error_not_a_skip(self):
        with pytest.raises(TriggerRouteError):
            _provisioner(None).delete_trigger_route(SUB)


class TestDeployWorkerRoutes:
    """Deploy-worker helpers: migration detection, superseded routes, defect P-1."""

    @staticmethod
    def _manifest(*arns):
        trig = SimpleNamespace(
            trigger_type="eventbridge", rule_arns=list(arns), all_rule_arns=lambda: list(arns)
        )
        return SimpleNamespace(triggers={"t": trig})

    def test_classic_routes_need_migration_when_routes_are_wired(self):
        from workers.deploy_pipeline.handler import _routes_need_migration

        provisioner = SimpleNamespace(_routes=SimpleNamespace(config=_config()))
        classic = self._manifest("arn:aws:events:us-east-1:1:rule/b/r")
        assert _routes_need_migration(provisioner, classic) is True
        assert _routes_need_migration(provisioner, self._manifest(SUB)) is False
        assert _routes_need_migration(SimpleNamespace(_routes=None), classic) is False
        # Scheduler alone (no EventsV2 in the Region): classic event rules stay.
        scheduler_only = SimpleNamespace(_routes=SimpleNamespace(config=_config(event_bus_arn="")))
        assert _routes_need_migration(scheduler_only, classic) is False

    def test_a_classic_rule_that_must_stay_classic_is_not_a_migration(self):
        """Otherwise every redeploy of a connector-triggered pipeline would be forced."""
        from workers.deploy_pipeline.handler import _routes_need_migration

        provisioner = SimpleNamespace(_routes=SimpleNamespace(config=_config()))
        classic = self._manifest("arn:aws:events:us-east-1:1:rule/b/r")
        connector = TriggerConfig(
            trigger_type="eventbridge",
            event_pattern={"source": ["media-lake.connectors"], "detail-type": ["ObjectIngested"]},
        )
        movable = TriggerConfig(trigger_type="eventbridge", event_pattern=PATTERN)
        assert _routes_need_migration(provisioner, classic, [connector]) is False
        assert _routes_need_migration(provisioner, classic, [movable]) is True
        # Mixed: the movable one already has its subscriber.
        mixed = self._manifest("arn:aws:events:us-east-1:1:rule/b/r", SUB)
        assert _routes_need_migration(provisioner, mixed, [connector, movable]) is False

    def test_superseded_routes_are_deleted_and_failures_do_not_raise(self):
        from workers.deploy_pipeline.handler import _delete_superseded_routes

        old_rule = "arn:aws:events:us-east-1:1:rule/b/r"
        provisioner = MagicMock()
        provisioner.delete_trigger_route.side_effect = [RuntimeError("boom"), True]
        _delete_superseded_routes(
            provisioner,
            previous=self._manifest(old_rule, SUB, SCHED),
            current_route_arns={SUB},
            pipeline_id="p",
        )
        deleted = [c.args[0] for c in provisioner.delete_trigger_route.call_args_list]
        assert deleted == [old_rule, SCHED]

    def test_schedule_trigger_reads_cron_expression(self):
        """Defect P-1: the node manifest names it cron_expression, not schedule_expression."""
        from workers.deploy_pipeline.handler import _node_to_trigger_config

        node = SimpleNamespace(
            node_type="schedule-trigger",
            instance_id="n1",
            configuration={
                "cron_expression": "cron(0 12 * * ? *)",
                "timezone": "Europe/Paris",
                "enabled": False,
                "payload_override": {"x": 1},
            },
        )
        config = _node_to_trigger_config(node, pipeline_id="p", tenant_id="t")
        assert config.schedule_expression == "cron(0 12 * * ? *)"
        assert config.schedule_timezone == "Europe/Paris"
        assert config.schedule_enabled is False
        assert config.schedule_payload == {"x": 1}
        assert config.rule_specs() == []

    def test_quota_counts_subscribers_on_eventsv2(self, monkeypatch):
        import workers.deploy_pipeline.handler as h

        monkeypatch.setattr(h, "EVENTSV2_SUBSCRIBERS_PER_BUS_QUOTA", 10)
        routes = SimpleNamespace(
            config=_config(), count_subscribers=lambda: 8, **{"event_bus_arn": BUS}
        )
        node = SimpleNamespace(
            node_type="service-event-trigger",
            instance_id="n",
            configuration={"event_pattern": PATTERN},
        )
        err = h._validate_rule_quota(
            None,
            event_bus_name="",
            trigger_nodes=[node],
            pipeline_id="p",
            tenant_id="t",
            routes=routes,
        )
        assert err is not None and "subscribers" in str(err)


def test_subscribers_deliver_the_classic_envelope_and_match_the_cdk_expression():
    import ast
    from pathlib import Path

    from infra.trigger_routes import ENVELOPE_JSONATA, ENVELOPE_TRANSFORMER

    src = (Path(__file__).resolve().parents[3] / "infra/constants/_events.py").read_text()
    (node,) = [
        n
        for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.AnnAssign) and getattr(n.target, "id", "") == "ENVELOPE_JSONATA"
    ]
    assert ast.literal_eval(node.value) == ENVELOPE_JSONATA
    assert ENVELOPE_TRANSFORMER == {
        "Type": "JSONATA",
        "JsonataConfiguration": {"Expression": ENVELOPE_JSONATA},
    }


def test_a_new_subscriber_carries_the_envelope_transformer():
    from infra.trigger_routes import ENVELOPE_TRANSFORMER

    v2 = MagicMock()
    v2.get_paginator.return_value.paginate.return_value = [{"Subscribers": []}]
    v2.list_subscribers.return_value = {"Subscribers": []}
    v2.create_subscriber.return_value = {"SubscriberArn": SUB}
    _routes(v2).ensure_subscriber(name="n", event_pattern=PATTERN, queue_arn=QUEUE)
    assert v2.create_subscriber.call_args.kwargs["Transformer"] == ENVELOPE_TRANSFORMER


def test_the_trigger_worker_reads_a_scheduler_fire():
    """A Scheduler fire substitutes the placeholders per run: the worker resolves
    the tenant from the detail and names every fire's execution differently."""
    from pipelines.workers.trigger.handler import (
        _identify_trigger_source,
        _resolve_tenant_id,
        generate_execution_name,
    )

    template = scheduled_trigger_message(pipeline_id="p-1", tenant_id="t-1", payload={"a": 1})

    def fire(execution_id: str, at: str) -> dict:
        body = json.loads(json.dumps(template))
        body["id"], body["time"] = execution_id, at
        return body

    first = fire("e-1", "2026-11-12T00:00:00Z")
    second = fire("e-2", "2026-11-12T01:00:00Z")
    assert _resolve_tenant_id(first) == "t-1"
    assert _identify_trigger_source(first) == "aws.events/Scheduled Event"
    assert generate_execution_name("p-1", first) != generate_execution_name("p-1", second)
    assert generate_execution_name("p-1", first) == generate_execution_name(
        "p-1", fire("e-1", "2026-11-12T00:00:00Z")
    )
    # Regression (test deployment, 2026-11-13): every fire was refused at the envelope gate
    # ("envelope is not trigger-output/3"), so no scheduled run ever started.
    from shared_utilities.trigger_envelope import parse_envelope

    assert parse_envelope(first["detail"]["envelope"])["origin"]["kind"] == "schedule"


FIFO_QUEUE = "arn:aws:sqs:us-east-1:123456789012:mlake-dev-pipe-abc-trigger.fifo"


def test_an_ordered_trigger_is_a_fifo_subscriber_grouped_by_the_event_group():
    """on EventsV2: an ordered trigger is a FIFO subscriber
    to the pipeline's FIFO queue, grouped by the publisher's EventGroupId."""
    from infra.trigger_routes import SQS_DEDUP_FROM_EVENT, SQS_GROUP_FROM_EVENT

    v2 = MagicMock()
    v2.list_subscribers.return_value = {"Subscribers": []}
    v2.create_subscriber.return_value = {"SubscriberArn": SUB}
    _routes(v2).ensure_subscriber(
        name="mlake-dev-pipe-rule-abc-0", event_pattern=PATTERN, queue_arn=FIFO_QUEUE, fifo=True
    )
    kwargs = v2.create_subscriber.call_args.kwargs
    assert kwargs["Type"] == "FIFO"
    assert kwargs["InvokeConfiguration"] == {
        "TargetArn": FIFO_QUEUE,
        "RoleArn": ROLE,
        "SqsParameters": {
            "MessageGroupId": SQS_GROUP_FROM_EVENT,
            "MessageDeduplicationId": SQS_DEDUP_FROM_EVENT,
        },
    }
    assert "StartingPosition" not in kwargs


def test_a_subscriber_of_the_other_type_is_replaced_from_the_deploy_start():
    """Type is create-only: an UNORDERED subscriber on the standard queue (the merge-era
    route of an ordered trigger) is replaced by a FIFO one, replaying from the deploy."""
    v2 = MagicMock()
    _existing(v2, target=FIFO_QUEUE)
    v2.describe_subscriber.return_value["Type"] = "UNORDERED"
    v2.create_subscriber.return_value = {"SubscriberArn": SUB + "2"}
    started = datetime(2026, 11, 1, tzinfo=UTC)
    arn = _routes(v2).ensure_subscriber(
        name="mlake-dev-pipe-rule-abc-0",
        event_pattern=PATTERN,
        queue_arn=FIFO_QUEUE,
        replay_from=started,
        fifo=True,
    )
    assert arn == SUB + "2"
    v2.delete_subscriber.assert_called_once_with(SubscriberArn=SUB)
    kwargs = v2.create_subscriber.call_args.kwargs
    assert kwargs["Type"] == "FIFO"
    assert kwargs["StartingPosition"] == "POINT_IN_TIME"


def test_a_fifo_subscriber_of_the_right_type_and_target_is_kept():
    v2 = MagicMock()
    _existing(v2, target=FIFO_QUEUE)
    v2.describe_subscriber.return_value["Type"] = "FIFO"
    arn = _routes(v2).ensure_subscriber(
        name="mlake-dev-pipe-rule-abc-0", event_pattern=PATTERN, queue_arn=FIFO_QUEUE, fifo=True
    )
    assert arn == SUB
    v2.delete_subscriber.assert_not_called()
    v2.create_subscriber.assert_not_called()


def test_the_fifo_sqs_keys_match_the_cdk_expressions():
    import ast
    from pathlib import Path

    from infra.trigger_routes import SQS_DEDUP_FROM_EVENT, SQS_GROUP_FROM_EVENT

    src = (Path(__file__).resolve().parents[3] / "infra/constants/_events.py").read_text()
    values = {
        n.target.id: ast.literal_eval(n.value)
        for n in ast.walk(ast.parse(src))
        if isinstance(n, ast.AnnAssign)
        and getattr(n.target, "id", "") in {"SQS_GROUP_FROM_EVENT", "SQS_DEDUP_FROM_EVENT"}
    }
    assert values == {
        "SQS_GROUP_FROM_EVENT": SQS_GROUP_FROM_EVENT,
        "SQS_DEDUP_FROM_EVENT": SQS_DEDUP_FROM_EVENT,
    }
