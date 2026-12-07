"""_register_runtime_resources must register the ESM and per-Lambda log groups."""

from __future__ import annotations

from unittest.mock import MagicMock

import pipelines.workers.deploy_pipeline.handler as h
from pipelines.infra.provisioner import TriggerResources


def _capture_registry(monkeypatch):
    """Patch RuntimeResourceRegistry so we can inspect register() calls."""
    reg = MagicMock()
    monkeypatch.setattr(h, "PIPELINES_TABLE", "pipelines-table", raising=False)

    import shared_utilities.runtime_registry as rr

    monkeypatch.setattr(rr, "RuntimeResourceRegistry", lambda **kw: reg)
    return reg


def _registered(reg):
    """Return set of (resource_type, physical_id) from register() calls."""
    out = set()
    for call in reg.register.call_args_list:
        kwargs = call.kwargs
        out.add((str(kwargs["resource_type"]), kwargs["physical_id"]))
    return out


def test_registers_esm_and_log_groups(monkeypatch):
    from shared_utilities.runtime_registry import ResourceType

    reg = _capture_registry(monkeypatch)

    tr = TriggerResources(
        queue_arn="arn:aws:sqs:us-east-1:1:q",
        dlq_arn="arn:aws:sqs:us-east-1:1:dlq",
        trigger_lambda_arn="arn:aws:lambda:us-east-1:1:function:trig-fn",
        esm_uuid="esm-uuid-123",
    )

    h._register_runtime_resources(
        tenant_id="t-1",
        pipeline_id="pipe-1",
        role_arn="arn:aws:iam::1:role/pipe-role",
        sfn_arn="arn:aws:states:us-east-1:1:stateMachine:sm",
        lambda_arns={"node-a": "arn:aws:lambda:us-east-1:1:function:node-a-fn"},
        trigger_resources=tr,
        user_id="u-1",
    )

    got = _registered(reg)
    assert (str(ResourceType.EVENT_SOURCE_MAPPING), "esm-uuid-123") in got
    assert (str(ResourceType.LOG_GROUP), "/aws/lambda/node-a-fn") in got
    assert (str(ResourceType.LOG_GROUP), "/aws/lambda/trig-fn") in got


def _deregistered(reg):
    out = set()
    for call in reg.deregister.call_args_list:
        kwargs = call.kwargs
        out.add((str(kwargs["resource_type"]), kwargs["physical_id"]))
    return out


def test_deregisters_esm_and_log_groups(monkeypatch):
    from pipelines.domain.resource_manifest import (
        LambdaResourceEntry,
        ResourceManifest,
    )
    from shared_utilities.runtime_registry import ResourceType

    reg = _capture_registry(monkeypatch)

    manifest = ResourceManifest(
        iam_role_arn="arn:aws:iam::1:role/pipe-role",
        sfn_arn="arn:aws:states:us-east-1:1:stateMachine:sm",
        lambdas={
            "node-a": LambdaResourceEntry(
                arn="arn:aws:lambda:us-east-1:1:function:node-a-fn",
                node_instance_id="node-a",
                node_type="x",
                version="1.0.0",
                code_sha256="",
                config_hash="",
            )
        },
        sqs_queue_arn="arn:aws:sqs:us-east-1:1:q",
        sqs_dlq_arn="arn:aws:sqs:us-east-1:1:dlq",
        trigger_lambda_arn="arn:aws:lambda:us-east-1:1:function:trig-fn",
        esm_uuid="esm-uuid-123",
    )

    h._deregister_runtime_resources(tenant_id="t-1", pipeline_id="pipe-1", manifest=manifest)

    got = _deregistered(reg)
    assert (str(ResourceType.EVENT_SOURCE_MAPPING), "esm-uuid-123") in got
    assert (str(ResourceType.LOG_GROUP), "/aws/lambda/node-a-fn") in got
    assert (str(ResourceType.LOG_GROUP), "/aws/lambda/trig-fn") in got


# ---------------------------------------------------------------------------
# Published-version ARNs
# ---------------------------------------------------------------------------
# Node ARNs in the deploy result are version ARNs (...:function:<name>:<n>).
# Registering "<name>:<n>" made the sweeper delete only that version (the
# function survived teardown) and try to delete "/aws/lambda/<name>:<n>",
# which is not a log group name, so the sweep failed.


