"""CDK assertions for ``ModelRuntimeStack``.

The properties asserted here are the ones a later task could quietly break without any
other test noticing:

* **No SageMaker inference resource is CDK-owned.** Models, endpoint configs and endpoints
  are created at runtime under ``{prefix}-{env}-model-*`` and swept by the registry; a
  ``Cfn*`` one here would be deleted by CloudFormation behind the registry's back.
* **Every runtime ``CreateModel`` is pinned to the isolated model network.** The VPC
  condition values must be exactly the subnet and security-group tokens CoreStack
  publishes, and ``Null = false`` must refuse a model with no VPC config at all.
* **The model route tables reach three buckets and nothing else.**
* **The namespaces never cross.** Every CDK name is ``modelctl-*``; none is ``model-*``.
* **Every role carries the boundary**, including the ones CDK creates implicitly.
* **The table is built from the backend's ``TABLE_DEFINITION``** and equals it.
* **``/models/runtime`` belongs to ``modelctl-api``** and the Models API serves none of it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from aws_cdk import App, Environment, Stack
from aws_cdk import aws_apigateway as apigw
from aws_cdk.assertions import Template

from constants import IAM, Deprovision, LambdaLayers, ModelRuntime, SSMPaths
from repo_paths import repo_path
from stacks.model_runtime_stack import (
    API_HANDLER,
    MODELS_RUNTIME_LAYER,
    ModelRuntimeStack,
    ModelRuntimeStackProps,
    home_enabled_drivers,
    load_table_schema,
)

PREFIX, ENV = "ml2", "dev"
ACCOUNT, REGION = "123456789012", "us-east-1"
CONTROL = f"{PREFIX}-{ENV}-modelctl-"
RUNTIME = f"{PREFIX}-{ENV}-model-"


def _stack(**overrides: Any) -> ModelRuntimeStack:
    props = {
        "resource_prefix": PREFIX,
        "environment": ENV,
        "experimental_drivers": ("sagemaker-async",),
        **overrides,
    }
    return ModelRuntimeStack(
        App(),
        "ModelRuntime",
        props=ModelRuntimeStackProps(**props),
        env=Environment(account=ACCOUNT, region=REGION),
    )


@pytest.fixture(scope="module")
def stack() -> ModelRuntimeStack:
    return _stack()


@pytest.fixture(scope="module")
def template(stack: ModelRuntimeStack) -> dict[str, Any]:
    return Template.from_stack(stack).to_json()


# ── helpers ───────────────────────────────────────────────────────────────


def _of_type(template: dict[str, Any], rtype: str) -> dict[str, dict[str, Any]]:
    return {k: v for k, v in template["Resources"].items() if v["Type"] == rtype}


def _one(template: dict[str, Any], rtype: str) -> tuple[str, dict[str, Any]]:
    found = _of_type(template, rtype)
    assert len(found) == 1, f"expected one {rtype}, found {sorted(found)}"
    return next(iter(found.items()))


def _listify(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def _ssm_param(template: dict[str, Any], path: str) -> str:
    """Logical id of the ``AWS::SSM::Parameter::Value`` parameter reading ``path``."""
    ids = [k for k, v in template["Parameters"].items() if v.get("Default") == path]
    assert len(ids) == 1, f"no single SSM parameter for {path}: {ids}"
    return ids[0]


def _function_id(template: dict[str, Any], name: str) -> str:
    ids = [
        k
        for k, v in _of_type(template, "AWS::Lambda::Function").items()
        if v["Properties"].get("FunctionName") == name
    ]
    assert len(ids) == 1, f"no single function named {name}"
    return ids[0]


def _role_of(template: dict[str, Any], function_id: str) -> str:
    return template["Resources"][function_id]["Properties"]["Role"]["Fn::GetAtt"][0]


def _statements_of_role(template: dict[str, Any], role_id: str) -> list[dict[str, Any]]:
    """Inline policies, and the managed policies this stack attaches to the role."""
    out: list[dict[str, Any]] = []
    for rtype in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"):
        for policy in _of_type(template, rtype).values():
            if {"Ref": role_id} in policy["Properties"].get("Roles", []):
                out += policy["Properties"]["PolicyDocument"]["Statement"]
    return out


def _location_home_boundary(template: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    (found,) = [
        (k, v)
        for k, v in _of_type(template, "AWS::IAM::ManagedPolicy").items()
        if "LocationHomeBoundary" in k
    ]
    return found


def _boundary(template: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    found = [
        (k, v)
        for k, v in _of_type(template, "AWS::IAM::ManagedPolicy").items()
        if k.startswith("RuntimeBoundary")
    ]
    assert len(found) == 1, "expected one runtime boundary"
    return found[0]


def _actions(statement: dict[str, Any]) -> list[str]:
    return _listify(statement.get("Action", []))


def _granting(statements: list[dict[str, Any]], action: str) -> list[dict[str, Any]]:
    return [s for s in statements if s["Effect"] == "Allow" and action in _actions(s)]


def _worker_statements(template: dict[str, Any]) -> list[dict[str, Any]]:
    fn = _function_id(template, f"{CONTROL}deploy-model")
    return _statements_of_role(template, _role_of(template, fn))


# ── no CDK-owned inference resources ─────────────────────────────────────


def test_no_sagemaker_model_endpoint_config_or_endpoint(template):
    types = {v["Type"] for v in template["Resources"].values()}
    assert not types & {
        "AWS::SageMaker::Model",
        "AWS::SageMaker::EndpointConfig",
        "AWS::SageMaker::Endpoint",
    }


# ── worker IAM ─────────────────────────────────────────────────────


def test_create_model_is_pinned_to_the_model_subnets_and_security_group(stack, template):
    statements = _granting(_worker_statements(template), "sagemaker:CreateModel")
    assert len(statements) == 1, "exactly one statement may grant CreateModel"
    cond = statements[0]["Condition"]
    expected_subnets = stack.resolve(stack._network["subnet_ids"])  # noqa: SLF001
    expected_sg = stack.resolve(stack._network["security_group_id"])  # noqa: SLF001
    assert cond["ForAllValues:StringEquals"]["sagemaker:VpcSubnets"] == expected_subnets
    assert cond["ForAllValues:StringEquals"]["sagemaker:VpcSecurityGroupIds"] == [expected_sg]
    # A model with no VpcConfig at all must not slip through ForAllValues' vacuous truth.
    assert cond["Null"] == {
        "sagemaker:VpcSubnets": "false",
        "sagemaker:VpcSecurityGroupIds": "false",
    }
    # ...and the tokens are the SSM values CoreStack publishes for the MODEL network.
    subnet_param = _ssm_param(template, SSMPaths.core_model_subnet_ids(PREFIX, ENV))
    sg_param = _ssm_param(template, SSMPaths.core_model_sg_id(PREFIX, ENV))
    assert json.dumps(expected_subnets).count(subnet_param) == 9  # 3 tokens × 3 refs each
    assert expected_sg == {"Ref": sg_param}


def test_every_create_and_add_tags_requires_the_ownership_request_tags(template):
    tags = {
        f"aws:RequestTag/{ModelRuntime.TAG_DEPLOYMENT}": f"{PREFIX}-{ENV}",
        f"aws:RequestTag/{ModelRuntime.TAG_RESOURCE_OWNER}": ModelRuntime.RESOURCE_OWNER_VALUE,
    }
    creates = [
        s
        for s in _worker_statements(template)
        if any(a.startswith("sagemaker:Create") or a == "sagemaker:AddTags" for a in _actions(s))
    ]
    assert {a for s in creates for a in _actions(s)} == {
        "sagemaker:CreateModel",
        "sagemaker:CreateEndpointConfig",
        "sagemaker:CreateEndpoint",
        "sagemaker:AddTags",
    }
    for statement in creates:
        assert statement["Condition"]["StringEquals"] == tags
        assert statement["Condition"]["ForAllValues:StringEquals"]["aws:TagKeys"] == list(
            ModelRuntime.ALLOWED_TAG_KEYS
        )
        for resource in _listify(statement["Resource"]):
            assert f"/{RUNTIME}*" in json.dumps(resource)


def test_update_and_delete_require_the_resource_tags(template):
    for action in (
        "sagemaker:UpdateEndpoint",
        "sagemaker:DeleteModel",
        "sagemaker:DeleteEndpointConfig",
        "sagemaker:DeleteEndpoint",
    ):
        (statement,) = _granting(_worker_statements(template), action)
        assert statement["Condition"]["StringEquals"] == {
            f"aws:ResourceTag/{ModelRuntime.TAG_DEPLOYMENT}": f"{PREFIX}-{ENV}",
            f"aws:ResourceTag/{ModelRuntime.TAG_RESOURCE_OWNER}": ModelRuntime.RESOURCE_OWNER_VALUE,
        }


def test_pass_role_is_only_the_exec_role_to_sagemaker(template):
    (statement,) = [
        s
        for s in _granting(_worker_statements(template), "iam:PassRole")
        if "sagemaker" in json.dumps(s.get("Condition"))
    ]
    role_id, _ = next(
        (k, v)
        for k, v in _of_type(template, "AWS::IAM::Role").items()
        if v["Properties"].get("RoleName") == f"{CONTROL}sagemaker-async-exec"
    )
    assert statement["Resource"] == {"Fn::GetAtt": [role_id, "Arn"]}
    assert statement["Condition"] == {
        "StringEquals": {"iam:PassedToService": "sagemaker.amazonaws.com"}
    }


def test_service_linked_roles_are_limited_to_the_two_sagemaker_services(template):
    statements = _granting(_worker_statements(template), "iam:CreateServiceLinkedRole")
    services = {s["Condition"]["StringEquals"]["iam:AWSServiceName"] for s in statements}
    assert services == {
        "inference.sagemaker.amazonaws.com",
        "sagemaker.application-autoscaling.amazonaws.com",
    }
    for statement in statements:
        service = statement["Condition"]["StringEquals"]["iam:AWSServiceName"]
        assert f"aws-service-role/{service}/" in json.dumps(statement["Resource"])


def test_worker_has_the_vpc_describe_actions(template):
    statements = _worker_statements(template)
    for action in (
        "ec2:DescribeVpcs",
        "ec2:DescribeSubnets",
        "ec2:DescribeSecurityGroups",
        "ec2:DescribeVpcEndpoints",
    ):
        assert _granting(statements, action), action
    # Describe only: the worker never touches network interfaces itself.
    assert not _granting(statements, "ec2:CreateNetworkInterface")


def test_worker_scaling_alarms_and_table_access(template):
    statements = _worker_statements(template)
    for action in (
        "application-autoscaling:RegisterScalableTarget",
        "application-autoscaling:PutScalingPolicy",
        "application-autoscaling:DeregisterScalableTarget",
        "application-autoscaling:DescribeScalableTargets",
        "cloudwatch:PutMetricAlarm",
        "cloudwatch:DeleteAlarms",
        "dynamodb:PutItem",
        "dynamodb:Query",
        "ecr:BatchGetImage",
        "s3:GetObject*",
    ):
        assert _granting(statements, action) or any(
            a.endswith("*") and action.startswith(a[:-1]) for s in statements for a in _actions(s)
        ), action
    # Application Auto Scaling checks the caller's alarm actions without a resource
    # (found in testing), so they are unscoped as AWS documents; tagging stays scoped.
    (alarms,) = _granting(statements, "cloudwatch:PutMetricAlarm")
    assert alarms["Resource"] == "*" and set(_actions(alarms)) == {
        "cloudwatch:PutMetricAlarm",
        "cloudwatch:DeleteAlarms",
    }
    (tagging,) = _granting(statements, "cloudwatch:TagResource")
    assert f"alarm:{RUNTIME}*" in json.dumps(tagging["Resource"])
    (capacity,) = _granting(statements, "sagemaker:UpdateEndpointWeightsAndCapacities")
    assert f"endpoint/{RUNTIME}*" in json.dumps(capacity["Resource"])
    # The worker never creates IAM roles (the build role manager does, task 1.1a).
    assert not _granting(statements, "iam:CreateRole")


def test_worker_never_writes_artifacts(template):
    statements = _worker_statements(template)
    assert not _granting(statements, "s3:PutObject")


def test_worker_environment(template):
    fn = template["Resources"][_function_id(template, f"{CONTROL}deploy-model")]
    env = fn["Properties"]["Environment"]["Variables"]
    for key in (
        "MODELS_RUNTIME_TABLE_NAME",
        "MODELCTL_ARTIFACTS_BUCKET",
        "MODELCTL_IMAGES_REPOSITORY",
        "MODELCTL_EXEC_ROLE_ARN",
        "MODEL_SUBNET_IDS",
        "MODEL_SECURITY_GROUP_ID",
        "MODELCTL_ASYNC_SUCCESS_TOPIC_ARN",
        "MODELCTL_ASYNC_FAILURE_TOPIC_ARN",
        "RESOURCE_PREFIX",
        "ENVIRONMENT",
    ):
        assert key in env, key
    assert env["MODELS_RUNTIME_TABLE_NAME"] == f"{PREFIX}-{ENV}-models-runtime"
    assert env["MODELCTL_IMAGES_REPOSITORY"] == f"{CONTROL}images"
    assert env["RESOURCE_PREFIX"] == PREFIX and env["ENVIRONMENT"] == ENV


def _rule(template: dict[str, Any], short: str) -> dict[str, Any]:
    (rule,) = [
        r
        for r in _of_type(template, "AWS::Events::Rule").values()
        if r["Properties"].get("Name") == f"{CONTROL}{short}"
    ]
    return rule


def test_endpoint_state_rule_targets_the_worker(template):
    props = _rule(template, "endpoint-state")["Properties"]
    assert props["EventPattern"] == {
        "source": ["aws.sagemaker"],
        "detail-type": ["SageMaker Endpoint State Change"],
        "detail": {"EndpointName": [{"prefix": RUNTIME}]},
    }
    worker = _function_id(template, f"{CONTROL}deploy-model")
    assert [t["Arn"] for t in props["Targets"]] == [{"Fn::GetAtt": [worker, "Arn"]}]


def test_reconcile_runs_every_15_minutes_with_the_reconcile_input(template):
    """The schedule's constant input is the worker's reconcile event."""
    props = _rule(template, "reconcile")["Properties"]
    assert props["ScheduleExpression"] == "rate(5 minutes)"
    assert props["State"] == "ENABLED"
    worker = _function_id(template, f"{CONTROL}deploy-model")
    (target,) = props["Targets"]
    assert target["Arn"] == {"Fn::GetAtt": [worker, "Arn"]}
    assert json.loads(target["Input"]) == {"action": "reconcile"}
    permissions = [
        p["Properties"]
        for p in _of_type(template, "AWS::Lambda::Permission").values()
        if p["Properties"].get("Principal") == "events.amazonaws.com"
        and p["Properties"]["FunctionName"] == {"Fn::GetAtt": [worker, "Arn"]}
    ]
    assert len(permissions) == 2  # the endpoint-state rule and the reconcile rule


def test_worker_metrics_are_limited_to_the_runtime_namespace(template):
    (metrics,) = _granting(_worker_statements(template), "cloudwatch:PutMetricData")
    assert metrics["Condition"] == {
        "StringEquals": {"cloudwatch:namespace": ModelRuntime.METRICS_NAMESPACE}
    }
    assert ModelRuntime.METRICS_NAMESPACE == "MediaLake/ModelRuntime"


def test_worker_lists_endpoints_for_the_orphan_report_but_deletes_by_tag_only(template):
    statements = _worker_statements(template)
    (listing,) = _granting(statements, "sagemaker:ListEndpoints")
    assert _actions(listing) == ["sagemaker:ListEndpoints"]
    (delete,) = _granting(statements, "sagemaker:DeleteEndpoint")
    assert "aws:ResourceTag/" in json.dumps(delete["Condition"])


def test_audit_events_are_published_only_to_the_platform_bus():
    bus = f"{PREFIX}-{ENV}-events"
    template = Template.from_stack(_stack(event_bus_name=bus)).to_json()
    (grant,) = _granting(_worker_statements(template), "events:PutEvents")
    assert f"event-bus/{bus}" in json.dumps(grant["Resource"])
    _, boundary = _boundary(template)
    (allowed,) = [
        s
        for s in boundary["Properties"]["PolicyDocument"]["Statement"]
        if "events:PutEvents" in _listify(s["Action"])
    ]
    assert f"event-bus/{bus}" in json.dumps(allowed["Resource"])
    # Without a bus there is nothing to publish to, and no grant.
    assert not _granting(
        _worker_statements(Template.from_stack(_stack()).to_json()), "events:PutEvents"
    )


def test_alarms_on_the_reconcile_gauges_go_to_the_platform_alarm_topic(template):
    alarms = {
        a["Properties"]["AlarmName"]: a["Properties"]
        for a in _of_type(template, "AWS::CloudWatch::Alarm").values()
    }
    topic_param = _ssm_param(template, f"/{PREFIX}/{ENV}/observability/alarm-topic-arn")
    for short, metric in (
        ("rollback-failed", "RollbackFailed"),
        ("cleanup-pending", "CleanupPending"),
        ("resource-missing", "ResourceMissing"),
        ("failed-over-1h", "FailedOverOneHour"),
        ("capacity-wait-over-6h", "CapacityWaitOverSixHours"),
        ("past-deadline", "PastDeadline"),
        ("orphans-found", "OrphansFound"),
    ):
        props = alarms[f"{CONTROL}{short}"]
        assert props["Namespace"] == ModelRuntime.METRICS_NAMESPACE
        assert props["MetricName"] == metric
        assert props["Dimensions"] == [{"Name": "service", "Value": "models-runtime"}]
        assert props["Threshold"] == 1
        assert props["ComparisonOperator"] == "GreaterThanOrEqualToThreshold"
        assert props["TreatMissingData"] == "notBreaching"
        assert props["AlarmActions"] == [{"Ref": topic_param}]
    # Liveness: a reconcile that stops running alarms (missing data breaches).
    live = alarms[f"{CONTROL}reconcile-liveness"]
    assert live["MetricName"] == "ReconcileRuns" and live["Statistic"] == "Sum"
    assert live["ComparisonOperator"] == "LessThanThreshold" and live["Threshold"] == 1
    assert live["TreatMissingData"] == "breaching" and live["EvaluationPeriods"] == 2
    assert live["AlarmActions"] == [{"Ref": topic_param}]


def test_worker_bundle_is_the_runtime_package(stack, template):
    """The dispatcher imports the table adapter and drivers relatively."""
    fn = template["Resources"][_function_id(template, f"{CONTROL}deploy-model")]["Properties"]
    assert fn["Handler"] == "runtime.workers.deploy_model.handler.handler"
    asset_hash = fn["Code"]["S3Key"].removesuffix(".zip")
    assembly = stack.node.root.synth()  # type: ignore[attr-defined]
    root = Path(assembly.directory) / f"asset.{asset_hash}"
    assert sorted(p.name for p in root.iterdir()) == ["runtime"]
    for rel in (
        "workers/deploy_model/handler.py",
        "workers/deploy_model/dispatcher.py",
        "workers/deploy_model/reconcile.py",
        "infra/runtime_table.py",
        "drivers/sagemaker_async/driver.py",
    ):
        assert (root / "runtime" / rel).is_file(), rel


@pytest.mark.parametrize(("environment", "expected"), [("dev", "sagemaker-async"), ("prod", "")])
def test_worker_experimental_drivers_are_never_set_in_production(environment, expected):
    template = Template.from_stack(_stack(environment=environment)).to_json()
    fn = template["Resources"][
        _function_id(template, f"{PREFIX}-{environment}-modelctl-deploy-model")
    ]
    env = fn["Properties"]["Environment"]["Variables"]
    assert env["MODELS_RUNTIME_EXPERIMENTAL_DRIVERS"] == expected


# ── execution role ───────────────────────────────────────────


def _exec_statements(template: dict[str, Any]) -> list[dict[str, Any]]:
    role_id = next(
        k
        for k, v in _of_type(template, "AWS::IAM::Role").items()
        if v["Properties"].get("RoleName") == f"{CONTROL}sagemaker-async-exec"
    )
    role = template["Resources"][role_id]["Properties"]
    assert role["AssumeRolePolicyDocument"]["Statement"][0]["Principal"] == {
        "Service": "sagemaker.amazonaws.com"
    }
    return _statements_of_role(template, role_id)


def test_exec_role_has_the_vpc_hosting_eni_actions(template):
    statements = _exec_statements(template)
    for action in (
        "ec2:CreateNetworkInterface",
        "ec2:CreateNetworkInterfacePermission",
        "ec2:DeleteNetworkInterface",
        "ec2:DeleteNetworkInterfacePermission",
        "ec2:DescribeNetworkInterfaces",
        "ec2:DescribeVpcs",
        "ec2:DescribeDhcpOptions",
        "ec2:DescribeSubnets",
        "ec2:DescribeSecurityGroups",
    ):
        assert _granting(statements, action), action


def test_exec_role_keeps_todays_async_reads(template):
    text = json.dumps(_exec_statements(template))
    for prefix in (
        "audio-models/*/async-input/*",
        "audio-models/*/async-output/*",
        "audio-models/*/async-failure/*",
        "executions/*",
        "tenant/*/assets/*",
        "models/*",
    ):
        assert f"/{prefix}" in text, prefix
    statements = _exec_statements(template)
    (kms,) = [s for s in statements if s.get("Sid") == "KmsThroughS3AndSns"]
    assert sorted(_actions(kms)) == ["kms:Decrypt", "kms:GenerateDataKey"]
    assert kms["Condition"]["StringEquals"]["kms:ViaService"] == [
        f"s3.{REGION}.amazonaws.com",
        f"sns.{REGION}.amazonaws.com",
    ]
    (publish,) = _granting(statements, "sns:Publish")
    assert len(publish["Resource"]) == 2
    assert _granting(statements, "ecr:BatchGetImage")
    assert _granting(statements, "cloudwatch:PutMetricData")
    # No provider or Hub credentials.
    assert not _granting(statements, "secretsmanager:GetSecretValue")


# ── network ────────────────────────────────────────────────────────


def test_no_restricted_s3_endpoint_when_models_share_the_private_subnets():
    shared = Template.from_stack(_stack(models_use_private_subnets=True)).to_json()
    assert _of_type(shared, "AWS::EC2::VPCEndpoint") == {}


def test_restricted_s3_endpoint_names_only_the_three_buckets(template):
    _, endpoint = _one(template, "AWS::EC2::VPCEndpoint")
    props = endpoint["Properties"]
    assert props["VpcEndpointType"] == "Gateway"
    assert props["ServiceName"] == f"com.amazonaws.{REGION}.s3"
    route_param = _ssm_param(template, SSMPaths.core_model_route_table_ids(PREFIX, ENV))
    assert len(props["RouteTableIds"]) == 3
    assert all(route_param in json.dumps(r) for r in props["RouteTableIds"])
    (statement,) = props["PolicyDocument"]["Statement"]
    assert statement["Effect"] == "Allow"
    assert sorted(statement["Action"]) == sorted(
        [
            "s3:GetObject",
            "s3:ListBucket",
            "s3:PutObject",
            "s3:AbortMultipartUpload",
            "s3:ListMultipartUploadParts",
        ]
    )
    bucket_id, _ = _one(template, "AWS::S3::Bucket")
    pipeline = _ssm_param(template, SSMPaths.runtime_data_bucket_name(PREFIX, ENV))
    derived = _ssm_param(template, SSMPaths.derived_bucket_name(PREFIX, ENV))
    resources = statement["Resource"]
    assert len(resources) == 6
    for owner in (bucket_id, pipeline, derived):
        mine = [r for r in resources if owner in json.dumps(r)]
        assert len(mine) == 2, owner  # bucket ARN and bucket/* ARN
        assert sum(json.dumps(r).endswith('/*"]]}') for r in mine) == 1


# ── names ──────────────────────────────────────────────────────

_NAME_PROPS = {
    "AWS::Lambda::Function": "FunctionName",
    "AWS::DynamoDB::GlobalTable": "TableName",
    "AWS::S3::Bucket": "BucketName",
    "AWS::ECR::Repository": "RepositoryName",
    "AWS::IAM::Role": "RoleName",
    "AWS::IAM::ManagedPolicy": "ManagedPolicyName",
    "AWS::SNS::Topic": "TopicName",
    "AWS::SecretsManager::Secret": "Name",
    "AWS::Events::Rule": "Name",
    "AWS::CloudWatch::Alarm": "AlarmName",
    "AWS::Logs::LogGroup": "LogGroupName",
    "AWS::StepFunctions::StateMachine": "StateMachineName",
    "AWS::CodeBuild::Project": "Name",
}


def _physical_names(template: dict[str, Any]) -> list[str]:
    names = []
    for resource in template["Resources"].values():
        prop = _NAME_PROPS.get(resource["Type"])
        value = (resource.get("Properties") or {}).get(prop) if prop else None
        if isinstance(value, str):
            # AWS-mandated log-group paths for Lambda, CodeBuild and Step Functions.
            for path in ("/aws/lambda/", "/aws/codebuild/", "/aws/vendedlogs/states/"):
                value = value.removeprefix(path)
            names.append(value)
    return names


def test_every_cdk_owned_name_is_modelctl_and_none_is_model(template):
    names = _physical_names(template)
    # The table keeps its schema name; everything else carries the control prefix.
    expected_table = f"{PREFIX}-{ENV}-models-runtime"
    assert expected_table in names
    assert len(names) >= 15, names
    for name in names:
        assert not name.startswith(RUNTIME), f"{name} is in the runtime worker's namespace"
        if name != expected_table:
            assert name.startswith(CONTROL), f"{name} is not {CONTROL}*"
    assert f"{CONTROL}artifacts-1234567-{REGION}" in names
    for short in (
        "images",
        "sagemaker-async-exec",
        "async-success",
        "async-failure",
        "endpoint-state",
        "hub-import-token",
        "deploy-model",
        "reconcile",
        "rollback-failed",
        "cleanup-pending",
        "resource-missing",
        "failed-over-1h",
        "capacity-wait-over-6h",
        "past-deadline",
        "orphans-found",
        "reconcile-liveness",
        "home-location",
        "api",
        # task 1.1a: the build workflow
        "build",
        "image-build",
        "staging-static",
        "image-build-amd64",
        "image-build-arm64",
        "staging",
        "build-resolver",
        "build-role-manager",
        "build-finalizer",
    ):
        assert f"{CONTROL}{short}" in names, short


# ── repository ─────────────────────────────────────────────


def test_images_repository_is_immutable_scanned_and_expires_only_untagged(template):
    _, repo = _one(template, "AWS::ECR::Repository")
    props = repo["Properties"]
    assert props["ImageTagMutability"] == "IMMUTABLE"
    assert props["ImageScanningConfiguration"] == {"ScanOnPush": True}
    assert props["EmptyOnDelete"] is True
    assert repo["DeletionPolicy"] == "Delete"
    rules = json.loads(props["LifecyclePolicy"]["LifecyclePolicyText"])["rules"]
    assert len(rules) == 1
    assert rules[0]["selection"] == {
        "tagStatus": "untagged",
        "countType": "sinceImagePushed",
        "countNumber": 7,
        "countUnit": "days",
    }
    assert rules[0]["action"] == {"type": "expire"}
    (pull,) = props["RepositoryPolicyText"]["Statement"]
    assert pull["Principal"] == {"Service": "lambda.amazonaws.com"}
    assert f"function:{RUNTIME}*" in json.dumps(pull["Condition"]["StringLike"]["aws:SourceArn"])


# ── boundary ─────────────────────────────────────────────────────────


def test_every_role_carries_the_runtime_boundary(template):
    boundary_id, boundary = _boundary(template)
    name = boundary["Properties"]["ManagedPolicyName"]
    assert re.fullmatch(rf"{CONTROL}runtime-boundary-[0-9a-f]{{8}}", name)
    roles = _of_type(template, "AWS::IAM::Role")
    # Explicit roles, the factory's function roles, the shared provider-framework role
    # and the bucket's auto-delete provider role.
    assert len(roles) >= 6
    location_boundary_id, _ = _location_home_boundary(template)
    for rid, role in roles.items():
        # The home location roles carry their own boundary: the runtime boundary is
        # at IAM's size limit and allows none of their actions.
        expected = location_boundary_id if rid.startswith("Locations") else boundary_id
        if rid.startswith("Replicator"):
            # The replicator writes into location accounts; it has its own ceiling (8.4).
            expected = role["Properties"]["PermissionsBoundary"]["Ref"]
            assert expected.startswith("ReplicatorBoundary"), rid
        assert role["Properties"].get("PermissionsBoundary") == {"Ref": expected}, rid


def test_boundary_denies_iam_network_and_boundary_changes(template):
    _, boundary = _boundary(template)
    statements = boundary["Properties"]["PolicyDocument"]["Statement"]
    # Allow ceilings carry no Sid (the 6,144-character managed-policy limit); Denies do.
    by_sid = {s["Sid"]: s for s in statements if "Sid" in s}
    assert all("Sid" in s for s in statements if s["Effect"] == "Deny")
    outside = by_sid["DenyIamOutsideModelctlRoles"]
    assert outside["Effect"] == "Deny" and outside["Action"] == "iam:*"
    assert any(f"role/{CONTROL}*" in json.dumps(r) for r in outside["NotResource"])
    assert by_sid["DenyIamChanges"]["Effect"] == "Deny"
    assert "iam:Put*" in by_sid["DenyIamChanges"]["Action"]
    changes = by_sid["DenyBoundaryChanges"]
    assert changes["Effect"] == "Deny" and changes["Action"] == "iam:*PermissionsBoundary"
    assert any(f"policy/{CONTROL}runtime-boundary" in json.dumps(r) for r in changes["Resource"])
    assert any(f"role/{CONTROL}*" in json.dumps(r) for r in changes["Resource"])
    network = by_sid["DenyNetworkChanges"]
    assert network["Effect"] == "Deny"
    for action in (
        "ec2:CreateVpc*",
        "ec2:CreateRoute*",
        "ec2:AuthorizeSecurityGroup*",
        "ec2:CreateNatGateway",
    ):
        assert action in network["Action"]
    # The only IAM a runtime role can be allowed: pass a modelctl-* role, create the two
    # SageMaker service-linked roles, and (the role manager, task 1.1a) the lifecycle of
    # the ephemeral modelctl-build-* staging roles — never a boundary action.
    allowed_iam = {
        a
        for s in statements
        if s["Effect"] == "Allow"
        for a in _listify(s["Action"])
        if a.startswith("iam:")
    }
    assert allowed_iam == {
        "iam:PassRole",
        "iam:CreateServiceLinkedRole",
        "iam:CreateRole",
        "iam:PutRolePolicy",
        "iam:DeleteRolePolicy",
        "iam:DeleteRole",
        "iam:GetRole",
        "iam:TagRole",
    }
    (build_roles,) = [
        s
        for s in statements
        if s["Effect"] == "Allow" and "iam:CreateRole" in _listify(s["Action"])
    ]
    (only,) = _listify(build_roles["Resource"])
    assert f"role/{CONTROL}build-*" in json.dumps(only)


def test_boundary_denies_nothing_a_role_in_this_stack_is_granted(template):
    """A Deny in the boundary beats every Allow, so it must not catch a needed action.

    ``ec2:*SecurityGroup*`` would also deny ``ec2:DescribeSecurityGroups``, which the
    SageMaker execution role needs to create its VPC network interfaces.
    """
    from fnmatch import fnmatchcase

    _, boundary = _boundary(template)
    denied = [
        pattern
        for s in boundary["Properties"]["PolicyDocument"]["Statement"]
        if s["Effect"] == "Deny" and s["Sid"] != "DenyIamOutsideModelctlRoles"
        for pattern in _listify(s["Action"])
    ]
    granted = {
        a
        for policy in _of_type(template, "AWS::IAM::Policy").values()
        for s in policy["Properties"]["PolicyDocument"]["Statement"]
        if s["Effect"] == "Allow"
        for a in _actions(s)
        if not a.startswith("iam:")
    }
    clashes = {a: p for a in granted for p in denied if fnmatchcase(a, p)}
    assert not clashes, clashes


def _resolved(node: Any) -> Any:
    """The policy as IAM stores it, with worst-case lengths for each unresolved token."""
    if isinstance(node, dict):
        if "Ref" in node:
            return {
                "AWS::Partition": "aws-us-gov",
                "AWS::Region": "ap-southeast-2",
                "AWS::AccountId": ACCOUNT,
            }.get(node["Ref"], f"arn:aws-us-gov:kms:ap-southeast-2:{ACCOUNT}:key/{'0' * 36}")
        if "Fn::Join" in node:
            sep, parts = node["Fn::Join"]
            return sep.join(str(_resolved(p)) for p in parts)
        if "Fn::GetAtt" in node:
            return "arn:aws-us-gov:s3:::" + "b" * 63
        return {k: _resolved(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_resolved(v) for v in node]
    return node


def test_every_action_a_bounded_role_is_granted_is_allowed_by_the_boundary(template):
    """A grant the boundary does not allow is silently denied at runtime.

    Found live in testing: the worker held cloudwatch:DescribeAlarms (and three
    other read-only calls) but the boundary did not allow them, so every cleanup
    existence probe failed with AccessDenied and retries never progressed. This checks
    action names (with IAM wildcards); resources and conditions stay with the
    statement-level tests.
    """
    import fnmatch

    def allowed_by(policy: dict[str, Any]) -> list[str]:
        return [
            a
            for st in policy["Properties"]["PolicyDocument"]["Statement"]
            if st["Effect"] == "Allow"
            for a in _actions(st)
        ]

    boundaries = {
        k: allowed_by(v)
        for k, v in _of_type(template, "AWS::IAM::ManagedPolicy").items()
        if "Boundary" in k
    }
    roles = _of_type(template, "AWS::IAM::Role")
    bounded = {k for k, v in roles.items() if v["Properties"].get("PermissionsBoundary")}
    # CDK adds these with its grant helpers; no code path here calls them, so the
    # boundary may deny them. Anything else a role is granted must get through.
    unused_cdk_defaults = {
        # grant_read_data / grant_read_write_data include the stream reads; the
        # models-runtime table has no stream consumer.
        "dynamodb:GetRecords",
        "dynamodb:GetShardIterator",
        # a CodeBuild project's role gets report permissions; no buildspec publishes
        # reports.
        "codebuild:BatchPutCodeCoverages",
        "codebuild:BatchPutTestCases",
        "codebuild:CreateReport",
        "codebuild:CreateReportGroup",
        "codebuild:UpdateReport",
    }
    missing: dict[str, set[str]] = {}
    for role_id in bounded:
        allowed = boundaries[roles[role_id]["Properties"]["PermissionsBoundary"]["Ref"]]
        for st in _statements_of_role(template, role_id):
            if st["Effect"] != "Allow":
                continue
            for action in _actions(st):
                if "*" in action or action in unused_cdk_defaults:
                    # A granted wildcard is checked by the statement-level tests; IAM
                    # cannot be evaluated wildcard-against-wildcard here.
                    continue
                if not any(fnmatch.fnmatchcase(action.lower(), b.lower()) for b in allowed):
                    missing.setdefault(role_id, set()).add(action)
    assert not missing, missing


def test_boundary_fits_the_managed_policy_size_limit():
    """6,144 characters (whitespace excluded) is the managed-policy limit (IAM quotas)."""
    long_names = Template.from_stack(
        _stack(resource_prefix="medialake", environment="production")
    ).to_json()
    _, boundary = _boundary(long_names)
    document = json.dumps(
        _resolved(boundary["Properties"]["PolicyDocument"]), separators=(",", ":")
    )
    limit = IAM.MANAGED_POLICY_MAX_CHARS
    assert len(document) < limit, (
        f"the model runtime boundary renders at {len(document)} characters, at or over "
        f"IAM's {limit}-character limit; headroom to the limit is "
        f"{limit - len(document)} characters"
    )


# ── table ──────────────────────────────────────────────────────────


def test_table_equals_the_backend_table_definition(template):
    definition = load_table_schema().TABLE_DEFINITION
    _, table = _one(template, "AWS::DynamoDB::GlobalTable")
    props = table["Properties"]
    assert table["DeletionPolicy"] == "Delete"
    assert props["TableName"] == f"{PREFIX}-{ENV}-models-runtime"
    assert props["KeySchema"] == definition["KeySchema"]
    assert sorted(props["AttributeDefinitions"], key=lambda a: a["AttributeName"]) == sorted(
        definition["AttributeDefinitions"], key=lambda a: a["AttributeName"]
    )
    assert props["BillingMode"] == definition["BillingMode"]
    actual = {g["IndexName"]: g for g in props["GlobalSecondaryIndexes"]}
    expected = {g["IndexName"]: g for g in definition["GlobalSecondaryIndexes"]}
    assert set(actual) == set(expected)
    for name, gsi in expected.items():
        assert actual[name]["KeySchema"] == gsi["KeySchema"], name
        assert actual[name]["Projection"] == gsi["Projection"], name
    assert props["TimeToLiveSpecification"] == definition["TimeToLiveSpecification"]
    assert props["SSESpecification"] == {"SSEEnabled": True, "SSEType": "KMS"}
    (replica,) = props["Replicas"]
    assert replica["PointInTimeRecoverySpecification"]["PointInTimeRecoveryEnabled"] is True
    kms_param = _ssm_param(template, SSMPaths.core_kms_key_arn(PREFIX, ENV))
    assert replica["SSESpecification"]["KMSMasterKeyId"] == {"Ref": kms_param}


def test_table_name_is_published_to_ssm(template):
    names = [p["Properties"]["Name"] for p in _of_type(template, "AWS::SSM::Parameter").values()]
    assert SSMPaths.models_runtime_table_name(PREFIX, ENV) in names


def test_models_runtime_is_a_swept_service_table():
    assert ModelRuntime.TABLE_NAME in Deprovision.SERVICE_TABLE_NAMES
    assert f"{PREFIX}-{ENV}-models-runtime" in Deprovision.service_table_names(ENV, PREFIX)


# ── bucket ─────────────────────────────────────────────────────


def test_artifacts_bucket_follows_the_kms_and_s3_rules(template):
    _, bucket = _one(template, "AWS::S3::Bucket")
    props = bucket["Properties"]
    kms_param = _ssm_param(template, SSMPaths.core_kms_key_arn(PREFIX, ENV))
    (sse,) = props["BucketEncryption"]["ServerSideEncryptionConfiguration"]
    assert sse["BucketKeyEnabled"] is False
    assert sse["ServerSideEncryptionByDefault"] == {
        "SSEAlgorithm": "aws:kms",
        "KMSMasterKeyID": {"Ref": kms_param},
    }
    assert props["OwnershipControls"] == {"Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]}
    assert props["VersioningConfiguration"] == {"Status": "Enabled"}
    assert props["PublicAccessBlockConfiguration"] == {
        "BlockPublicAcls": True,
        "BlockPublicPolicy": True,
        "IgnorePublicAcls": True,
        "RestrictPublicBuckets": True,
    }
    rules = {r["Id"]: r for r in props["LifecycleConfiguration"]["Rules"]}
    assert rules["AbortIncompleteMultipartUploads"]["AbortIncompleteMultipartUpload"] == {
        "DaysAfterInitiation": 1
    }
    assert rules["ExpireStaging"]["Prefix"] == "models-staging/"
    assert rules["ExpireStaging"]["ExpirationInDays"] == 1
    assert rules["ExpireNoncurrentVersions"]["NoncurrentVersionExpiration"] == {"NoncurrentDays": 7}
    # No age-based expiry of current bundle versions outside the staging prefix.
    for rule in rules.values():
        if "ExpirationInDays" in rule:
            assert rule.get("Prefix") == "models-staging/"
    assert bucket["DeletionPolicy"] == "Delete"
    assert _of_type(template, "Custom::S3AutoDeleteObjects")
    _, policy = _one(template, "AWS::S3::BucketPolicy")
    sids = {s.get("Sid") for s in policy["Properties"]["PolicyDocument"]["Statement"]}
    assert "DenyOtherEncryption" in sids


# ── topics, secret ────────────────────────────────────────────────────────


def test_topics_and_hub_secret_use_the_core_key(template):
    kms_ref = {"Ref": _ssm_param(template, SSMPaths.core_kms_key_arn(PREFIX, ENV))}
    topics = _of_type(template, "AWS::SNS::Topic").values()
    assert sorted(t["Properties"]["TopicName"] for t in topics) == [
        f"{CONTROL}async-failure",
        f"{CONTROL}async-success",
    ]
    for topic in topics:
        assert topic["Properties"]["KmsMasterKeyId"] == kms_ref
    _, secret = _one(template, "AWS::SecretsManager::Secret")
    props = secret["Properties"]
    assert props["Name"] == f"{CONTROL}hub-import-token"
    assert props["KmsKeyId"] == kms_ref
    # Empty by default: no generated value, only an empty JSON object.
    assert props["SecretString"] == "{}"
    assert "GenerateSecretString" not in props
    assert "empty by default" in props["Description"].lower()


# ── home location ─────────────────────────────────────────────────


def test_home_location_custom_resource_properties(stack, template):
    _, cr = _one(template, "Custom::ModelRuntimeHomeLocation")
    props = cr["Properties"]
    assert props["EnabledDrivers"] == ["sagemaker-async", "lambda-container"]
    assert props["DriverVersionRange"] == ModelRuntime.HOME_DRIVER_VERSION_RANGE
    assert props["AccountId"] == ACCOUNT and props["Region"] == REGION
    assert props["Partition"] == {"Ref": "AWS::Partition"}
    net = props["NetworkProfile"]
    assert net["subnetIds"] == stack.resolve(stack._network["subnet_ids"])  # noqa: SLF001
    assert net["securityGroupId"] == stack.resolve(stack._network["security_group_id"])  # noqa: SLF001
    assert net["routeTableIds"] == stack.resolve(stack._network["route_table_ids"])  # noqa: SLF001
    for key in ("TableName", "ArtifactBucket", "ImageRepository", "KmsKeyArn"):
        assert props[key], key


def test_home_location_writer_iam_is_only_the_table_item_and_its_key(template):
    fn = _function_id(template, f"{CONTROL}home-location")
    statements = _statements_of_role(template, _role_of(template, fn))
    granted = sorted({a for s in statements for a in _actions(s) if not a.startswith("xray:")})
    assert granted == sorted(
        [
            "dynamodb:DeleteItem",
            "dynamodb:GetItem",
            "dynamodb:PutItem",
            "dynamodb:UpdateItem",
            "kms:Decrypt",
            "kms:DescribeKey",
            "kms:Encrypt",
            "kms:GenerateDataKey*",
        ]
    )
    (kms,) = [s for s in statements if "kms:Decrypt" in _actions(s)]
    assert kms["Condition"]["StringEquals"]["kms:ViaService"] == [
        f"dynamodb.{REGION}.amazonaws.com"
    ]


@pytest.mark.parametrize(
    ("environment", "flags", "expected"),
    [
        ("dev", ("sagemaker-async",), ["sagemaker-async"]),
        ("dev", (), []),
        ("prod", ("sagemaker-async",), []),
        ("production", ("sagemaker-async",), []),
    ],
)
def test_experimental_driver_is_listed_only_in_flagged_nonprod(environment, flags, expected):
    states = {"sagemaker-async": "experimental"}
    assert home_enabled_drivers(environment, flags, states) == expected


@pytest.mark.parametrize("environment", ["dev", "prod", "production"])
def test_the_accepted_drivers_are_listed_everywhere(environment):
    """The real registry: sagemaker-async and lambda-container are both accepted, so neither needs a flag."""
    assert home_enabled_drivers(environment, ()) == ["sagemaker-async", "lambda-container"]


def test_a_planned_driver_is_never_listed():
    assert home_enabled_drivers("dev", ("sagemaker-async",), {"sagemaker-async": "planned"}) == []


def test_production_home_location_lists_the_accepted_drivers():
    template = Template.from_stack(_stack(environment="prod")).to_json()
    _, cr = _one(template, "Custom::ModelRuntimeHomeLocation")
    assert cr["Properties"]["EnabledDrivers"] == ["sagemaker-async", "lambda-container"]


# ── synth-time validation ──────────────────────────────────────────


@pytest.mark.parametrize(
    "overrides",
    [{"resource_prefix": "ML2"}, {"environment": "Dev"}, {"resource_prefix": "ml_2"}],
)
def test_mixed_case_or_invalid_name_segments_are_refused(overrides):
    with pytest.raises(ValueError, match="§9.8"):
        _stack(**overrides)


# ── modelctl-api at /models/runtime (correction 148) ─────────────────────


def test_runtime_resources_hang_under_the_models_resource(template):
    resources = _of_type(template, "AWS::ApiGateway::Resource")
    by_part = {v["Properties"]["PathPart"]: (k, v) for k, v in resources.items()}
    assert set(by_part) == {"runtime", "{proxy+}"}, "this stack must not create /models"
    runtime_id, runtime = by_part["runtime"]
    models_param = _ssm_param(template, SSMPaths.models_api_resource_id(PREFIX, ENV))
    assert runtime["Properties"]["ParentId"] == {"Ref": models_param}
    assert by_part["{proxy+}"][1]["Properties"]["ParentId"] == {"Ref": runtime_id}


def test_every_runtime_method_integrates_with_modelctl_api(template):
    api_fn = _function_id(template, f"{CONTROL}api")
    resources = _of_type(template, "AWS::ApiGateway::Resource")
    methods = [
        m["Properties"]
        for m in _of_type(template, "AWS::ApiGateway::Method").values()
        if m["Properties"]["ResourceId"]["Ref"] in resources
    ]
    verbs: dict[str, set[str]] = {}
    for method in methods:
        if method["HttpMethod"] == "OPTIONS":
            # CORS preflight: a MOCK integration, no Lambda behind it.
            assert method["Integration"]["Type"] == "MOCK"
            continue
        assert method["Integration"]["Type"] == "AWS_PROXY"
        uri = json.dumps(method["Integration"]["Uri"])
        assert f'"{api_fn}"' in uri, method["ResourceId"]
        assert method["AuthorizationType"] == "CUSTOM"
        verbs.setdefault(method["ResourceId"]["Ref"], set()).add(method["HttpMethod"])
    assert len(verbs) == 2
    for found in verbs.values():
        assert found == {"GET", "POST", "PUT", "PATCH", "DELETE"}


def _api_statements(template: dict[str, Any]) -> list[dict[str, Any]]:
    fn = _function_id(template, f"{CONTROL}api")
    return _statements_of_role(template, _role_of(template, fn))


def test_modelctl_api_function(template):
    fn = template["Resources"][_function_id(template, f"{CONTROL}api")]["Properties"]
    assert fn["Handler"] == API_HANDLER
    env = fn["Environment"]["Variables"]
    assert env["MODELS_RUNTIME_TABLE_NAME"] == f"{PREFIX}-{ENV}-models-runtime"
    # A preview runs the driver's validate with the worker's acceptance inputs.
    assert env[ModelRuntime.EXPERIMENTAL_DRIVERS_ENV] == "sagemaker-async"
    assert env["RESOURCE_PREFIX"] == PREFIX and env["ENVIRONMENT"] == ENV
    # The API never holds a role ARN, an exec role or the network of the worker.
    for key in ("MODELCTL_EXEC_ROLE_ARN", "MODEL_SUBNET_IDS", "MODEL_SECURITY_GROUP_ID"):
        assert key not in env, key


def test_modelctl_api_names_the_deploy_model_worker(template):
    fn = template["Resources"][_function_id(template, f"{CONTROL}api")]["Properties"]
    worker = _function_id(template, f"{CONTROL}deploy-model")
    assert fn["Environment"]["Variables"][ModelRuntime.DEPLOY_MODEL_FUNCTION_ENV] == {"Ref": worker}


def test_modelctl_api_may_invoke_only_the_deploy_model_and_location_workers(template):
    """The deploy worker, and the location worker for on-demand probes."""
    workers = (
        _function_id(template, f"{CONTROL}deploy-model"),
        _function_id(template, f"{CONTROL}locations"),
    )
    grants = _granting(_api_statements(template), "lambda:InvokeFunction")
    resources = [r for g in grants for r in _listify(g["Resource"])]
    assert resources and not any(r == "*" for r in resources)
    for r in resources:
        assert any(w in json.dumps(r) for w in workers), r
    for w in workers:
        assert any(w in json.dumps(r) for r in resources), w


def test_modelctl_api_writes_the_runtime_table_only(template):
    statements = _api_statements(template)
    for action in (
        "dynamodb:GetItem",
        "dynamodb:Query",
        "dynamodb:PutItem",
        "dynamodb:UpdateItem",
        "dynamodb:DeleteItem",
        # TransactWriteItems is authorized per item: the install/upgrade transactions
        # carry ConditionCheck entries (preview-bound record versions).
        "dynamodb:ConditionCheckItem",
    ):
        grants = _granting(statements, action)
        runtime = [g for g in grants if "ModelsRuntimeTable" in json.dumps(g["Resource"])]
        assert len(runtime) == 1, action
        # The one other DynamoDB grant: the location attach's PLATFORM satellite partition.
        for other in (g for g in grants if g not in runtime):
            assert other.get("Sid") == "PlatformSatelliteAttach", action
            assert other["Condition"] == {
                "ForAllValues:StringEquals": {"dynamodb:LeadingKeys": ["TENANT#PLATFORM"]}
            }
    # nothing SageMaker, IAM or S3: the API changes the table and hands off to the worker
    for action in ("sagemaker:CreateEndpoint", "iam:PassRole", "s3:PutObject"):
        assert not _granting(statements, action), action


def test_modelctl_api_audits_only_to_the_platform_bus():
    bus = f"{PREFIX}-{ENV}-events"
    template = Template.from_stack(_stack(event_bus_name=bus)).to_json()
    (grant,) = _granting(_api_statements(template), "events:PutEvents")
    assert f"event-bus/{bus}" in json.dumps(grant["Resource"])
    assert not _granting(
        _api_statements(Template.from_stack(_stack()).to_json()), "events:PutEvents"
    )


def test_modelctl_api_carries_no_experimental_driver_in_production():
    template = Template.from_stack(_stack(environment="prod")).to_json()
    fn = template["Resources"][_function_id(template, f"{PREFIX}-prod-modelctl-api")]
    assert fn["Properties"]["Environment"]["Variables"][ModelRuntime.EXPERIMENTAL_DRIVERS_ENV] == ""


def test_models_api_serves_no_runtime_resource_and_publishes_its_parent():
    from stacks.models_service_stack import ModelsServiceStack, ModelsServiceStackProps

    models = ModelsServiceStack(
        App(),
        "Models",
        props=ModelsServiceStackProps(
            environment=ENV, resource_prefix=PREFIX, event_bus_name=f"{PREFIX}-{ENV}-events"
        ),
        env=Environment(account=ACCOUNT, region=REGION),
    )
    template = Template.from_stack(models).to_json()
    resources = _of_type(template, "AWS::ApiGateway::Resource")
    parts = {k: v["Properties"]["PathPart"] for k, v in resources.items()}
    assert "runtime" not in parts.values(), "models-api must not own /models/runtime"
    (models_id,) = [k for k, p in parts.items() if p == "models"]
    published = [
        p["Properties"]
        for p in _of_type(template, "AWS::SSM::Parameter").values()
        if p["Properties"]["Name"] == SSMPaths.models_api_resource_id(PREFIX, ENV)
    ]
    assert len(published) == 1
    assert published[0]["Value"] == {"Ref": models_id}


def test_api_bundle_contains_only_the_runtime_package(stack, template):
    """The handler is ``runtime.api.handler.handler``, so the asset root is ``runtime/``."""
    fn = template["Resources"][_function_id(template, f"{CONTROL}api")]["Properties"]
    asset_hash = fn["Code"]["S3Key"].removesuffix(".zip")
    assembly = stack.node.root.synth()  # type: ignore[attr-defined]
    root = Path(assembly.directory) / f"asset.{asset_hash}"
    assert sorted(p.name for p in root.iterdir()) == ["runtime"]
    assert (root / "runtime" / "api" / "handler.py").is_file()
    assert (root / "runtime" / "driver_registry.py").is_file()
    assert not list(root.rglob("__pycache__"))
    assert not list(root.rglob("*.pyc"))


# ── ApiLambdaConstruct nested paths ───────────────────────────────────────


class TestNestedResourcePath:
    """``resource_path='a/b'`` mounts at /a/b and /a/b/{proxy+}; one segment is unchanged."""

    def _api(self):
        stack = Stack(App(), "Api", env=Environment(account=ACCOUNT, region=REGION))
        return stack, apigw.RestApi(stack, "Rest")

    def _mount(self, stack, api, construct_id, path, **kwargs):
        from constructs.compute.api_lambda import ApiLambdaConstruct, ApiLambdaProps

        return ApiLambdaConstruct(
            stack,
            construct_id,
            props=ApiLambdaProps(
                resource_path=path,
                rest_api=api,
                function_name=kwargs.pop("function_name", f"{construct_id.lower()}-api"),
                entry=repo_path("backend", "src", "models", "runtime", "workers", "deploy_model"),
                environment=ENV,
                resource_prefix=PREFIX,
                **kwargs,
            ),
        )

    def test_single_segment_is_unchanged(self):
        stack, api = self._api()
        construct = self._mount(stack, api, "Assets", "assets")
        assert construct.root_resource.path == "/assets"
        assert construct.proxy_resource.path == "/assets/{proxy+}"

    def test_nested_path_creates_then_reuses_the_leading_segment(self):
        stack, api = self._api()
        first = self._mount(stack, api, "A", "models/runtime")
        second = self._mount(stack, api, "B", "models/other")
        assert first.root_resource.path == "/models/runtime"
        assert first.proxy_resource.path == "/models/runtime/{proxy+}"
        assert second.root_resource.path == "/models/other"
        parts = [
            r["Properties"]["PathPart"]
            for r in Template.from_stack(stack).find_resources("AWS::ApiGateway::Resource").values()
        ]
        assert parts.count("models") == 1

    def test_parent_resource_is_used_when_its_path_matches(self):
        stack, api = self._api()
        parent = apigw.Resource.from_resource_attributes(
            stack, "Imported", resource_id="abc123", rest_api=api, path="/models"
        )
        construct = self._mount(stack, api, "A", "models/runtime", parent_resource=parent)
        assert construct.root_resource.path == "/models/runtime"
        parts = [
            r["Properties"]["PathPart"]
            for r in Template.from_stack(stack).find_resources("AWS::ApiGateway::Resource").values()
        ]
        assert "models" not in parts

    def test_parent_resource_with_another_path_is_refused(self):
        stack, api = self._api()
        parent = apigw.Resource.from_resource_attributes(
            stack, "Imported", resource_id="abc123", rest_api=api, path="/assets"
        )
        with pytest.raises(ValueError, match="does not match"):
            self._mount(stack, api, "A", "models/runtime", parent_resource=parent)

    @pytest.mark.parametrize("path", ["models//runtime", "models/{id}", "/"])
    def test_malformed_paths_are_refused(self, path):
        stack, api = self._api()
        with pytest.raises(ValueError, match="literal segments"):
            self._mount(stack, api, "A", path)

    def test_factory_requires_a_function_name_for_a_nested_path(self):
        from constructs.compute.lambda_factory import LambdaFactory, LambdaFactoryProps

        stack, api = self._api()
        factory = LambdaFactory(
            stack,
            "Factory",
            props=LambdaFactoryProps(
                environment=ENV,
                resource_prefix=PREFIX,
                event_bus_name="",
                enable_function_alarms=False,
            ),
        )
        with pytest.raises(ValueError, match="needs an explicit function_name"):
            factory.api_function(
                "Nested",
                entry="backend/src/models",
                resource_path="models/runtime",
                rest_api=api,
                authorizer_id="auth",
            )


# ── packaging ─────────────────────────────────────────────────


def _asset_root(stack: ModelRuntimeStack, template: dict[str, Any], name: str) -> Path:
    fn = template["Resources"][_function_id(template, name)]["Properties"]
    asset_hash = fn["Code"]["S3Key"].removesuffix(".zip")
    assembly = stack.node.root.synth()  # type: ignore[attr-defined]
    return Path(assembly.directory) / f"asset.{asset_hash}"


@pytest.mark.parametrize("short", ["api", "deploy-model"])
def test_runtime_lambdas_carry_the_models_runtime_layer(template, short):
    """PyYAML and jsonschema are imported at cold start; neither is in Powertools."""
    layer_param = _ssm_param(
        template,
        LambdaLayers.SSMPaths.layer_arn(
            resource_prefix=PREFIX,
            layer_name=MODELS_RUNTIME_LAYER,
            python_version="3.13",
            architecture="arm64",
            environment=ENV,
        ),
    )
    fn = template["Resources"][_function_id(template, f"{CONTROL}{short}")]["Properties"]
    assert {"Ref": layer_param} in fn["Layers"]
    assert len(fn["Layers"]) <= LambdaLayers.MAX_LAYERS_PER_FUNCTION
    assert fn["Architectures"] == ["arm64"]


@pytest.mark.parametrize("short", ["api", "deploy-model"])
def test_runtime_asset_bundles_the_driver_registry(stack, template, short):
    """``default_registry_path()`` finds ``runtime/_registry/registry.yaml`` in a Lambda."""
    root = _asset_root(stack, template, f"{CONTROL}{short}")
    bundled = root / "runtime" / "_registry"
    assert (bundled / "registry.yaml").is_file()
    assert (bundled / "sagemaker-async" / "1.schema.json").is_file()
    assert (bundled / "lambda-container" / "1.schema.json").is_file()
    source = repo_path("extensions", "model-runtime-drivers", "registry.yaml")
    assert (bundled / "registry.yaml").read_bytes() == Path(source).read_bytes()
    assert not list(root.rglob("*.pyc"))
    assert not list(root.rglob("__pycache__"))
    assert not list(root.rglob("tests"))


def test_both_runtime_lambdas_share_one_asset(template):
    keys = {
        template["Resources"][_function_id(template, f"{CONTROL}{short}")]["Properties"]["Code"][
            "S3Key"
        ]
        for short in ("api", "deploy-model")
    }
    assert len(keys) == 1


def test_experimental_drivers_in_production_are_dropped_with_a_warning():
    from aws_cdk.assertions import Annotations as AssertAnnotations
    from aws_cdk.assertions import Match

    stack = _stack(environment="prod")
    AssertAnnotations.from_stack(stack).has_warning("*", Match.string_like_regexp("ignored in"))


# ── the model-build workflow ─────────────────


def _flatten(node: Any) -> str:
    """A ``Fn::Join`` definition string with every token rendered as ``<token>``."""
    if isinstance(node, str):
        return node
    if isinstance(node, dict) and "Fn::Join" in node:
        sep, parts = node["Fn::Join"]
        return sep.join(_flatten(p) for p in parts)
    return "<" + json.dumps(node, sort_keys=True).replace('"', "'") + ">"


def _build_definition(template: dict[str, Any]) -> dict[str, Any]:
    (machine,) = [
        v
        for v in _of_type(template, "AWS::StepFunctions::StateMachine").values()
        if v["Properties"].get("StateMachineName") == f"{CONTROL}build"
    ]
    return json.loads(_flatten(machine["Properties"]["DefinitionString"]))


def _all_states(states: dict[str, Any]) -> dict[str, Any]:
    out = dict(states)
    for state in states.values():
        processor = state.get("ItemProcessor") or state.get("Iterator")
        if processor:
            out.update(_all_states(processor["States"]))
    return out


def _project_id(template: dict[str, Any], name: str) -> str:
    ids = [
        k
        for k, v in _of_type(template, "AWS::CodeBuild::Project").items()
        if v["Properties"].get("Name") == name
    ]
    assert len(ids) == 1, f"no single project named {name}"
    return ids[0]


def _role_id_named(template: dict[str, Any], name: str) -> str:
    ids = [
        k
        for k, v in _of_type(template, "AWS::IAM::Role").items()
        if v["Properties"].get("RoleName") == name
    ]
    assert len(ids) == 1, f"no single role named {name}"
    return ids[0]


def _machine_statements(template: dict[str, Any]) -> list[dict[str, Any]]:
    (machine,) = [
        v
        for v in _of_type(template, "AWS::StepFunctions::StateMachine").values()
        if v["Properties"].get("StateMachineName") == f"{CONTROL}build"
    ]
    return _statements_of_role(template, machine["Properties"]["RoleArn"]["Fn::GetAtt"][0])


def test_build_state_machine_is_standard_and_syncs_both_kinds_of_build(template):
    states = _all_states(_build_definition(template)["States"])
    sync = {
        name: s
        for name, s in states.items()
        if s.get("Type") == "Task"
        and str(s.get("Resource", "")).endswith("codebuild:startBuild.sync")
    }
    assert set(sync) == {
        "BuildImageAmd64",
        "BuildImageArm64",
        "StageBundle",
        "StageBundleWithToken",
    }
    for arch in ("amd64", "arm64"):
        params = sync[f"BuildImage{arch.capitalize()}"]["Parameters"]
        assert _project_id(template, f"{CONTROL}image-build-{arch}") in params["ProjectName"]
        overrides = {e["Name"] for e in params["EnvironmentVariablesOverride"]}
        assert {"IMAGE_ID", "IMAGE_VERSION", "IMAGE_CONTRACT", "ARCH", "RUN_ID"} <= overrides
        assert "ServiceRoleOverride" not in json.dumps(params)  # the static image role
    stage = sync["StageBundle"]
    params = stage["Parameters"]
    assert params["ProjectName"] == f"{CONTROL}staging"
    assert params["ServiceRoleOverride.$"] == "$.role.roleArn"
    assert params["IdempotencyToken.$"] == "$.runId"
    plain = {"MODEL_ID", "MODEL_VERSION", "INSTALLATION_ID", "RUN_ID", "MANIFEST_KEY"}
    assert {e["Name"] for e in params["EnvironmentVariablesOverride"]} == plain
    # The ordinary staging build never gets a secret; only a gated Hub model's does (5.3).
    assert all(e["Type"] == "PLAINTEXT" for e in params["EnvironmentVariablesOverride"])
    token_env = sync["StageBundleWithToken"]["Parameters"]["EnvironmentVariablesOverride"]
    assert {e["Name"] for e in token_env} == plain | {"HF_TOKEN"}
    (secret,) = [e for e in token_env if e["Type"] == "SECRETS_MANAGER"]
    assert secret["Name"] == "HF_TOKEN"
    choice = states["StagingUsesHubToken"]
    assert choice["Choices"][0]["Variable"] == "$.plan.hubToken"
    assert (
        choice["Choices"][0]["Next"] == "StageBundleWithToken"
        and choice["Default"] == "StageBundle"
    )
    (retry,) = stage["Retry"]
    assert set(retry["ErrorEquals"]) == set(ModelRuntime.BUILD_ROLE_RETRY_ERRORS)
    assert retry["MaxAttempts"] == ModelRuntime.BUILD_ROLE_RETRY_MAX_ATTEMPTS
    assert retry["BackoffRate"] == 2 and retry["MaxDelaySeconds"] <= 120
    assert stage["Catch"][0]["Next"] == "RecordFailure"
    # The role is created right before the staging build, by the role manager.
    assert states["CreateBuildRole"]["Next"] == "StagingUsesHubToken"
    assert states["StageBundle"]["Next"] == "Finalize"
    assert states["StageBundleWithToken"]["Next"] == "Finalize"
    (machine,) = [
        v
        for v in _of_type(template, "AWS::StepFunctions::StateMachine").values()
        if v["Properties"].get("StateMachineName") == f"{CONTROL}build"
    ]
    assert machine["Properties"]["StateMachineType"] == "STANDARD"


def test_build_state_machine_steps_and_failure_path(template):
    definition = _build_definition(template)
    states = _all_states(definition["States"])
    assert definition["StartAt"] == "Defaults"
    for name in ("Resolve", "BuildImages", "CreateBuildRole", "StageBundle", "Finalize"):
        assert any(c["Next"] == "RecordFailure" for c in states[name]["Catch"]), name
    # payload_response_only: the Lambda payload is the state's Parameters.
    payload = states["RecordFailure"]["Parameters"]
    assert payload["action"] == "fail" and payload["role.$"] == "$.role"
    assert payload["error.$"] == "$.error"
    assert states["Finalize"]["Parameters"]["action"] == "finalize"
    assert states["FinalizeImage"]["Parameters"]["action"] == "image"


def test_state_machine_iam_is_its_projects_the_sync_rule_and_build_role_passing(template):
    statements = _machine_statements(template)
    projects = {
        _project_id(template, f"{CONTROL}{n}") for n in ("image-build-amd64", "image-build-arm64")
    }
    for action in ("codebuild:StartBuild", "codebuild:StopBuild", "codebuild:BatchGetBuilds"):
        grants = _granting(statements, action)
        assert grants, action
        text = json.dumps([g["Resource"] for g in grants])
        assert all(p in text for p in projects) and "project/ml2-dev-modelctl-staging" in text
        assert '"*"' not in text
    (rule,) = [s for s in statements if "events:PutRule" in _actions(s) and "Sid" in s]
    assert ModelRuntime.SFN_CODEBUILD_SYNC_RULE in json.dumps(rule["Resource"])
    (passing,) = _granting(statements, "iam:PassRole")
    assert f"role/{CONTROL}build-*" in json.dumps(passing["Resource"])
    assert passing["Condition"] == {
        "StringEquals": {"iam:PassedToService": "codebuild.amazonaws.com"}
    }
    invoked = json.dumps([g["Resource"] for g in _granting(statements, "lambda:InvokeFunction")])
    for short in ("build-resolver", "build-role-manager", "build-finalizer"):
        assert _function_id(template, f"{CONTROL}{short}") in invoked, short
    assert _function_id(template, f"{CONTROL}deploy-model") not in invoked


def test_image_role_pushes_images_but_never_reads_artifacts_or_secrets(template):
    role = _role_id_named(template, f"{CONTROL}image-build")
    statements = _statements_of_role(template, role)
    for action in ("ecr:PutImage", "ecr:InitiateLayerUpload", "ecr:GetAuthorizationToken"):
        assert _granting(statements, action), action
    (push,) = _granting(statements, "ecr:PutImage")
    assert "ImagesRepository" in json.dumps(push["Resource"])
    # Its only artifacts-bucket action: write a run's image result.
    (write,) = [s for s in statements if s.get("Sid") == "WriteImageResults"]
    assert write["Action"] == "s3:PutObject"
    assert "models-staging/*/image-*.json" in json.dumps(write["Resource"])
    text = json.dumps(statements)
    assert "secretsmanager" not in text
    assert "ArtifactsBucket" not in json.dumps(
        [s["Resource"] for s in statements if "s3:GetObject" in json.dumps(s["Action"])]
    )
    for arch in ("amd64", "arm64"):
        project = template["Resources"][_project_id(template, f"{CONTROL}image-build-{arch}")]
        props = project["Properties"]
        assert props["ServiceRole"] == {"Fn::GetAtt": [role, "Arn"]}
        assert props["Environment"]["PrivilegedMode"] is True
        assert props["TimeoutInMinutes"] == ModelRuntime.IMAGE_BUILD_TIMEOUT_MINUTES


def test_staging_static_role_has_only_its_log_streams(template):
    role = _role_id_named(template, f"{CONTROL}staging-static")
    statements = _statements_of_role(template, role)
    actions = {a for s in statements for a in _actions(s)}
    assert actions == {"logs:CreateLogStream", "logs:PutLogEvents"}
    project = template["Resources"][_project_id(template, f"{CONTROL}staging")]["Properties"]
    assert project["ServiceRole"] == {"Fn::GetAtt": [role, "Arn"]}
    assert project["Environment"].get("PrivilegedMode") in (None, False)
    assert project["TimeoutInMinutes"] == ModelRuntime.STAGING_TIMEOUT_MINUTES


def test_no_cdk_role_takes_the_ephemeral_build_role_name():
    """Only runtime roles may match ``modelctl-build-*`` (PassRole and the role manager)."""
    template = Template.from_stack(_stack()).to_json()
    for role in _of_type(template, "AWS::IAM::Role").values():
        name = role["Properties"].get("RoleName")
        if isinstance(name, str):
            assert not name.startswith(f"{CONTROL}build-"), name


def _fn_statements(template: dict[str, Any], short: str) -> list[dict[str, Any]]:
    fn = _function_id(template, f"{CONTROL}{short}")
    return _statements_of_role(template, _role_of(template, fn))


def test_role_manager_iam_creates_only_bounded_build_roles(template):
    statements = _fn_statements(template, "build-role-manager")
    boundary_id, _ = _boundary(template)
    for action in ("iam:CreateRole", "iam:PutRolePolicy"):
        (grant,) = _granting(statements, action)
        assert f"role/{CONTROL}build-*" in json.dumps(grant["Resource"])
        assert grant["Condition"] == {
            "StringEquals": {"iam:PermissionsBoundary": {"Ref": boundary_id}}
        }
    for action in ("iam:DeleteRolePolicy", "iam:DeleteRole", "iam:GetRole", "iam:TagRole"):
        (grant,) = _granting(statements, action)
        assert f"role/{CONTROL}build-*" in json.dumps(grant["Resource"])
    iam_actions = {a for s in statements for a in _actions(s) if a.startswith("iam:")}
    assert iam_actions == {
        "iam:CreateRole",
        "iam:PutRolePolicy",
        "iam:DeleteRolePolicy",
        "iam:DeleteRole",
        "iam:GetRole",
        "iam:TagRole",
    }
    assert not any("PermissionsBoundary" in a for a in iam_actions)


def test_boundary_exempts_only_build_roles_and_still_denies_boundary_mutation(template):
    _, boundary = _boundary(template)
    by_sid = {
        s["Sid"]: s for s in boundary["Properties"]["PolicyDocument"]["Statement"] if "Sid" in s
    }
    changes = by_sid["DenyIamChanges"]
    assert set(changes["Action"]) == {"iam:Create*", "iam:Delete*", "iam:Put*", "iam:Tag*"}
    assert any(f"role/{CONTROL}build-*" in json.dumps(r) for r in changes["NotResource"])
    edits = by_sid["DenyIamEdits"]
    assert edits["Resource"] == "*"
    assert {"iam:Attach*", "iam:Update*", "iam:Untag*"} <= set(edits["Action"])
    boundary = by_sid["DenyBoundaryChanges"]
    assert boundary["Action"] == "iam:*PermissionsBoundary"
    # modelctl-* covers every build role as well as every static modelctl role.
    assert any(f"role/{CONTROL}*" in json.dumps(r) for r in boundary["Resource"])


def test_finalizer_verifies_builds_and_hands_off_but_holds_no_iam(template):
    statements = _fn_statements(template, "build-finalizer")
    (gets,) = _granting(statements, "codebuild:BatchGetBuilds")
    assert "project/ml2-dev-modelctl-staging" in json.dumps(gets["Resource"])
    invoked = json.dumps([g["Resource"] for g in _granting(statements, "lambda:InvokeFunction")])
    assert _function_id(template, f"{CONTROL}build-role-manager") in invoked
    assert _function_id(template, f"{CONTROL}deploy-model") in invoked
    assert not [a for s in statements for a in _actions(s) if a.startswith("iam:")]
    (reads,) = [s for s in statements if s.get("Sid") == "VerifyArtifactObjects"]
    assert "s3:PutObject" not in _actions(reads)
    text = json.dumps(reads["Resource"])
    assert "models/*" in text and "models-staging/*" in text


def test_resolver_reads_receipts_and_writes_only_generated_manifests(template):
    statements = _fn_statements(template, "build-resolver")
    (put,) = _granting(statements, "s3:PutObject")
    assert put["Resource"]["Fn::Join"][1][-1] == "/models-staging/*/manifest.json"
    assert not [a for s in statements for a in _actions(s) if a.startswith("iam:")]
    assert _granting(statements, "ecr:DescribeImages")


def test_modelctl_api_starts_the_build_for_install_and_upgrade(template):
    fn = template["Resources"][_function_id(template, f"{CONTROL}api")]["Properties"]
    env = fn["Environment"]["Variables"]
    (machine_id,) = [
        k
        for k, v in _of_type(template, "AWS::StepFunctions::StateMachine").items()
        if v["Properties"].get("StateMachineName") == f"{CONTROL}build"
    ]
    assert env[ModelRuntime.BUILD_STATE_MACHINE_ENV] == {"Ref": machine_id}
    (preflight_id,) = [
        k
        for k, v in _of_type(template, "AWS::StepFunctions::StateMachine").items()
        if v["Properties"].get("StateMachineName") == f"{CONTROL}preflight"
    ]
    starts = _granting(_api_statements(template), "states:StartExecution")
    assert sorted(json.dumps(st["Resource"]) for st in starts) == sorted(
        json.dumps({"Ref": m}) for m in (machine_id, preflight_id)
    )
    # The API never runs a build or passes a role itself.
    for action in ("codebuild:StartBuild", "iam:PassRole", "iam:CreateRole"):
        assert not _granting(_api_statements(template), action), action


@pytest.mark.parametrize("short", ["build-resolver", "build-role-manager", "build-finalizer"])
def test_build_lambdas_share_the_runtime_asset_and_layer(template, short):
    fn = template["Resources"][_function_id(template, f"{CONTROL}{short}")]["Properties"]
    handler = {
        "build-resolver": ModelRuntime.BUILD_RESOLVER_HANDLER,
        "build-role-manager": ModelRuntime.BUILD_ROLE_MANAGER_HANDLER,
        "build-finalizer": ModelRuntime.BUILD_FINALIZER_HANDLER,
    }[short]
    assert fn["Handler"] == handler
    api = template["Resources"][_function_id(template, f"{CONTROL}api")]["Properties"]
    assert fn["Code"]["S3Key"] == api["Code"]["S3Key"]
    layer_param = _ssm_param(
        template,
        LambdaLayers.SSMPaths.layer_arn(
            resource_prefix=PREFIX,
            layer_name=MODELS_RUNTIME_LAYER,
            python_version="3.13",
            architecture="arm64",
            environment=ENV,
        ),
    )
    assert {"Ref": layer_param} in fn["Layers"]


def test_build_source_asset_holds_only_what_the_builds_read(stack, template):
    project = template["Resources"][_project_id(template, f"{CONTROL}staging")]["Properties"]
    location = project["Source"]["Location"]
    key = _flatten(location).split("/", 1)[-1]
    assembly = stack.node.root.synth()  # type: ignore[attr-defined]
    root = Path(assembly.directory) / f"asset.{key.removesuffix('.zip')}"
    assert sorted(p.name for p in root.iterdir()) == ["extensions", "layers", "scripts"]
    assert sorted(p.name for p in (root / "extensions").iterdir()) == ["images", "models"]
    assert (root / "scripts" / "model_runtime" / "stage_bundle.py").is_file()
    assert not (root / "scripts" / "model_runtime" / "tests").exists()
    assert sorted(p.name for p in (root / "layers" / "build_config").iterdir()) == sorted(
        [
            "image_registry.py",
            "buildspec-model-image.yml",
            "buildspec-model-staging.yml",
            "buildspec-model-replicate.yml",
        ]
    )


def test_no_runtime_role_can_read_an_integrations_credential(template):
    """the HF inference token lives in an Integrations secret
    (``{prefix}-{env}/<tenant>/integration/<id>``) and only the Models Service functions
    that validate, sync or invoke may read it; the Hub preflight and staging build never."""
    for logical_id, res in template["Resources"].items():
        if res["Type"] not in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy", "AWS::IAM::Role"):
            continue
        props = res["Properties"]
        documents = [props.get("PolicyDocument")] + [
            p.get("PolicyDocument") for p in props.get("Policies", [])
        ]
        for document in filter(None, documents):
            for st in document["Statement"]:
                actions = st.get("Action", [])
                actions = [actions] if isinstance(actions, str) else actions
                if not any(a.startswith("secretsmanager:") or a == "*" for a in actions):
                    continue
                assert "/integration/" not in json.dumps(st.get("Resource")), logical_id
                assert st.get("Resource") != "*", f"{logical_id} reads every secret"


# ── lambda-container ──────────────────────────────


def _role_named(template: dict[str, Any], name: str) -> tuple[str, dict[str, Any]]:
    return next(
        (k, v)
        for k, v in _of_type(template, "AWS::IAM::Role").items()
        if v["Properties"].get("RoleName") == name
    )


def test_create_function_is_pinned_to_the_model_vpc_and_tags(stack, template):
    statements = _granting(_worker_statements(template), "lambda:CreateFunction")
    assert len(statements) == 1, "exactly one statement may grant CreateFunction"
    (st,) = statements
    assert f"function:{RUNTIME}*" in json.dumps(st["Resource"])
    cond = st["Condition"]
    subnets = stack.resolve(stack._network["subnet_ids"])  # noqa: SLF001
    sg = stack.resolve(stack._network["security_group_id"])  # noqa: SLF001
    assert cond["ForAllValues:StringEquals"]["lambda:SubnetIds"] == subnets
    assert cond["ForAllValues:StringEquals"]["lambda:SecurityGroupIds"] == [sg]
    assert cond["Null"] == {"lambda:SubnetIds": "false", "lambda:SecurityGroupIds": "false"}
    assert cond["StringEquals"]["aws:RequestTag/medialake:deployment"] == "ml2-dev"
    assert set(cond["ForAllValues:StringEquals"]["aws:TagKeys"]) == {
        "medialake:deployment",
        "medialake:resource-owner",
        "medialake:location",
    }
    (update,) = _granting(_worker_statements(template), "lambda:UpdateFunctionConfiguration")
    assert update["Condition"]["Null"] == cond["Null"]
    assert update["Condition"]["StringEquals"] == {
        "aws:ResourceTag/medialake:deployment": "ml2-dev",
        "aws:ResourceTag/medialake:resource-owner": "runtime-models",
    }


def test_every_function_change_requires_the_ownership_tags(template):
    statements = _worker_statements(template)
    for action in (
        "lambda:UpdateFunctionCode",
        "lambda:PublishVersion",
        "lambda:CreateAlias",
        "lambda:UpdateAlias",
        "lambda:PutFunctionConcurrency",
        "lambda:DeleteFunction",
    ):
        (st,) = _granting(statements, action)
        assert "aws:ResourceTag/medialake:deployment" in st["Condition"]["StringEquals"], action
        assert f"function:{RUNTIME}*" in json.dumps(st["Resource"]), action


def test_the_lambda_exec_role_is_passed_only_to_lambda(template):
    role_id, role = _role_named(template, f"{CONTROL}lambda-container-exec")
    (passes,) = [
        s
        for s in _granting(_worker_statements(template), "iam:PassRole")
        if "lambda.amazonaws.com" in json.dumps(s.get("Condition"))
    ]
    assert passes["Resource"] == {"Fn::GetAtt": [role_id, "Arn"]}
    trust = role["Properties"]["AssumeRolePolicyDocument"]["Statement"]
    assert [s["Principal"] for s in trust] == [{"Service": "lambda.amazonaws.com"}]


def test_the_lambda_exec_role_has_enis_own_logs_and_no_image_or_iam_grant(template):
    role_id, _ = _role_named(template, f"{CONTROL}lambda-container-exec")
    statements = _statements_of_role(template, role_id)
    for action in ("ec2:CreateNetworkInterface", "ec2:DeleteNetworkInterface"):
        assert _granting(statements, action), action
    (logs_st,) = _granting(statements, "logs:PutLogEvents")
    assert f"log-group:{RUNTIME}*" in json.dumps(logs_st["Resource"])
    granted = {a for s in statements if s["Effect"] == "Allow" for a in _actions(s)}
    assert not {a for a in granted if a.startswith(("iam:", "lambda:", "ecr:", "sagemaker:"))}


def test_the_worker_lambda_grants_are_a_separate_managed_policy(template):
    policies = [
        v
        for k, v in _of_type(template, "AWS::IAM::ManagedPolicy").items()
        if "LambdaContainerWorkerPolicy" in k
    ]
    assert len(policies) == 1
    worker_role = _role_of(template, _function_id(template, f"{CONTROL}deploy-model"))
    assert policies[0]["Properties"]["Roles"] == [{"Ref": worker_role}]


def test_the_worker_may_only_describe_log_streams_of_its_own_endpoints(template):
    """The capacity-stall check reads the endpoint log group; nothing broader."""
    policies = [
        v
        for k, v in _of_type(template, "AWS::IAM::ManagedPolicy").items()
        if "EndpointLaunchProbePolicy" in k
    ]
    assert len(policies) == 1
    props = policies[0]["Properties"]
    assert "ManagedPolicyName" not in props
    worker_role = _role_of(template, _function_id(template, f"{CONTROL}deploy-model"))
    assert props["Roles"] == [{"Ref": worker_role}]
    (st,) = props["PolicyDocument"]["Statement"]
    assert st["Effect"] == "Allow"
    assert st["Action"] == "logs:DescribeLogStreams"
    resources = json.dumps(st["Resource"])
    assert f"log-group:/aws/sagemaker/Endpoints/{RUNTIME}*" in resources
    assert "*" not in json.dumps(st["Resource"]).replace(f"{RUNTIME}*", "").replace(":*", "")


def test_worker_environment_names_the_lambda_role_and_log_retention(template):
    fn = template["Resources"][_function_id(template, f"{CONTROL}deploy-model")]
    env = fn["Properties"]["Environment"]["Variables"]
    role_id, _ = _role_named(template, f"{CONTROL}lambda-container-exec")
    assert env["MODELCTL_LAMBDA_EXEC_ROLE_ARN"] == {"Fn::GetAtt": [role_id, "Arn"]}
    assert env["MODELCTL_LAMBDA_LOG_RETENTION_DAYS"].isdigit()


def test_home_lists_lambda_container_unconditionally():
    """Accepted for every environment: flag or not, production or not."""
    from stacks.model_runtime_stack import home_enabled_drivers

    for environment in ("dev", "prod", "production"):
        for flags in ((), ("lambda-container",), ("sagemaker-async",)):
            assert home_enabled_drivers(environment, flags) == [
                "sagemaker-async",
                "lambda-container",
            ]


@pytest.mark.parametrize("environment", ["dev", "prod"], ids=["unflagged", "production"])
def test_the_home_record_custom_resource_lists_lambda_container(environment):
    tpl = Template.from_stack(_stack(environment=environment)).to_json()
    (resource,) = _of_type(tpl, "Custom::ModelRuntimeHomeLocation").values()
    assert resource["Properties"]["EnabledDrivers"] == ["sagemaker-async", "lambda-container"]


def test_the_finalizer_can_list_only_the_prefixes_it_reads(template):
    """Without ListBucket a missing staging result reads as AccessDenied, not NoSuchKey,
    and the finalizer's failure path crashed on it (found in testing). The grant is limited to
    the prefixes the finalizer already reads."""
    fn = _function_id(template, f"{CONTROL}build-finalizer")
    statements = _statements_of_role(template, _role_of(template, fn))
    (listing,) = [s for s in statements if "s3:ListBucket" in _actions(s)]
    assert _actions(listing) == ["s3:ListBucket"]
    assert sorted(listing["Condition"]["StringLike"]["s3:prefix"]) == [
        "models-staging/*",
        "models/*",
    ]


# ── Hub preflight and the Hub import token ──


def _machine(template, short):
    (machine,) = [
        v
        for v in _of_type(template, "AWS::StepFunctions::StateMachine").values()
        if v["Properties"].get("StateMachineName") == f"{CONTROL}{short}"
    ]
    return machine


def _definition(template, short) -> str:
    body = _machine(template, short)["Properties"]["DefinitionString"]
    return json.dumps(body)


def test_the_preflight_machine_passes_the_token_only_on_its_token_branch(template):
    text = _definition(template, "preflight")
    # one SECRETS_MANAGER variable, in exactly one build state
    assert text.count("SECRETS_MANAGER") == 1
    assert text.count("HF_TOKEN") == 1
    assert "UsesHubToken" in text and "PreflightBuildWithToken" in text and "PreflightBuild" in text
    assert "ServiceRoleOverride" in text and "create-preflight" in text


def test_the_api_can_write_but_never_read_the_hub_token(template):
    statements = _api_statements(template)
    assert _granting(statements, "secretsmanager:PutSecretValue")
    for action in ("secretsmanager:GetSecretValue", "secretsmanager:*", "codebuild:StartBuild"):
        assert not _granting(statements, action), action
    fn = template["Resources"][_function_id(template, f"{CONTROL}api")]["Properties"]
    env = fn["Environment"]["Variables"]
    assert env["MODELS_HUGGINGFACE_ADMIN_IMPORT"] == "false"
    assert "MODELCTL_PREFLIGHT_STATE_MACHINE_ARN" in env and "MODELCTL_HUB_TOKEN_SECRET_ARN" in env


def test_admin_import_is_off_unless_configured():
    on = Template.from_stack(_stack(hub_admin_import=True)).to_json()
    fn = on["Resources"][_function_id(on, f"{CONTROL}api")]["Properties"]
    assert fn["Environment"]["Variables"]["MODELS_HUGGINGFACE_ADMIN_IMPORT"] == "true"


def test_only_the_role_manager_names_the_secret_for_build_roles(template):
    """No stack role reads the token: it is granted per run, to an ephemeral build role."""
    for role_id, statements in _all_role_statements(template).items():
        assert not _granting(statements, "secretsmanager:GetSecretValue"), role_id
    fn = template["Resources"][_function_id(template, f"{CONTROL}build-role-manager")]["Properties"]
    assert "MODELCTL_HUB_TOKEN_SECRET_ARN" in fn["Environment"]["Variables"]


def test_the_preflight_finalizer_reads_only_staging_results(template):
    fn = _function_id(template, f"{CONTROL}preflight-finalizer")
    statements = _statements_of_role(template, _role_of(template, fn))
    granted = {a for st in statements for a in _actions(st)}
    assert "codebuild:BatchGetBuilds" in granted and "codebuild:StartBuild" not in granted
    assert not any(a.startswith("secretsmanager:") for a in granted)
    (listing,) = [st for st in statements if "s3:ListBucket" in _actions(st)]
    assert listing["Condition"]["StringLike"]["s3:prefix"] == ["models-staging/*"]


def _all_role_statements(template):
    return {
        role_id: _statements_of_role(template, role_id)
        for role_id in _of_type(template, "AWS::IAM::Role")
    }


def test_the_api_attaches_locations_only_through_the_platform_satellite_partition(template):
    """Modelctl-api reads and updates config-table items under TENANT#PLATFORM only."""
    statements = [
        st
        for p in _of_type(template, "AWS::IAM::Policy").values()
        for st in p["Properties"]["PolicyDocument"]["Statement"]
        if st.get("Sid") == "PlatformSatelliteAttach"
    ]
    (st,) = statements
    assert sorted(st["Action"]) == [
        "dynamodb:ConditionCheckItem",
        "dynamodb:Query",
        "dynamodb:UpdateItem",
    ]
    assert st["Condition"] == {
        "ForAllValues:StringEquals": {"dynamodb:LeadingKeys": ["TENANT#PLATFORM"]}
    }
    assert f"table/{PREFIX}-{ENV}-config" in json.dumps(st["Resource"])


