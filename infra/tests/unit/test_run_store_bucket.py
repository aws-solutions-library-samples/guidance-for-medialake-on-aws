"""The agent run store bucket.

Public access blocked, SSL enforced, KMS, the lifecycle, the two tenant-tag
deny statements on ``runs/`` with no system carve-outs, and the SSM name and
ARN. Also pins that DataPlaneStack builds it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from aws_cdk import App, Environment, RemovalPolicy, Stack
from aws_cdk import aws_kms as kms
from aws_cdk.assertions import Template

from constructs.data.agent_run_store_bucket import AgentRunStoreBucket, AgentRunStoreBucketProps

OBJECT_ACTIONS = {
    "s3:GetObject",
    "s3:PutObject",
    "s3:DeleteObject",
    "s3:GetObjectTagging",
    "s3:PutObjectTagging",
    "s3:AbortMultipartUpload",
    "s3:RestoreObject",
}


@pytest.fixture(scope="module")
def template() -> Template:
    app = App()
    stack = Stack(app, "RunStoreTest", env=Environment(account="123456789012", region="us-east-1"))
    key = kms.Key(stack, "Key")
    AgentRunStoreBucket(
        stack,
        "RunStore",
        props=AgentRunStoreBucketProps(
            environment="dev",
            resource_prefix="m2",
            kms_key=key,
            removal_policy=RemovalPolicy.DESTROY,
            expiration_days=90,
        ),
    )
    return Template.from_stack(stack)


def _bucket(template: Template) -> dict:
    buckets = template.find_resources("AWS::S3::Bucket")
    assert len(buckets) == 1
    return next(iter(buckets.values()))["Properties"]


def _statements(template: Template) -> list[dict]:
    policies = template.find_resources("AWS::S3::BucketPolicy")
    assert len(policies) == 1
    return next(iter(policies.values()))["Properties"]["PolicyDocument"]["Statement"]


def _joined(value) -> str:
    """Flatten an Fn::Join into a string with tokens as markers."""
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and "Fn::Join" in value:
        return "".join(
            _joined(v) if isinstance(v, str) else "<token>" for v in value["Fn::Join"][1]
        )
    return "<token>"


def test_name(template: Template) -> None:
    assert _bucket(template)["BucketName"] == "m2-dev-agent-runs-1234567-us-east-1"


def test_public_access_blocked(template: Template) -> None:
    assert _bucket(template)["PublicAccessBlockConfiguration"] == {
        "BlockPublicAcls": True,
        "BlockPublicPolicy": True,
        "IgnorePublicAcls": True,
        "RestrictPublicBuckets": True,
    }


def test_kms_encryption(template: Template) -> None:
    rule = _bucket(template)["BucketEncryption"]["ServerSideEncryptionConfiguration"][0]
    sse = rule["ServerSideEncryptionByDefault"]
    assert sse["SSEAlgorithm"] == "aws:kms"
    assert "KMSMasterKeyID" in sse


def test_unversioned(template: Template) -> None:
    assert "VersioningConfiguration" not in _bucket(template)


def test_ssl_enforced(template: Template) -> None:
    ssl = [
        s
        for s in _statements(template)
        if s["Effect"] == "Deny"
        and s.get("Condition", {}).get("Bool", {}).get("aws:SecureTransport") == "false"
    ]
    assert len(ssl) == 1


def test_lifecycle(template: Template) -> None:
    rules = {r["Id"]: r for r in _bucket(template)["LifecycleConfiguration"]["Rules"]}
    main = rules["RunStoreLifecycle"]
    assert main["Status"] == "Enabled"
    assert main["ExpirationInDays"] == 90
    assert main["Transitions"] == [{"StorageClass": "STANDARD_IA", "TransitionInDays": 30}]
    assert rules["AbortIncompleteMultipartUploads"]["AbortIncompleteMultipartUpload"] == {
        "DaysAfterInitiation": 1
    }


def test_object_deny_confines_tagged_principals_to_their_runs(template: Template) -> None:
    (stmt,) = [s for s in _statements(template) if s.get("Sid") == "DenyCrossTenantObjectAccess"]
    assert stmt["Effect"] == "Deny"
    assert stmt["Principal"] == {"AWS": "*"}
    assert set(stmt["Action"]) == OBJECT_ACTIONS
    assert stmt["Condition"] == {"Null": {"aws:PrincipalTag/TenantId": "false"}}
    not_resources = stmt["NotResource"]
    not_resources = not_resources if isinstance(not_resources, list) else [not_resources]
    # One path only: no system carve-outs.
    assert [_joined(r) for r in not_resources] == ["<token>/runs/${aws:PrincipalTag/TenantId}/*"]


def test_list_deny_scopes_the_prefix(template: Template) -> None:
    (stmt,) = [s for s in _statements(template) if s.get("Sid") == "DenyCrossTenantListBucket"]
    assert stmt["Effect"] == "Deny"
    assert stmt["Action"] == "s3:ListBucket"
    assert stmt["Condition"] == {
        "Null": {"aws:PrincipalTag/TenantId": "false"},
        "StringNotLike": {"s3:prefix": ["runs/${aws:PrincipalTag/TenantId}/*"]},
    }


def test_no_allow_statements_in_the_bucket_policy(template: Template) -> None:
    """Grants come from agents roles' identity policies, scoped to runs/*."""
    allows = [
        s
        for s in _statements(template)
        if s["Effect"] == "Allow"
        and "s3:GetObject" in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
    ]
    assert allows == []


def test_name_and_arn_in_ssm(template: Template) -> None:
    params = {
        p["Properties"]["Name"] for p in template.find_resources("AWS::SSM::Parameter").values()
    }
    assert params == {
        "/m2/dev/agents/run-store/bucket-name",
        "/m2/dev/agents/run-store/bucket-arn",
    }


def test_data_plane_stack_builds_it() -> None:
    source = (Path(__file__).resolve().parents[2] / "stacks" / "data_plane_stack.py").read_text()
    assert "AgentRunStoreBucket(" in source
    assert "expiration_days=props.working_artifact_expiration_days" in source
