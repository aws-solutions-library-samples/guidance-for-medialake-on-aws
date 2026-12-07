"""SageMaker / Application Auto Scaling teardown.

The model service's endpoints bill per instance-hour, so these four types are the
most expensive things the sweeper can leave behind. What is pinned here:

* the dependency order — alarms, scaling target (+ policies), endpoint (waited on),
  endpoint config, model — end to end against moto, and as a pure ordering check;
* both "not found" shapes: SageMaker answers ``ValidationException: Could not
  find ...`` rather than a NotFound code, and Application Auto Scaling answers
  ``ObjectNotFoundException`` (moto: ``ValidationException: No scalable target
  found``). Missing either would turn an already-deleted resource into a FAILED
  sweep entry, or — in the probe — an ``unknown`` verdict;
* the registry round-trip for ``PLATFORM``-owned rows.

moto 5 implements every API used here (SageMaker model/endpoint-config/endpoint,
Application Auto Scaling targets and policies, CloudWatch alarms), so the end-to-end
tests use it. Fakes are used only where a timing or error shape cannot be produced
through moto (an endpoint lingering in ``Deleting``, the real-AWS
``ObjectNotFoundException`` code).
"""

from __future__ import annotations

from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws
from shared_utilities.reserved_tenants import (
    PLATFORM_TENANT_ID,
    RESERVED_TENANT_IDS,
    SYSTEM_TENANT_ID,
    is_reserved_tenant_id,
)
from shared_utilities.resource_sweeper import (
    ResourceDeleter,
    ResourceProbe,
    sweep_items,
    sweep_tables,
)
from shared_utilities.runtime_registry import (
    DELETION_ORDER,
    ResourceType,
    RuntimeResourceRegistry,
    deletion_order_for,
)

REGION = "us-east-1"
MODEL = "ml2-dev-model-llama-a1b2"
CONFIG = "ml2-dev-model-llama-a1b2-cfg"
ENDPOINT = "ml2-dev-model-llama-a1b2-ep"
ALARM = "ml2-dev-model-llama-a1b2-5xx"
RESOURCE_ID = f"endpoint/{ENDPOINT}/variant/AllTraffic"
DIMENSION = "sagemaker:variant:DesiredInstanceCount"
SCALING_EXTRA = {
    "service_namespace": "sagemaker",
    "resource_id": RESOURCE_ID,
    "scalable_dimension": DIMENSION,
}

#: The teardown order, as resource types.
MODEL_CHAIN = (
    ResourceType.CLOUDWATCH_ALARM,
    ResourceType.AUTOSCALING_TARGET,
    ResourceType.SAGEMAKER_ENDPOINT,
    ResourceType.SAGEMAKER_ENDPOINT_CONFIG,
    ResourceType.SAGEMAKER_MODEL,
)