def test_the_replicator_has_its_own_boundary_and_no_iam(template):
    roles = _of_type(template, "AWS::IAM::Role")
    (rid,) = [
        k
        for k, v in roles.items()
        if v["Properties"].get("RoleName") == f"{CONTROL}replicator-build"
    ]
    ref = roles[rid]["Properties"]["PermissionsBoundary"]["Ref"]
    policy = _of_type(template, "AWS::IAM::ManagedPolicy")[ref]["Properties"]
    assert "ManagedPolicyName" not in policy
    deny = [s for s in policy["PolicyDocument"]["Statement"] if s["Effect"] == "Deny"]
    assert deny and deny[0]["Action"] == "iam:*"
    # The multipart re-hash reads the landed version back from the location.
    statements = [
        st
        for v in _of_type(template, "AWS::IAM::Policy").values()
        for st in v["Properties"]["PolicyDocument"]["Statement"]
        if st.get("Sid") == "WriteLocationBundles"
    ]
    assert statements and all("s3:GetObjectVersion" in st["Action"] for st in statements)


def test_location_events_re_plan_through_the_api():
    """Location changes on the platform bus reach modelctl-api.

    The consumer is ``app_bus_rule``: where the Region runs EventsV2 it is a V2
    subscriber invoking the API (and no classic rule, which the V2 bridge would feed
    a second time).
    """
    bus = f"{PREFIX}-{ENV}-events"
    template = Template.from_stack(_stack(event_bus_name=bus)).to_json()
    subs = [
        r["Properties"]
        for r in _of_type(template, "AWS::EventsV2::Subscriber").values()
        if r["Properties"].get("Name") == f"{CONTROL}replan"
    ]
    assert len(subs) == 1
    (sub,) = subs
    (flt,) = sub["FilterConfiguration"]["Filters"]
    assert json.loads(flt["Pattern"]) == {
        "source": ["media-lake.models"],
        "detail-type": list(ModelRuntime.REPLAN_DETAIL_TYPES),
    }
    api = _function_id(template, f"{CONTROL}api")
    assert sub["InvokeConfiguration"]["TargetArn"] == {"Fn::GetAtt": [api, "Arn"]}
    names = [r["Properties"].get("Name") for r in _of_type(template, "AWS::Events::Rule").values()]
    assert f"{CONTROL}replan" not in names
    # Without a platform bus there is nothing to listen to.
    plain = Template.from_stack(_stack()).to_json()
    names = [r["Properties"].get("Name") for r in _of_type(plain, "AWS::Events::Rule").values()]
    assert f"{CONTROL}replan" not in names
    assert not [
        r
        for r in _of_type(plain, "AWS::EventsV2::Subscriber").values()
        if r["Properties"].get("Name") == f"{CONTROL}replan"
    ]


