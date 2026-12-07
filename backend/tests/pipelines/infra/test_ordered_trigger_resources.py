"""Ordered pipeline triggers: provisioning, grants, registration and teardown.

Live-source. A pipeline with an ``ordered`` trigger gets, beside
its standard trigger queue, a FIFO queue (``{name}.fifo`` within SQS's 80 characters),
a FIFO dead-letter queue with ``maxReceiveCount`` 1,000, and a second event source
mapping for the gate. The trigger role may hold FIFO records
(``sqs:ChangeMessageVisibility``) and describe the pipeline's executions; the queues
and the mapping are registered for teardown and deleted on undeploy.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock

import boto3
import pytest
from moto import mock_aws

from shared_utilities import queue_tags

from .._deploy_env import set_deploy_env_vars

# The deploy handler reads its required environment at import; set the suite's
# shared values first, as every deploy-handler test does, so this module being
# collected first does not freeze another environment into the handler.
set_deploy_env_vars()

import pipelines.workers.deploy_pipeline.handler as deploy  # noqa: E402
from pipelines.domain.models import TriggerConfig
from pipelines.domain.resource_manifest import ResourceManifest
from pipelines.infra.provisioner import PipelineProvisioner, TriggerResources

REGION = "us-east-1"
ACCOUNT = "123456789012"
LONG_NAME = "Default TAMS Pipeline for every connector of the tenant " * 3


def _provisioner(**clients) -> PipelineProvisioner:
    defaults = {
        "sfn_client": object(),
        "lambda_client": object(),
        "iam_client": object(),
        "sqs_client": object(),
        "events_client": object(),
        "s3_client": object(),
    }
    return PipelineProvisioner(
        region=REGION,
        account_id=ACCOUNT,
        resource_prefix="mlake",
        environment="dev9",
        **{**defaults, **clients},
    )


def _ordered(event_types: list[str], *, supersede: bool) -> TriggerConfig:
    return TriggerConfig(
        trigger_type="eventbridge",
        event_pattern={"source": ["media-lake.connectors"], "detail-type": event_types},
        ordered=True,
        supersede_waiting=supersede,
        event_types=event_types,
    )


def _purge_trigger() -> TriggerConfig:
    return TriggerConfig(
        trigger_type="eventbridge",
        event_pattern={"source": ["media-lake.assets"], "detail-type": ["AssetPermanentlyDeleted"]},
    )


# ---------------------------------------------------------------------------
# Names
# ---------------------------------------------------------------------------


def test_the_fifo_names_fit_sqs_with_their_suffix_and_keep_the_pipe_head():
    provisioner = _provisioner()
    provisioner.set_pipeline_name(LONG_NAME)
    for name in (
        provisioner._pipeline_fifo_queue_name("01HXYZPIPELINEID0000000000"),
        provisioner._pipeline_fifo_dlq_name("01HXYZPIPELINEID0000000000"),
    ):
        assert name.endswith(".fifo")
        assert len(name) <= 80
        assert name.startswith("mlake-dev9-pipe-")
    assert provisioner._pipeline_fifo_queue_name("p1") != provisioner._pipeline_fifo_dlq_name("p1")


def test_the_ordered_types_supersede_only_when_every_ordered_trigger_asks():
    types = PipelineProvisioner.ordered_trigger_types(
        [
            _ordered(["TamsFlowSegmentsAdded", "TamsFlowCreated"], supersede=True),
            _ordered(["TamsSourceIdle", "TamsFlowCreated"], supersede=False),
            _purge_trigger(),
        ]
    )
    assert types == {
        "TamsFlowSegmentsAdded": True,
        "TamsFlowCreated": False,
        "TamsSourceIdle": False,
    }


# ---------------------------------------------------------------------------
# create_trigger_resources
# ---------------------------------------------------------------------------


@mock_aws
def test_an_ordered_trigger_creates_the_fifo_stage_and_a_second_mapping(monkeypatch):
    sqs = boto3.client("sqs", region_name=REGION)
    provisioner = _provisioner(sqs_client=sqs)
    lambda_env: dict = {}
    mappings: list[dict] = []
    rules: list[dict] = []

    def fake_lambda(**kwargs):
        lambda_env.update(kwargs["environment"])
        return f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{kwargs['function_name']}"

    def fake_mapping(**kwargs):
        mappings.append(kwargs)
        return f"esm-{len(mappings)}"

    def fake_rule(**kwargs):
        rules.append(kwargs)
        return f"arn:aws:events:{REGION}:{ACCOUNT}:rule/bus/{kwargs['rule_name']}"

    monkeypatch.setattr(provisioner, "_create_trigger_lambda", fake_lambda)
    monkeypatch.setattr(provisioner, "_create_event_source_mapping", fake_mapping)
    monkeypatch.setattr(provisioner, "_create_eventbridge_rule", fake_rule)

    # Two connector-event-trigger nodes and a service-event-trigger, as the Default
    # TAMS Pipeline has: three rule groups on the pipeline's one standard queue.
    result = provisioner.create_trigger_resources(
        "pipe-1",
        triggers=[
            _ordered(["TamsFlowSegmentsAdded", "TamsFlowSegmentsDeleted"], supersede=True),
            _ordered(["TamsSourceIdle"], supersede=False),
            _purge_trigger(),
        ],
        event_bus_name="bus",
        sfn_arn="arn:aws:states:us-east-1:1:stateMachine:sm",
        trigger_lambda_code_bucket="b",
        trigger_lambda_code_key="k.zip",
        trigger_lambda_role_arn=f"arn:aws:iam::{ACCOUNT}:role/trigger",
        trigger_lambda_env={"PIPELINE_ID": "pipe-1"},
        max_concurrent_executions=40,
    )

    assert len(result.rule_arns_by_trigger) == 3
    assert {r["target_arn"] for r in rules} == {result.queue_arn}

    fifo_url = sqs.get_queue_url(QueueName=result.fifo_queue_arn.split(":")[-1])["QueueUrl"]
    attrs = sqs.get_queue_attributes(QueueUrl=fifo_url, AttributeNames=["All"])["Attributes"]
    assert attrs["FifoQueue"] == "true"
    assert attrs["ContentBasedDeduplication"] == "false"
    redrive = json.loads(attrs["RedrivePolicy"])
    assert redrive["maxReceiveCount"] == 1000
    main_url = sqs.get_queue_url(QueueName=result.queue_arn.split(":")[-1])["QueueUrl"]
    main = sqs.get_queue_attributes(QueueUrl=main_url, AttributeNames=["RedrivePolicy"])
    assert json.loads(main["Attributes"]["RedrivePolicy"])["maxReceiveCount"] == 5
    assert redrive["deadLetterTargetArn"] == result.fifo_dlq_arn
    dlq_url = sqs.get_queue_url(QueueName=result.fifo_dlq_arn.split(":")[-1])["QueueUrl"]
    dlq_attrs = sqs.get_queue_attributes(QueueUrl=dlq_url, AttributeNames=["FifoQueue"])
    assert dlq_attrs["Attributes"]["FifoQueue"] == "true"
    # The inbox replays without a MessageGroupId, which a FIFO queue refuses, so the
    # FIFO DLQ replays to the standard trigger queue, which forwards the record again.
    dlq_tags = sqs.list_queue_tags(QueueUrl=dlq_url)["Tags"]
    assert dlq_tags[queue_tags.TAG_REPLAY_TARGET] == result.queue_arn.split(":")[-1]
    assert not dlq_tags[queue_tags.TAG_REPLAY_TARGET].endswith(".fifo")

    assert lambda_env["PIPELINE_ID"] == "pipe-1"
    assert lambda_env[PipelineProvisioner.ORDERED_QUEUE_URL_ENV] == fifo_url
    assert json.loads(lambda_env[PipelineProvisioner.ORDERED_TYPES_ENV]) == {
        "TamsFlowSegmentsAdded": True,
        "TamsFlowSegmentsDeleted": True,
        "TamsSourceIdle": False,
    }

    standard, gate = mappings
    assert standard["queue_arn"] == result.queue_arn and standard["batch_size"] == 1
    assert gate["queue_arn"] == result.fifo_queue_arn and gate["batch_size"] == 10
    assert gate["report_batch_item_failures"] is True
    assert result.esm_uuid == "esm-1" and result.fifo_esm_uuid == "esm-2"


V2_BUS = (
    f"arn:aws:events:{REGION}:{ACCOUNT}:event-busv2/mlake-dev9-events/abcdefghijklmnopqrstuvwxy"
)


def _v2_routes() -> MagicMock:
    from pipelines.infra.trigger_routes import TriggerRouteConfig

    routes = MagicMock()
    routes.config = TriggerRouteConfig(
        event_bus_arn=V2_BUS, delivery_role_arn=f"arn:aws:iam::{ACCOUNT}:role/delivery"
    )
    routes.ensure_subscriber.side_effect = lambda **kw: (
        f"arn:aws:events:{REGION}:{ACCOUNT}:subscriber/{kw['name']}/x"
    )
    return routes


def _deploy_tams(monkeypatch, provisioner, triggers):
    lambda_env: dict = {}
    rules: list[dict] = []
    monkeypatch.setattr(
        provisioner,
        "_create_trigger_lambda",
        lambda **kw: lambda_env.update(kw["environment"]) or "arn:aws:lambda:x:1:function:f",
    )
    monkeypatch.setattr(provisioner, "_create_event_source_mapping", lambda **kw: "esm")

    def fake_rule(**kwargs):
        rules.append(kwargs)
        return f"arn:aws:events:{REGION}:{ACCOUNT}:rule/bus/{kwargs['rule_name']}"

    monkeypatch.setattr(provisioner, "_create_eventbridge_rule", fake_rule)
    monkeypatch.setattr(provisioner, "_allow_eventbridge_to_queue", lambda *a: None)
    result = provisioner.create_trigger_resources(
        "pipe-1",
        triggers=triggers,
        event_bus_name="bus",
        sfn_arn="arn:aws:states:us-east-1:1:stateMachine:sm",
        trigger_lambda_code_bucket="b",
        trigger_lambda_code_key="k.zip",
        trigger_lambda_role_arn=f"arn:aws:iam::{ACCOUNT}:role/trigger",
    )
    return result, lambda_env, rules


@mock_aws
def test_on_eventsv2_an_ordered_trigger_is_a_fifo_subscriber_to_the_fifo_queue(monkeypatch):
    """EventsV2: the ordered triggers' routes are FIFO
    subscribers straight to the FIFO queue. No forwarding hop: the trigger Lambda gets
    no forward URL, and the FIFO DLQ replays to the FIFO queue. The unordered purge
    trigger stays an UNORDERED subscriber to the standard queue (decision P-)."""
    sqs = boto3.client("sqs", region_name=REGION)
    routes = _v2_routes()
    provisioner = _provisioner(sqs_client=sqs)
    provisioner._routes = routes
    result, lambda_env, rules = _deploy_tams(
        monkeypatch,
        provisioner,
        [
            _ordered(["TamsFlowSegmentsAdded"], supersede=True),
            _ordered(["TamsSourceIdle"], supersede=False),
            _purge_trigger(),
        ],
    )
    assert rules == []
    calls = [c.kwargs for c in routes.ensure_subscriber.call_args_list]
    assert [(c["queue_arn"], c["fifo"]) for c in calls] == [
        (result.fifo_queue_arn, True),
        (result.fifo_queue_arn, True),
        (result.queue_arn, False),
    ]
    assert PipelineProvisioner.ORDERED_QUEUE_URL_ENV not in lambda_env
    assert json.loads(lambda_env[PipelineProvisioner.ORDERED_TYPES_ENV]) == {
        "TamsFlowSegmentsAdded": True,
        "TamsSourceIdle": False,
    }
    dlq_url = sqs.get_queue_url(QueueName=result.fifo_dlq_arn.split(":")[-1])["QueueUrl"]
    dlq_tags = sqs.list_queue_tags(QueueUrl=dlq_url)["Tags"]
    assert dlq_tags[queue_tags.TAG_REPLAY_TARGET] == result.fifo_queue_arn.split(":")[-1]
    # The FIFO subscribers are trigger routes: recorded, so they register and tear down.
    assert len(result.rule_arns) == 3


@mock_aws
def test_an_ordered_pattern_a_classic_producer_may_match_keeps_the_forwarder(monkeypatch):
    """A pattern that may match a classic-only producer keeps its classic rule to the
    standard queue, so the trigger Lambda keeps forwarding it (and the DLQ replays to
    the standard queue, as on a classic Region)."""
    sqs = boto3.client("sqs", region_name=REGION)
    routes = _v2_routes()
    provisioner = _provisioner(sqs_client=sqs)
    provisioner._routes = routes
    monkeypatch.setattr(
        "pipelines.infra.provisioner.may_match_classic_produced",
        lambda pattern: "ObjectIngested" in json.dumps(pattern),
    )
    result, lambda_env, rules = _deploy_tams(
        monkeypatch,
        provisioner,
        [
            _ordered(["TamsFlowSegmentsAdded"], supersede=True),
            _ordered(["ObjectIngested"], supersede=False),
        ],
    )
    assert [r["target_arn"] for r in rules] == [result.queue_arn]
    (call,) = routes.ensure_subscriber.call_args_list
    assert call.kwargs["queue_arn"] == result.fifo_queue_arn and call.kwargs["fifo"] is True
    fifo_url = sqs.get_queue_url(QueueName=result.fifo_queue_arn.split(":")[-1])["QueueUrl"]
    assert lambda_env[PipelineProvisioner.ORDERED_QUEUE_URL_ENV] == fifo_url


@mock_aws
def test_a_pipeline_without_an_ordered_trigger_gets_no_fifo_stage(monkeypatch):
    sqs = boto3.client("sqs", region_name=REGION)
    provisioner = _provisioner(sqs_client=sqs)
    lambda_env: dict = {}
    monkeypatch.setattr(
        provisioner,
        "_create_trigger_lambda",
        lambda **kw: lambda_env.update(kw["environment"]) or "arn:aws:lambda:x:1:function:f",
    )
    monkeypatch.setattr(provisioner, "_create_event_source_mapping", lambda **kw: "esm-1")
    monkeypatch.setattr(
        provisioner, "_create_eventbridge_rule", lambda **kw: "arn:aws:events:x:1:rule/b/r"
    )
    result = provisioner.create_trigger_resources(
        "pipe-2",
        triggers=[_purge_trigger()],
        event_bus_name="bus",
        sfn_arn="arn:aws:states:x:1:stateMachine:sm",
        trigger_lambda_code_bucket="b",
        trigger_lambda_code_key="k.zip",
        trigger_lambda_role_arn="arn:aws:iam::1:role/t",
    )
    assert (result.fifo_queue_arn, result.fifo_dlq_arn, result.fifo_esm_uuid) == ("", "", "")
    assert PipelineProvisioner.ORDERED_QUEUE_URL_ENV not in lambda_env
    assert not [u for u in sqs.list_queues().get("QueueUrls", []) if u.endswith(".fifo")]


def test_a_fifo_queue_name_must_end_with_the_suffix():
    with pytest.raises(ValueError, match=".fifo"):
        _provisioner(sqs_client=MagicMock())._create_sqs_queue("no-suffix", fifo=True)


# ---------------------------------------------------------------------------
# Trigger configuration
# ---------------------------------------------------------------------------


def _node(node_type: str, configuration: dict) -> SimpleNamespace:
    return SimpleNamespace(
        node_type=node_type, configuration=configuration, instance_id="n_1", alias="trigger"
    )


def test_a_connector_event_trigger_carries_ordered_and_its_event_types():
    config = deploy._node_to_trigger_config(
        _node(
            "connector-event-trigger",
            {"event_types": ["TamsFlowSegmentsAdded"], "ordered": True, "supersede_waiting": True},
        ),
        pipeline_id="p",
        tenant_id="t",
    )
    assert config.ordered and config.supersede_waiting
    assert config.event_types == ["TamsFlowSegmentsAdded"]


def test_an_unordered_trigger_lists_no_ordered_types():
    config = deploy._node_to_trigger_config(
        _node("connector-event-trigger", {"event_types": ["ObjectIngested"]}),
        pipeline_id="p",
        tenant_id="t",
    )
    assert not config.ordered and config.event_types == []


def test_supersede_waiting_requires_ordered():
    with pytest.raises(ValueError, match="requires ordered"):
        deploy._node_to_trigger_config(
            _node(
                "connector-event-trigger",
                {"event_types": ["TamsFlowSegmentsAdded"], "supersede_waiting": True},
            ),
            pipeline_id="p",
            tenant_id="t",
        )


# ---------------------------------------------------------------------------
# Grants
# ---------------------------------------------------------------------------


def _trigger_policy() -> dict:
    return _provisioner()._build_trigger_role_policy(
        tenant_id="tenant-a",
        executions_table="exec",
        pipelines_table="pipes",
        trigger_state_table="state",
    )


def test_the_trigger_role_may_hold_fifo_records_and_nothing_else():
    statements = {s["Sid"]: s for s in _trigger_policy()["Statement"]}
    hold = statements["OrderedTriggerHold"]
    assert hold["Action"] == ["sqs:ChangeMessageVisibility"]
    assert hold["Resource"] == f"arn:aws:sqs:{REGION}:{ACCOUNT}:mlake-dev9-pipe-*.fifo"
    queue = statements["TriggerQueue"]
    assert "sqs:SendMessage" in queue["Action"]
    assert queue["Resource"] == f"arn:aws:sqs:{REGION}:{ACCOUNT}:mlake-dev9-pipe-*"


def test_the_trigger_role_may_describe_the_pipelines_executions():
    statements = {s["Sid"]: s for s in _trigger_policy()["Statement"]}
    starts = statements["StartPipelineExecutions"]
    assert "states:DescribeExecution" in starts["Action"]
    assert (
        f"arn:aws:states:{REGION}:{ACCOUNT}:execution:mlake-dev9-pipeline-*:*"
        in (starts["Resource"])
    )


# ---------------------------------------------------------------------------
# Registration and teardown
# ---------------------------------------------------------------------------

FIFO_Q = f"arn:aws:sqs:{REGION}:{ACCOUNT}:mlake-dev9-pipe-x-trigger.fifo"
FIFO_DLQ = f"arn:aws:sqs:{REGION}:{ACCOUNT}:mlake-dev9-pipe-x-trigger-dlq.fifo"
FIFO_SUBSCRIBER = f"arn:aws:events:{REGION}:{ACCOUNT}:subscriber/mlake-dev9-pipe-rule-x-0/zzzzzzzzzzzzzzzzzzzzzzzzz"


def _registry(monkeypatch) -> MagicMock:
    reg = MagicMock()
    monkeypatch.setattr(deploy, "PIPELINES_TABLE", "pipelines-table", raising=False)
    import shared_utilities.runtime_registry as rr

    monkeypatch.setattr(rr, "RuntimeResourceRegistry", lambda **kw: reg)
    return reg


def _calls(method) -> set[tuple[str, str]]:
    return {
        (str(c.kwargs["resource_type"]), c.kwargs["physical_id"]) for c in method.call_args_list
    }


def test_the_fifo_stage_is_registered_with_its_prefixed_names(monkeypatch):
    from shared_utilities.runtime_registry import ResourceType

    reg = _registry(monkeypatch)
    deploy._register_runtime_resources(
        tenant_id="tenant-a",
        pipeline_id="pipe-1",
        role_arn="",
        sfn_arn="",
        lambda_arns={},
        trigger_resources=TriggerResources(
            queue_arn=f"arn:aws:sqs:{REGION}:{ACCOUNT}:mlake-dev9-pipe-x-trigger",
            fifo_queue_arn=FIFO_Q,
            fifo_dlq_arn=FIFO_DLQ,
            esm_uuid="esm-1",
            fifo_esm_uuid="esm-2",
            # The ordered trigger's FIFO subscriber (EventsV2) is a trigger route.
            rule_arns=[FIFO_SUBSCRIBER],
        ),
        user_id="u",
    )
    got = _calls(reg.register)
    assert (str(ResourceType.EVENTSV2_SUBSCRIBER), FIFO_SUBSCRIBER) in got
    assert FIFO_SUBSCRIBER.split(":subscriber/")[1].startswith("mlake-dev9-pipe-")
    assert (str(ResourceType.SQS_QUEUE), "mlake-dev9-pipe-x-trigger.fifo") in got
    assert (str(ResourceType.SQS_QUEUE), "mlake-dev9-pipe-x-trigger-dlq.fifo") in got
    assert (str(ResourceType.EVENT_SOURCE_MAPPING), "esm-2") in got
    for call in reg.register.call_args_list:
        assert call.kwargs["parent_entity_id"] == "pipe-1"
        if str(call.kwargs["resource_type"]) == str(ResourceType.SQS_QUEUE):
            assert call.kwargs["physical_id"].startswith("mlake-dev9-")


def test_the_fifo_stage_is_deregistered_and_deleted_on_undeploy(monkeypatch):
    from shared_utilities.runtime_registry import ResourceType

    reg = _registry(monkeypatch)
    manifest = ResourceManifest(
        trigger_lambda_arn=f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:trig",
        fifo_queue_arn=FIFO_Q,
        fifo_dlq_arn=FIFO_DLQ,
        fifo_esm_uuid="esm-2",
    )
    deploy._deregister_runtime_resources(tenant_id="tenant-a", pipeline_id="p", manifest=manifest)
    got = _calls(reg.deregister)
    assert (str(ResourceType.SQS_QUEUE), "mlake-dev9-pipe-x-trigger.fifo") in got
    assert (str(ResourceType.SQS_QUEUE), "mlake-dev9-pipe-x-trigger-dlq.fifo") in got
    assert (str(ResourceType.EVENT_SOURCE_MAPPING), "esm-2") in got

    provisioner = MagicMock()
    errors: list = []
    deploy._delete_ordered_stage(provisioner, manifest, lambda *a: errors.append(a))
    provisioner.delete_event_source_mapping.assert_called_once_with(
        function_name=manifest.trigger_lambda_arn, queue_arn=FIFO_Q
    )
    assert [c.args[0] for c in provisioner._delete_sqs_queue.call_args_list] == [FIFO_Q, FIFO_DLQ]
    assert errors == []


def test_the_manifest_round_trips_the_fifo_stage():
    manifest = ResourceManifest(fifo_queue_arn=FIFO_Q, fifo_dlq_arn=FIFO_DLQ, fifo_esm_uuid="e")
    again = ResourceManifest.from_dict(manifest.to_dict())
    assert (again.fifo_queue_arn, again.fifo_dlq_arn, again.fifo_esm_uuid) == (
        FIFO_Q,
        FIFO_DLQ,
        "e",
    )
    assert ResourceManifest.from_dict({}).fifo_queue_arn == ""


# ---------------------------------------------------------------------------
# Enable / disable reach both mappings
# ---------------------------------------------------------------------------


class _FakeLambda:
    """The ESM calls the provisioner and the toggle make, keyed by queue ARN."""

    def __init__(self) -> None:
        self.mappings: dict[str, dict] = {}

    def list_event_source_mappings(self, *, EventSourceArn, FunctionName):  # noqa: N803
        mapping = self.mappings.get(EventSourceArn)
        return {"EventSourceMappings": [dict(mapping)] if mapping else []}

    def create_event_source_mapping(self, **kwargs):
        uuid = f"esm-{len(self.mappings) + 1}"
        self.mappings[kwargs["EventSourceArn"]] = {
            "UUID": uuid,
            "State": "Enabled" if kwargs["Enabled"] else "Disabled",
            "FunctionResponseTypes": kwargs.get("FunctionResponseTypes", []),
        }
        return {"UUID": uuid}

    def update_event_source_mapping(self, *, UUID, Enabled=None, **_kwargs):  # noqa: N803
        for mapping in self.mappings.values():
            if mapping["UUID"] == UUID and Enabled is not None:
                mapping["State"] = "Enabled" if Enabled else "Disabled"

    def state(self, queue_arn: str) -> str:
        return self.mappings[queue_arn]["State"]


def _deploy_ordered(provisioner: PipelineProvisioner, monkeypatch, *, enabled: bool):
    monkeypatch.setattr(
        provisioner,
        "_create_trigger_lambda",
        lambda **kw: f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{kw['function_name']}",
    )
    monkeypatch.setattr(
        provisioner,
        "_create_eventbridge_rule",
        lambda **kw: f"arn:aws:events:{REGION}:{ACCOUNT}:rule/bus/{kw['rule_name']}",
    )
    return provisioner.create_trigger_resources(
        "pipe-1",
        triggers=[_ordered(["TamsFlowSegmentsAdded"], supersede=True), _purge_trigger()],
        event_bus_name="bus",
        sfn_arn="arn:aws:states:us-east-1:1:stateMachine:sm",
        trigger_lambda_code_bucket="b",
        trigger_lambda_code_key="k.zip",
        trigger_lambda_role_arn=f"arn:aws:iam::{ACCOUNT}:role/trigger",
        enabled=enabled,
    )


def _toggle(monkeypatch, fake_lambda: _FakeLambda, resources, *, enabled: bool):
    import pipelines.api.routes.toggle_pipeline as tp

    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("ENVIRONMENT", "dev9")
    manifest = ResourceManifest(
        sqs_queue_arn=resources.queue_arn,
        trigger_lambda_arn=resources.trigger_lambda_arn,
        fifo_queue_arn=resources.fifo_queue_arn,
    )
    pipeline = SimpleNamespace(
        pipeline_id="pipe-1", name="p", active=not enabled, resource_manifest=manifest.to_dict()
    )
    repo = MagicMock()
    repo.get.return_value = pipeline
    monkeypatch.setattr(tp, "_get_repository", lambda: repo)
    monkeypatch.setattr(tp, "_get_lambda_client", lambda: fake_lambda)
    monkeypatch.setattr(tp, "authorize", lambda *a, **k: None)
    monkeypatch.setattr(tp, "publish_event", lambda *a, **k: None)
    monkeypatch.setattr(
        tp, "get_current_context", lambda: SimpleNamespace(tenant_id="tenant-a", user_id="u")
    )
    response = tp._toggle("pipe-1", enabled=enabled)
    return response, repo


@mock_aws
def test_disable_then_redeploy_then_enable_leaves_both_mappings_enabled(monkeypatch):
    fake_lambda = _FakeLambda()
    provisioner = _provisioner(
        sqs_client=boto3.client("sqs", region_name=REGION), lambda_client=fake_lambda
    )

    first = _deploy_ordered(provisioner, monkeypatch, enabled=True)
    assert fake_lambda.state(first.queue_arn) == "Enabled"
    assert fake_lambda.state(first.fifo_queue_arn) == "Enabled"

    response, _ = _toggle(monkeypatch, fake_lambda, first, enabled=False)
    assert response.status_code == 200
    assert fake_lambda.state(first.queue_arn) == "Disabled"
    assert fake_lambda.state(first.fifo_queue_arn) == "Disabled"

    # A redeploy while inactive aligns both mappings to the stored flag.
    again = _deploy_ordered(provisioner, monkeypatch, enabled=False)
    assert again.fifo_queue_arn == first.fifo_queue_arn
    assert fake_lambda.state(again.fifo_queue_arn) == "Disabled"

    response, repo = _toggle(monkeypatch, fake_lambda, again, enabled=True)
    assert response.status_code == 200
    assert fake_lambda.state(again.queue_arn) == "Enabled"
    assert fake_lambda.state(again.fifo_queue_arn) == "Enabled"
    assert repo.update.call_args.args[1].active is True
    trigger = json.loads(response.body)["data"]["trigger"]
    assert trigger["esmStatus"] == "updated"
    assert trigger["ordered"] == {"esmStatus": "updated", "esmUuid": again.fifo_esm_uuid}


@mock_aws
def test_a_gate_mapping_mid_transition_refuses_the_toggle_and_keeps_the_flag(monkeypatch):
    fake_lambda = _FakeLambda()
    provisioner = _provisioner(
        sqs_client=boto3.client("sqs", region_name=REGION), lambda_client=fake_lambda
    )
    resources = _deploy_ordered(provisioner, monkeypatch, enabled=True)
    fake_lambda.mappings[resources.fifo_queue_arn]["State"] = "Updating"

    response, repo = _toggle(monkeypatch, fake_lambda, resources, enabled=False)
    assert response.status_code == 409
    assert json.loads(response.body)["error"]["code"] == "PIPE_TRIGGER_PENDING"
    repo.update.assert_not_called()