def _create_table(table_name: str = "ml2-dev-models-runtime"):
    return boto3.resource("dynamodb", region_name=REGION).create_table(
        TableName=table_name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _provision_model_chain() -> None:
    """Create a real (moto) endpoint stack: model, config, endpoint, target+policy, alarm."""
    iam = boto3.client("iam", region_name=REGION)
    role_arn = iam.create_role(RoleName="ml2-dev-model-exec", AssumeRolePolicyDocument="{}")[
        "Role"
    ]["Arn"]
    sm = boto3.client("sagemaker", region_name=REGION)
    sm.create_model(
        ModelName=MODEL,
        ExecutionRoleArn=role_arn,
        PrimaryContainer={"Image": "123456789012.dkr.ecr.us-east-1.amazonaws.com/x:1"},
    )
    sm.create_endpoint_config(
        EndpointConfigName=CONFIG,
        ProductionVariants=[
            {
                "VariantName": "AllTraffic",
                "ModelName": MODEL,
                "InitialInstanceCount": 1,
                "InstanceType": "ml.g4dn.xlarge",
            }
        ],
    )
    sm.create_endpoint(EndpointName=ENDPOINT, EndpointConfigName=CONFIG)
    aas = boto3.client("application-autoscaling", region_name=REGION)
    aas.register_scalable_target(
        ServiceNamespace="sagemaker",
        ResourceId=RESOURCE_ID,
        ScalableDimension=DIMENSION,
        MinCapacity=1,
        MaxCapacity=2,
    )
    aas.put_scaling_policy(
        PolicyName="ml2-dev-model-llama-a1b2-invocations",
        ServiceNamespace="sagemaker",
        ResourceId=RESOURCE_ID,
        ScalableDimension=DIMENSION,
        PolicyType="TargetTrackingScaling",
        TargetTrackingScalingPolicyConfiguration={
            "TargetValue": 5.0,
            "PredefinedMetricSpecification": {
                "PredefinedMetricType": "SageMakerVariantInvocationsPerInstance"
            },
        },
    )
    boto3.client("cloudwatch", region_name=REGION).put_metric_alarm(
        AlarmName=ALARM,
        MetricName="Invocation5XXErrors",
        Namespace="AWS/SageMaker",
        Statistic="Sum",
        Period=60,
        EvaluationPeriods=1,
        Threshold=1,
        ComparisonOperator="GreaterThanOrEqualToThreshold",
    )


def _register_model_chain(registry: RuntimeResourceRegistry) -> None:
    common = {"service": "models", "account_id": "123456789012", "region": REGION}
    registry.register_platform(
        resource_type=ResourceType.CLOUDWATCH_ALARM, physical_id=ALARM, **common
    )
    registry.register_platform(
        resource_type=ResourceType.AUTOSCALING_TARGET,
        physical_id=RESOURCE_ID,
        extra=SCALING_EXTRA,
        **common,
    )
    registry.register_platform(
        resource_type=ResourceType.SAGEMAKER_ENDPOINT, physical_id=ENDPOINT, **common
    )
    registry.register_platform(
        resource_type=ResourceType.SAGEMAKER_ENDPOINT_CONFIG, physical_id=CONFIG, **common
    )
    registry.register_platform(
        resource_type=ResourceType.SAGEMAKER_MODEL, physical_id=MODEL, **common
    )


def _client_error(code: str, message: str = "", op: str = "Op") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, op)


def _item(resource_type: ResourceType, physical_id: str, **extra):
    row = {
        "PK": f"TENANT#{PLATFORM_TENANT_ID}",
        "SK": f"RESOURCE#models#{resource_type.value}#{physical_id}",
        "resource_type": resource_type.value,
        "physical_id": physical_id,
    }
    row.update(extra)
    return row


# ---------------------------------------------------------------------------
# Order
# ---------------------------------------------------------------------------


class TestModelChainOrder:
    def test_deletion_order_is_alarm_target_endpoint_config_model(self):
        ranks = [DELETION_ORDER[rt] for rt in MODEL_CHAIN]
        assert ranks == sorted(ranks) and len(set(ranks)) == len(ranks), ranks

    def test_whole_chain_precedes_iam_roles(self):
        """A model names its execution role; the chain must be gone first."""
        assert all(DELETION_ORDER[rt] < DELETION_ORDER[ResourceType.IAM_ROLE] for rt in MODEL_CHAIN)

    def test_chain_ranks_are_distinct_from_the_unknown_default(self):
        """An unknown type (65) must not interleave with the chain."""
        unknown = deletion_order_for("never_declared")
        assert all(DELETION_ORDER[rt] != unknown for rt in MODEL_CHAIN)

    def test_sweep_items_visits_the_chain_in_order_when_rows_arrive_shuffled(self):
        seen: list[str] = []
        deleter = MagicMock(spec=ResourceDeleter)
        deleter.delete.side_effect = lambda item: seen.append(item["resource_type"]) or True
        # DynamoDB returns numbers as Decimal, so the sweeper ranks by TYPE — no
        # deletion_order attribute here, exactly like a scanned row.
        rows = [_item(rt, f"x-{rt.value}") for rt in reversed(MODEL_CHAIN)]
        sweep_items(rows, deleter=deleter)
        assert seen == [rt.value for rt in MODEL_CHAIN]


# ---------------------------------------------------------------------------
# End to end against moto
# ---------------------------------------------------------------------------