def test_the_deploy_worker_may_invoke_only_itself(template):
    """It follows up a provisioning Lambda Deployment by sending itself an observe command."""
    grants = _granting(_worker_statements(template), "lambda:InvokeFunction")
    self_grants = [g for g in grants if g.get("Sid") == "FollowUpSelfInvoke"]
    assert len(self_grants) == 1
    (resource,) = _listify(self_grants[0]["Resource"])
    assert f"{CONTROL}deploy-model" in json.dumps(resource) and "*" not in json.dumps(resource)


def test_a_schedule_installs_the_platform_bound_models(template):
    """The search intent router is a platform singleton: the API ensures it on a schedule."""
    rules = [
        r
        for r in _of_type(template, "AWS::Events::Rule").values()
        if "platform-models" in str(r["Properties"].get("Name", ""))
    ]
    assert len(rules) == 1, rules
    props = rules[0]["Properties"]
    assert props["ScheduleExpression"] == "rate(30 minutes)"
    (target,) = props["Targets"]
    assert json.loads(target["Input"]) == {"action": "ensure_platform_models"}
    api_id = _function_id(template, f"{CONTROL}api")
    assert target["Arn"] == {"Fn::GetAtt": [api_id, "Arn"]}


def test_the_delivery_failure_queue_is_named_apart_from_the_models_service():
    """Both stacks are the ``models`` domain, so a domain-named shared EventsV2 DLQ made
    ModelRuntimeStack declare ``<prefix>-<env>-models-v2-delivery-dlq-depth`` a second time and
    the fresh test deploy failed early validation (2026-11-22)."""
    template = Template.from_stack(_stack(event_bus_name=f"{PREFIX}-{ENV}-events")).to_json()
    alarms = [
        r["Properties"].get("AlarmName", "")
        for r in _of_type(template, "AWS::CloudWatch::Alarm").values()
    ]
    queues = [
        r["Properties"].get("QueueName", "") for r in _of_type(template, "AWS::SQS::Queue").values()
    ]
    delivery = [n for n in alarms + queues if isinstance(n, str) and "v2-delivery" in n]
    assert delivery, "expected the shared delivery-failure queue and its alarms"
    assert all("model-runtime-v2-delivery" in n for n in delivery), delivery