def test_registers_the_unqualified_name_for_a_version_arn(monkeypatch):
    from shared_utilities.runtime_registry import ResourceType

    reg = _capture_registry(monkeypatch)
    tr = TriggerResources(trigger_lambda_arn="arn:aws:lambda:us-east-1:1:function:trig-fn:3")

    h._register_runtime_resources(
        tenant_id="t-1",
        pipeline_id="pipe-1",
        role_arn="",
        sfn_arn="",
        lambda_arns={"node-a": "arn:aws:lambda:us-east-1:1:function:node-a-fn:7"},
        trigger_resources=tr,
        user_id="u-1",
    )

    got = _registered(reg)
    assert (str(ResourceType.LAMBDA), "node-a-fn") in got
    assert (str(ResourceType.LOG_GROUP), "/aws/lambda/node-a-fn") in got
    assert (str(ResourceType.LAMBDA), "trig-fn") in got
    assert (str(ResourceType.LOG_GROUP), "/aws/lambda/trig-fn") in got
    assert not [pid for _, pid in got if pid.endswith((":7", ":3"))]


def test_deregisters_the_unqualified_name_for_a_version_arn(monkeypatch):
    from pipelines.domain.resource_manifest import (
        LambdaResourceEntry,
        ResourceManifest,
    )
    from shared_utilities.runtime_registry import ResourceType

    reg = _capture_registry(monkeypatch)
    manifest = ResourceManifest(
        lambdas={
            "node-a": LambdaResourceEntry(
                arn="arn:aws:lambda:us-east-1:1:function:node-a-fn:7",
                node_instance_id="node-a",
                node_type="x",
                version="1.0.0",
                code_sha256="",
                config_hash="",
            )
        },
    )

    h._deregister_runtime_resources(tenant_id="t-1", pipeline_id="pipe-1", manifest=manifest)

    got = _deregistered(reg)
    assert (str(ResourceType.LAMBDA), "node-a-fn") in got
    assert (str(ResourceType.LOG_GROUP), "/aws/lambda/node-a-fn") in got


# ---------------------------------------------------------------------------
# SFN vended log group
# ---------------------------------------------------------------------------
# CloudFormation does not own the per-pipeline vended log group — the deploy
# worker creates it at runtime. Unregistered, it survives `cdk destroy` as an
# orphan holding tenant execution history, which is exactly the class of leak
# the runtime registry exists to prevent.


def test_registers_the_sfn_vended_log_group(monkeypatch):
    from shared_utilities.runtime_registry import DELETION_ORDER, ResourceType

    reg = _capture_registry(monkeypatch)
    group = "/aws/vendedlogs/states/ml2-dev-pipe/tenant/t-1/pipeline/pipe-1"

    h._register_runtime_resources(
        tenant_id="t-1",
        pipeline_id="pipe-1",
        role_arn="",
        sfn_arn="arn:aws:states:us-east-1:1:stateMachine:sm",
        lambda_arns={},
        trigger_resources=None,
        user_id="u-1",
        sfn_log_group=group,
    )

    assert (str(ResourceType.LOG_GROUP), group) in _registered(reg)
    # The sweeper must remove the log group BEFORE the state machine that writes
    # to it, which the registry's deletion ranking already guarantees.
    assert DELETION_ORDER[ResourceType.LOG_GROUP] < DELETION_ORDER[ResourceType.STATE_MACHINE]


def test_no_log_group_registered_when_logging_is_off(monkeypatch):
    """An empty name means logging was never configured — nothing to sweep."""
    from shared_utilities.runtime_registry import ResourceType

    reg = _capture_registry(monkeypatch)

    h._register_runtime_resources(
        tenant_id="t-1",
        pipeline_id="pipe-1",
        role_arn="",
        sfn_arn="arn:aws:states:us-east-1:1:stateMachine:sm",
        lambda_arns={},
        trigger_resources=None,
        user_id="u-1",
        sfn_log_group="",
    )

    assert not [t for t, _ in _registered(reg) if t == str(ResourceType.LOG_GROUP)]


def test_deregisters_the_sfn_vended_log_group(monkeypatch):
    from pipelines.domain.resource_manifest import ResourceManifest
    from shared_utilities.runtime_registry import ResourceType

    reg = _capture_registry(monkeypatch)
    group = "/aws/vendedlogs/states/ml2-dev-pipe/tenant/t-1/pipeline/pipe-1"

    manifest = ResourceManifest(
        sfn_arn="arn:aws:states:us-east-1:1:stateMachine:sm",
        sfn_log_group=group,
    )
    h._deregister_runtime_resources(tenant_id="t-1", pipeline_id="pipe-1", manifest=manifest)

    assert (str(ResourceType.LOG_GROUP), group) in _deregistered(reg)


def test_manifest_round_trips_the_log_group():
    """The name must survive the DynamoDB round trip or undeploy cannot find it."""
    from pipelines.domain.resource_manifest import ResourceManifest

    group = "/aws/vendedlogs/states/ml2-dev-pipe/tenant/t-1/pipeline/pipe-1"
    restored = ResourceManifest.from_dict(ResourceManifest(sfn_log_group=group).to_dict())
    assert restored.sfn_log_group == group