@mock_aws
class TestSweepDeletesTheModelChain:
    def test_every_resource_is_deleted_in_order_and_rows_cleared(self):
        _provision_model_chain()
        table = _create_table()
        _register_model_chain(RuntimeResourceRegistry(table=table, region=REGION))

        result = sweep_tables(
            [table.name],
            region=REGION,
            dynamodb_resource=boto3.resource("dynamodb", region_name=REGION),
            deleter=ResourceDeleter(region=REGION, sleep=lambda _s: None),
        )

        assert result.failed == []
        assert [d["resource_type"] for d in result.deleted] == [rt.value for rt in MODEL_CHAIN]
        assert result.already_absent == []
        assert table.scan()["Items"] == []

        sm = boto3.client("sagemaker", region_name=REGION)
        for call, kwargs in (
            (sm.describe_endpoint, {"EndpointName": ENDPOINT}),
            (sm.describe_endpoint_config, {"EndpointConfigName": CONFIG}),
            (sm.describe_model, {"ModelName": MODEL}),
        ):
            with pytest.raises(ClientError) as exc:
                call(**kwargs)
            assert "Could not find" in exc.value.response["Error"]["Message"]

        aas = boto3.client("application-autoscaling", region_name=REGION)
        assert aas.describe_scalable_targets(ServiceNamespace="sagemaker")["ScalableTargets"] == []
        # Policies are deleted explicitly: moto (unlike AWS) does not cascade them
        # on deregistration, and a target-tracking policy owns alarms of its own.
        assert aas.describe_scaling_policies(ServiceNamespace="sagemaker")["ScalingPolicies"] == []
        cw = boto3.client("cloudwatch", region_name=REGION)
        assert cw.describe_alarms(AlarmNames=[ALARM])["MetricAlarms"] == []

    def test_second_sweep_reports_already_absent_not_failed(self):
        """SageMaker's ValidationException 'Could not find' must read as not-found."""
        deleter = ResourceDeleter(region=REGION, sleep=lambda _s: None)
        rows = [
            _item(ResourceType.SAGEMAKER_ENDPOINT, ENDPOINT),
            _item(ResourceType.SAGEMAKER_ENDPOINT_CONFIG, CONFIG),
            _item(ResourceType.SAGEMAKER_MODEL, MODEL),
            _item(ResourceType.AUTOSCALING_TARGET, RESOURCE_ID, extra=SCALING_EXTRA),
        ]
        result = sweep_items(rows, deleter=deleter)
        assert result.failed == []
        assert result.already_absent_count == 4


# ---------------------------------------------------------------------------
# Deleter details (fakes)
# ---------------------------------------------------------------------------


class TestEndpointWait:
    def test_waits_until_describe_reports_not_found(self):
        sm = MagicMock()
        sm.describe_endpoint.side_effect = [
            {"EndpointStatus": "Deleting"},
            {"EndpointStatus": "Deleting"},
            _client_error("ValidationException", f"Could not find endpoint '{ENDPOINT}'."),
        ]
        sleeps: list[float] = []
        deleter = ResourceDeleter(
            clients={"sagemaker": sm}, endpoint_poll_seconds=7, sleep=sleeps.append
        )
        assert deleter.delete(_item(ResourceType.SAGEMAKER_ENDPOINT, ENDPOINT)) is True
        sm.delete_endpoint.assert_called_once_with(EndpointName=ENDPOINT)
        assert sleeps == [7, 7]

    def test_accepts_the_resource_not_found_code_shape_too(self):
        sm = MagicMock()
        sm.describe_endpoint.side_effect = _client_error("ResourceNotFound")
        deleter = ResourceDeleter(clients={"sagemaker": sm}, sleep=lambda _s: None)
        assert deleter.delete(_item(ResourceType.SAGEMAKER_ENDPOINT, ENDPOINT)) is True

    def test_timeout_is_a_failed_entry_naming_the_endpoint(self):
        sm = MagicMock()
        sm.describe_endpoint.return_value = {"EndpointStatus": "Deleting"}
        deleter = ResourceDeleter(
            clients={"sagemaker": sm},
            endpoint_wait_seconds=20,
            endpoint_poll_seconds=10,
            sleep=lambda _s: None,
        )
        result = sweep_items([_item(ResourceType.SAGEMAKER_ENDPOINT, ENDPOINT)], deleter=deleter)
        assert result.failed_count == 1
        assert ENDPOINT in result.failed[0]["error"]
        assert "Deleting" in result.failed[0]["error"]

    def test_endpoint_already_deleting_is_waited_on_not_failed(self):
        sm = MagicMock()
        sm.delete_endpoint.side_effect = _client_error(
            "ValidationException", "Cannot update in-progress endpoint"
        )
        sm.describe_endpoint.side_effect = [
            {"EndpointStatus": "Deleting"},
            {"EndpointStatus": "Deleting"},
            _client_error("ValidationException", "Could not find endpoint"),
        ]
        deleter = ResourceDeleter(clients={"sagemaker": sm}, sleep=lambda _s: None)
        assert deleter.delete(_item(ResourceType.SAGEMAKER_ENDPOINT, ENDPOINT)) is True

    def test_a_validation_error_that_is_not_not_found_propagates(self):
        """ValidationException is NOT a not-found code in general."""
        sm = MagicMock()
        sm.delete_endpoint.side_effect = _client_error(
            "ValidationException", "Endpoint is InService and cannot be modified"
        )
        sm.describe_endpoint.return_value = {"EndpointStatus": "InService"}
        deleter = ResourceDeleter(clients={"sagemaker": sm}, sleep=lambda _s: None)
        with pytest.raises(ClientError):
            deleter.delete(_item(ResourceType.SAGEMAKER_ENDPOINT, ENDPOINT))


class TestNotFoundShapes:
    @pytest.mark.parametrize(
        ("code", "message"),
        [
            ("ValidationException", "Could not find model 'arn:aws:sagemaker:...:model/x'."),
            ("ResourceNotFound", ""),
            ("ResourceNotFoundException", ""),
        ],
        ids=["sagemaker-validation", "resource-not-found", "resource-not-found-exception"],
    )
    @pytest.mark.parametrize(
        ("resource_type", "method"),
        [
            (ResourceType.SAGEMAKER_MODEL, "delete_model"),
            (ResourceType.SAGEMAKER_ENDPOINT_CONFIG, "delete_endpoint_config"),
            (ResourceType.SAGEMAKER_ENDPOINT, "delete_endpoint"),
        ],
    )
    def test_sagemaker_delete_not_found_is_already_absent(
        self, code, message, resource_type, method
    ):
        sm = MagicMock()
        getattr(sm, method).side_effect = _client_error(code, message)
        result = sweep_items(
            [_item(resource_type, "ml2-dev-model-x")],
            deleter=ResourceDeleter(clients={"sagemaker": sm}, sleep=lambda _s: None),
        )
        assert (result.deleted_count, result.already_absent_count, result.failed_count) == (0, 1, 0)

    @pytest.mark.parametrize(
        ("code", "message"),
        [
            ("ObjectNotFoundException", "No scalable target registered"),  # real AWS
            ("ValidationException", "No scalable target found for service namespace"),  # moto
        ],
        ids=["aws-object-not-found", "moto-validation"],
    )
    def test_autoscaling_not_found_is_already_absent(self, code, message):
        aas = MagicMock()
        aas.get_paginator.return_value.paginate.return_value = [{"ScalingPolicies": []}]
        aas.deregister_scalable_target.side_effect = _client_error(code, message)
        result = sweep_items(
            [_item(ResourceType.AUTOSCALING_TARGET, RESOURCE_ID, extra=SCALING_EXTRA)],
            deleter=ResourceDeleter(clients={"application-autoscaling": aas}),
        )
        assert (result.deleted_count, result.already_absent_count, result.failed_count) == (0, 1, 0)

    def test_access_denied_is_still_a_failure(self):
        sm = MagicMock()
        sm.delete_model.side_effect = _client_error("AccessDeniedException", "not authorized")
        result = sweep_items(
            [_item(ResourceType.SAGEMAKER_MODEL, MODEL)],
            deleter=ResourceDeleter(clients={"sagemaker": sm}),
        )
        assert result.failed_count == 1


class TestAutoscalingTargetRequiresExtra:
    @pytest.mark.parametrize("missing", sorted(SCALING_EXTRA))
    def test_missing_field_is_a_failed_entry_not_a_success(self, missing):
        extra = {k: v for k, v in SCALING_EXTRA.items() if k != missing}
        aas = MagicMock()
        result = sweep_items(
            [_item(ResourceType.AUTOSCALING_TARGET, RESOURCE_ID, extra=extra)],
            deleter=ResourceDeleter(clients={"application-autoscaling": aas}),
        )
        assert result.failed_count == 1
        assert missing.split("_")[0] in result.failed[0]["error"]
        aas.deregister_scalable_target.assert_not_called()

    def test_policies_are_deleted_before_the_target_is_deregistered(self):
        calls: list[str] = []
        aas = MagicMock()
        aas.get_paginator.return_value.paginate.return_value = [
            {"ScalingPolicies": [{"PolicyName": "p1"}, {"PolicyName": "p2"}]}
        ]
        aas.delete_scaling_policy.side_effect = lambda **kw: calls.append(kw["PolicyName"])
        aas.deregister_scalable_target.side_effect = lambda **kw: calls.append("deregister")
        ResourceDeleter(clients={"application-autoscaling": aas}).delete(
            _item(ResourceType.AUTOSCALING_TARGET, RESOURCE_ID, extra=SCALING_EXTRA)
        )
        assert calls == ["p1", "p2", "deregister"]
        aas.deregister_scalable_target.assert_called_once_with(
            ServiceNamespace="sagemaker", ResourceId=RESOURCE_ID, ScalableDimension=DIMENSION
        )


# ---------------------------------------------------------------------------
# Probes
# ---------------------------------------------------------------------------


@mock_aws
class TestProbesAgainstMoto:
    def test_exists_then_absent_after_the_sweep(self):
        _provision_model_chain()
        probe = ResourceProbe(region=REGION)
        rows = [
            _item(ResourceType.SAGEMAKER_ENDPOINT, ENDPOINT),
            _item(ResourceType.SAGEMAKER_ENDPOINT_CONFIG, CONFIG),
            _item(ResourceType.SAGEMAKER_MODEL, MODEL),
            _item(ResourceType.AUTOSCALING_TARGET, RESOURCE_ID, extra=SCALING_EXTRA),
            _item(ResourceType.CLOUDWATCH_ALARM, ALARM),
        ]
        assert [probe.probe(r) for r in rows] == ["exists"] * 5

        sweep_items(rows, deleter=ResourceDeleter(region=REGION, sleep=lambda _s: None))
        # moto answers ValidationException "Could not find ..." for SageMaker and an
        # empty list for DescribeScalableTargets — both must read as absent.
        assert [probe.probe(r) for r in rows] == ["absent"] * 5


class TestProbeErrorShapes:
    @pytest.mark.parametrize(
        ("code", "message"),
        [
            ("ValidationException", "Could not find endpoint 'x'."),
            ("ResourceNotFound", "gone"),
        ],
        ids=["sagemaker-validation", "resource-not-found"],
    )
    def test_endpoint_not_found_is_absent(self, code, message):
        sm = MagicMock()
        sm.describe_endpoint.side_effect = _client_error(code, message)
        probe = ResourceProbe(clients={"sagemaker": sm})
        assert probe.probe(_item(ResourceType.SAGEMAKER_ENDPOINT, ENDPOINT)) == "absent"

    def test_other_validation_error_is_unknown_not_absent(self):
        sm = MagicMock()
        sm.describe_model.side_effect = _client_error("ValidationException", "1 validation error")
        probe = ResourceProbe(clients={"sagemaker": sm})
        assert probe.probe(_item(ResourceType.SAGEMAKER_MODEL, MODEL)) == "unknown"

    def test_denied_predicts_the_failure(self):
        sm = MagicMock()
        sm.describe_endpoint_config.side_effect = _client_error("AccessDeniedException")
        probe = ResourceProbe(clients={"sagemaker": sm})
        assert probe.probe(_item(ResourceType.SAGEMAKER_ENDPOINT_CONFIG, CONFIG)) == "denied"

    def test_scalable_target_absent_when_describe_returns_nothing(self):
        aas = MagicMock()
        aas.describe_scalable_targets.return_value = {"ScalableTargets": []}
        probe = ResourceProbe(clients={"application-autoscaling": aas})
        row = _item(ResourceType.AUTOSCALING_TARGET, RESOURCE_ID, extra=SCALING_EXTRA)
        assert probe.probe(row) == "absent"
        aas.describe_scalable_targets.assert_called_once_with(
            ServiceNamespace="sagemaker", ResourceIds=[RESOURCE_ID], ScalableDimension=DIMENSION
        )

    def test_scalable_target_without_extra_is_unknown_not_absent(self):
        """An unusable record is not evidence that the target is gone."""
        probe = ResourceProbe(clients={"application-autoscaling": MagicMock()})
        assert probe.probe(_item(ResourceType.AUTOSCALING_TARGET, RESOURCE_ID)) == "unknown"


# ---------------------------------------------------------------------------
# Registry round-trip + the PLATFORM sentinel
# ---------------------------------------------------------------------------


class TestNewResourceTypes:
    @pytest.mark.parametrize(
        ("member", "value"),
        [
            (ResourceType.SAGEMAKER_MODEL, "sagemaker_model"),
            (ResourceType.SAGEMAKER_ENDPOINT_CONFIG, "sagemaker_endpoint_config"),
            (ResourceType.SAGEMAKER_ENDPOINT, "sagemaker_endpoint"),
            (ResourceType.AUTOSCALING_TARGET, "autoscaling_target"),
            (ResourceType.CLOUDWATCH_ALARM, "cloudwatch_alarm"),
        ],
    )
    def test_stable_values(self, member, value):
        """The value is embedded in sort keys; it must never change."""
        assert member.value == value


class TestReservedTenants:
    def test_single_definition(self):
        assert (
            {SYSTEM_TENANT_ID, PLATFORM_TENANT_ID}
            == RESERVED_TENANT_IDS
            == {
                "SYSTEM",
                "PLATFORM",
            }
        )

    @pytest.mark.parametrize("value", ["PLATFORM", "platform", " Platform ", "system"])
    def test_reserved_ids_match_case_insensitively(self, value):
        assert is_reserved_tenant_id(value)

    @pytest.mark.parametrize("value", ["", None, "t-123", "platformx"])
    def test_real_tenants_are_not_reserved(self, value):
        assert not is_reserved_tenant_id(value)

    def test_registry_does_not_import_the_templates_domain(self):
        """The sentinel comes from shared_utilities, never from a service domain."""
        import ast

        import shared_utilities.runtime_registry as registry_module

        with open(registry_module.__file__, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        imported = {
            node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
        } | {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.Import)
            for alias in node.names
        }
        assert "shared_utilities.reserved_tenants" in imported
        assert not {m for m in imported if m.split(".")[0] in {"templates", "domain"}}


@mock_aws
class TestPlatformRegistryRoundTrip:
    def test_model_rows_round_trip_under_platform(self):
        table = _create_table()
        registry = RuntimeResourceRegistry(table=table, region=REGION)
        _register_model_chain(registry)

        items = {i["resource_type"]: i for i in table.scan()["Items"]}
        assert set(items) == {rt.value for rt in MODEL_CHAIN}
        for rt in MODEL_CHAIN:
            item = items[rt.value]
            assert item["PK"] == "TENANT#PLATFORM"
            assert item["tenant_id"] == PLATFORM_TENANT_ID
            assert item["service"] == "models"
            assert item["region"] == REGION
            assert item["account_id"] == "123456789012"
            assert item["SK"] == f"RESOURCE#models#{rt.value}#{item['physical_id']}"
            assert int(item["deletion_order"]) == DELETION_ORDER[rt]
        assert items["autoscaling_target"]["extra"] == SCALING_EXTRA

    def test_deregister_platform_removes_only_the_named_row(self):
        table = _create_table()
        registry = RuntimeResourceRegistry(table=table, region=REGION)
        _register_model_chain(registry)
        registry.deregister_platform(
            service="models", resource_type=ResourceType.SAGEMAKER_ENDPOINT, physical_id=ENDPOINT
        )
        remaining = {i["resource_type"] for i in table.scan()["Items"]}
        assert remaining == {rt.value for rt in MODEL_CHAIN} - {"sagemaker_endpoint"}
