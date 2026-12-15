"""The base foundation template.

The template assertions 7.2 lists: no ``pipeline_io_bucket``, no account-wide principal other than
the exact-account ``aws:PrincipalArn`` pattern statements, no Function URL, the broker only on
its exact I/O prefixes, no repository push statement other than the replica one, a tag-filtered lifecycle rule, and home account+region
refused. cfn-lint checks the template is valid CloudFormation. The policy-simulator and live checks
(a ``{prefix}-{env}-model-*`` role admitted, ``{prefix}-{env}-other`` denied) run in the gate.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest
from cfnlint.api import lint_all

from models.runtime.errors import StateError
from models.runtime.foundation.template import (
    FOUNDATION_VERSION,
    MODEL_DETAIL_TYPES,
    FoundationCode,
    FoundationInputs,
    build_foundation_template,
    extension_from_outputs,
    template_body,
)

LOC, HOME = "210987654321", "555566667777"
INPUTS = FoundationInputs(
    prefix="ml",
    environment="dev",
    location_id="loc-eu-central-1-a",
    location_account=LOC,
    location_region="eu-central-1",
    external_id="a" * 64,
    home_account=HOME,
    home_region="eu-west-1",
    home_status_bus_arn=f"arn:aws:events:eu-west-1:{HOME}:event-bus/ml-dev-modelctl-status",
    home_invoker_role_arn=f"arn:aws:iam::{HOME}:role/ml-dev-models-async-job-worker",
    deployer_role_arn=f"arn:aws:iam::{LOC}:role/ml-dev-modelctl-foundation-deployer",
    s3_prefix_list_id="pl-6ea54007",
)
CODE = FoundationCode(
    f"ml-dev-artifacts-{LOC}-eu-central-1",
    "layers/modelctl/location-code/agent/" + "a" * 64 + ".zip",
    "layers/modelctl/location-code/gateway/" + "b" * 64 + ".zip",
    "layers/modelctl/location-code/runtime/" + "c" * 64 + ".zip",
)
PATTERN = f"arn:aws:iam::{LOC}:role/ml-dev-model-*"


@pytest.fixture(scope="module", params=[None, CODE], ids=["storage-only", "with-functions"])
def template(request) -> dict[str, Any]:
    return build_foundation_template(replace(INPUTS, code=request.param))


def _of(t: dict, kind: str) -> dict[str, dict]:
    return {k: v for k, v in t["Resources"].items() if v["Type"] == kind}


def _policies(t: dict) -> list[tuple[str, dict]]:
    """Every resource policy: bucket, key, repository, Lambda permission, role trust."""
    out = []
    for name, r in t["Resources"].items():
        p = r["Properties"]
        for field in (
            "PolicyDocument",
            "KeyPolicy",
            "RepositoryPolicyText",
            "AssumeRolePolicyDocument",
        ):
            if field in p and r["Type"] not in ("AWS::IAM::ManagedPolicy", "AWS::EC2::VPCEndpoint"):
                out.append((name, p[field]))
    return out


def _principals(statement: dict) -> list[str]:
    p = statement.get("Principal")
    if p in (None, "*"):
        return [p] if p else []
    values = p.get("AWS", [])
    return values if isinstance(values, list) else [values]


def test_cfn_lint_accepts_the_template(template) -> None:
    problems = [
        str(m) for m in lint_all(json.dumps(template)) if not str(m.rule.id).startswith("I")
    ]
    assert problems == []


def test_the_template_fits_create_stack(template) -> None:
    assert len(template_body(template)) < 51_200


def test_no_pipeline_io_bucket_or_satellite_resource(template) -> None:
    body = json.dumps(template)
    assert "pipeline-io" not in body and "pipeline_io" not in body
    assert "satellite-bus" not in body


def test_only_the_pattern_statements_name_the_account_root(template) -> None:
    for name, doc in _policies(template):
        for st in doc["Statement"]:
            principals = _principals(st)
            if "*" in principals:
                # Only denies (and the endpoint policy, excluded above) may name everyone.
                assert st["Effect"] == "Deny", (name, st.get("Sid"))
                continue
            if f"arn:aws:iam::{LOC}:root" in principals:
                assert principals == [f"arn:aws:iam::{LOC}:root"], (name, st.get("Sid"))
                assert st["Condition"]["ArnLike"]["aws:PrincipalArn"] == PATTERN, (
                    name,
                    st.get("Sid"),
                )
            for arn in principals:
                assert not arn.endswith(":root") or arn == f"arn:aws:iam::{LOC}:root", (name, arn)


def test_the_replicator_is_trusted_for_images_only_and_never_pushes_itself(template) -> None:
    replicator = f"arn:aws:iam::{HOME}:role/ml-dev-modelctl-replicator-build"
    role = template["Resources"]["ModelLocationRole"]["Properties"]
    trusted = [
        s
        for s in role["AssumeRolePolicyDocument"]["Statement"]
        if replicator in json.dumps(s["Principal"])
    ]
    assert {s["Action"] for s in trusted} == {
        "sts:AssumeRole",
        "sts:TagSession",
        "sts:SetSourceIdentity",
    }
    repo = template["Resources"]["ImagesRepository"]["Properties"]["RepositoryPolicyText"]
    principals = json.dumps([st["Principal"] for st in repo["Statement"]])
    assert "replicator" not in principals
    (push,) = [st for st in repo["Statement"] if st["Sid"] == "LocationRolePushesReplicas"]
    assert push["Condition"] == {
        "StringEquals": {"aws:PrincipalTag/medialake:operation": "replicate-image"}
    }
    others = {
        a
        for st in repo["Statement"]
        if st["Sid"] != "LocationRolePushesReplicas"
        for a in ([st["Action"]] if isinstance(st["Action"], str) else st["Action"])
    }
    assert others == {"ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"}
    bucket = template["Resources"]["ArtifactBucketPolicy"]["Properties"]["PolicyDocument"]
    (write,) = [st for st in bucket["Statement"] if st.get("Sid") == "ReplicatorWritesBundles"]
    assert write["Principal"] == {"AWS": replicator} and write["Resource"].endswith("/models/*")
    # The multipart re-hash reads the landed version back.
    assert "s3:GetObjectVersion" in write["Action"]
    # A replicate-image session cannot invoke the agent.
    invoke = [
        st
        for st in role["Policies"][0]["PolicyDocument"]["Statement"]
        if st["Sid"] == "InvokeAgent"
    ][0]
    assert invoke["Condition"]["StringNotEquals"] == {
        "aws:PrincipalTag/medialake:operation": "replicate-image"
    }


def test_no_function_url_and_the_gateway_admits_only_the_home_role(template) -> None:
    assert not _of(template, "AWS::Lambda::Url")
    boundary = template["Resources"]["LocationBoundary"]["Properties"]["PolicyDocument"]
    (deny,) = [s for s in boundary["Statement"] if s.get("Sid") == "DenyFunctionUrls"]
    assert set(deny["Action"]) == {
        "lambda:CreateFunctionUrlConfig",
        "lambda:UpdateFunctionUrlConfig",
    }
    permissions = _of(template, "AWS::Lambda::Permission")
    if template["Resources"].get("GatewayFunction"):
        gateway = [
            p
            for p in permissions.values()
            if p["Properties"]["FunctionName"] == {"Ref": "GatewayFunction"}
        ]
        (perm,) = gateway
        assert perm["Properties"]["Principal"] == INPUTS.home_invoker_role_arn
        # The only other permission is the scheduled re-emission, from this account's rule.
        (reemit,) = [p for p in permissions.values() if p not in gateway]
        assert reemit["Properties"]["Principal"] == "events.amazonaws.com"
        assert reemit["Properties"]["SourceArn"] == {"Fn::GetAtt": ["AgentReemitRule", "Arn"]}
        assert (
            template["Resources"]["GatewayFunction"]["Properties"]["ReservedConcurrentExecutions"]
            > 0
        )
    else:
        assert not permissions


def test_io_bucket_lifecycle_is_tag_filtered_not_a_prefix_wildcard(template) -> None:
    rules = template["Resources"]["IoBucket"]["Properties"]["LifecycleConfiguration"]["Rules"]
    (ttl,) = [r for r in rules if r["Id"] == "ttl-7d"]
    assert (
        ttl["TagFilters"] == [{"Key": "medialake:ttl", "Value": "7d"}]
        and ttl["ExpirationInDays"] == 7
    )
    assert all("Prefix" not in r for r in rules)


@pytest.mark.parametrize("bucket", ["ArtifactBucket", "IoBucket"])
def test_buckets_follow_the_kms_and_s3_rules(template, bucket) -> None:
    p = template["Resources"][bucket]["Properties"]
    assert p["OwnershipControls"]["Rules"] == [{"ObjectOwnership": "BucketOwnerEnforced"}]
    assert p["VersioningConfiguration"] == {"Status": "Enabled"}
    (enc,) = p["BucketEncryption"]["ServerSideEncryptionConfiguration"]
    assert (
        enc["ServerSideEncryptionByDefault"]["SSEAlgorithm"] == "aws:kms"
        and enc["BucketKeyEnabled"] is False
    )
    policy = template["Resources"][f"{bucket}Policy"]["Properties"]["PolicyDocument"]
    sids = {s["Sid"] for s in policy["Statement"]}
    assert {"DenyInsecureTransport", "DenyOtherKeys"} <= sids


def test_only_the_agent_signs_and_home_reads_the_public_key(template) -> None:
    key = template["Resources"]["SigningKey"]["Properties"]
    assert (key["KeySpec"], key["KeyUsage"]) == ("ECC_NIST_P256", "SIGN_VERIFY")
    st = {s["Sid"]: s for s in key["KeyPolicy"]["Statement"]}
    agent = f"arn:aws:iam::{LOC}:role/ml-dev-modelctl-eu-central-1-agent"
    assert st["AgentSigns"]["Principal"] == {"AWS": agent}
    assert st["OnlyTheAgentSigns"]["Effect"] == "Deny"
    assert st["OnlyTheAgentSigns"]["Condition"] == {"ArnNotEquals": {"aws:PrincipalArn": agent}}
    assert (
        f"arn:aws:iam::{HOME}:role/ml-dev-modelctl-location-manager"
        in st["HomeReadsThePublicKey"]["Principal"]["AWS"]
    )
    assert "kms:Sign" not in json.dumps(st["HomeReadsThePublicKey"])


def test_the_location_role_trusts_only_the_location_manager_with_the_model_external_id(
    template,
) -> None:
    trust = template["Resources"]["ModelLocationRole"]["Properties"]["AssumeRolePolicyDocument"]
    manager = {"AWS": f"arn:aws:iam::{HOME}:role/ml-dev-modelctl-location-manager"}
    replicator = {"AWS": f"arn:aws:iam::{HOME}:role/ml-dev-modelctl-replicator-build"}
    both = {"AWS": [manager["AWS"], replicator["AWS"]]}
    assert all(st["Principal"] in (manager, replicator, both) for st in trust["Statement"])
    (assume,) = [
        st
        for st in trust["Statement"]
        if st["Action"] == "sts:AssumeRole" and st["Principal"] == manager
    ]
    assert assume["Condition"]["StringEquals"]["sts:ExternalId"] == "a" * 64
    roles = _of(template, "AWS::IAM::Role")
    assert all(
        r["Properties"]["PermissionsBoundary"] == {"Ref": "LocationBoundary"}
        for r in roles.values()
    )


def test_status_is_forwarded_only_to_home_status_through_the_delivery_role(template) -> None:
    rule = template["Resources"]["StatusForwardRule"]["Properties"]
    assert rule["EventPattern"]["detail-type"] == list(MODEL_DETAIL_TYPES)
    (target,) = rule["Targets"]
    assert target["Arn"] == INPUTS.home_status_bus_arn
    assert target["RoleArn"] == {"Fn::GetAtt": ["StatusDeliveryRole", "Arn"]}


def test_the_s3_endpoint_and_security_group_allow_only_the_location_buckets(template) -> None:
    ep = template["Resources"]["S3Endpoint"]["Properties"]["PolicyDocument"]
    (st,) = ep["Statement"]
    assert all("modelctl-artifacts-" in r or "modelctl-io-" in r for r in st["Resource"])
    sg = template["Resources"]["ModelSecurityGroup"]["Properties"]
    assert sg["SecurityGroupEgress"] == [
        {
            "IpProtocol": "tcp",
            "FromPort": 443,
            "ToPort": 443,
            "DestinationPrefixListId": "pl-6ea54007",
        }
    ]
    assert "SecurityGroupIngress" not in sg


def test_kms_keys_are_administered_by_the_deployer_not_the_root(template) -> None:
    for name, key in _of(template, "AWS::KMS::Key").items():
        (admin,) = [
            s for s in key["Properties"]["KeyPolicy"]["Statement"] if s["Sid"] == "Administer"
        ]
        assert admin["Principal"] == {"AWS": INPUTS.deployer_role_arn}, name


@pytest.mark.parametrize(
    "change",
    [
        {"location_account": HOME, "location_region": "eu-west-1"},
        {"network_profile": "byo"},
        {"external_id": "short"},
        {"home_invoker_role_arn": f"arn:aws:iam::{LOC}:role/not-home"},
        {"deployer_role_arn": f"arn:aws:iam::{HOME}:role/home-role"},
        {"home_status_bus_arn": f"arn:aws:events:eu-west-1:{LOC}:event-bus/x"},
        {"s3_prefix_list_id": "prefix"},
    ],
)
def test_bad_inputs_are_refused(change) -> None:
    with pytest.raises(StateError):
        build_foundation_template(replace(INPUTS, **change))


def test_a_same_account_second_region_location_is_allowed() -> None:
    t = build_foundation_template(
        replace(
            INPUTS,
            location_account=HOME,
            location_region="eu-central-1",
            deployer_role_arn=f"arn:aws:iam::{HOME}:role/ml-dev-satellite-manager",
        )
    )
    assert t["Outputs"]["FoundationVersion"] == {"Value": FOUNDATION_VERSION}


def test_outputs_fill_the_extension() -> None:
    outputs = {
        "FoundationVersion": FOUNDATION_VERSION,
        "LocationRoleArn": f"arn:aws:iam::{LOC}:role/ml-dev-modelctl-eu-central-1-location",
        "StatusDeliveryRoleArn": f"arn:aws:iam::{LOC}:role/ml-dev-modelctl-eu-central-1-status",
        "SigningKeyArn": f"arn:aws:kms:eu-central-1:{LOC}:key/1",
        "ArtifactBucketName": "a",
        "IoBucketName": "b",
        "ImagesRepositoryName": "c",
        "ArtifactsKeyArn": "k1",
        "IoKeyArn": "k2",
        "EcrKeyArn": "k3",
        "AgentFunctionName": "ml-dev-modelctl-agent",
        "GatewayFunctionName": "ml-dev-modelctl-gateway",
    }
    ext = extension_from_outputs(outputs)
    assert (
        ext["location_role_arn"].endswith("modelctl-eu-central-1-location")
        and ext["agent_id"] == "ml-dev-modelctl-agent"
    )
    assert ext["kms_key_arns"] == {"artifacts": "k1", "io": "k2", "ecr": "k3"}


def test_a_trust_epoch_changes_only_the_location_role() -> None:
    """A recreated home role is repaired by a reapply that rewrites the trust."""
    a = build_foundation_template(INPUTS)
    b = build_foundation_template(INPUTS.__class__(**{**INPUTS.__dict__, "trust_epoch": 1}))
    changed = [k for k in a["Resources"] if a["Resources"][k] != b["Resources"][k]]
    assert changed == ["ModelLocationRole"]
    # Only the trust document changes (so UpdateAssumeRolePolicy rewrites the pinned principal).
    ra, rb = (t["Resources"]["ModelLocationRole"]["Properties"] for t in (a, b))
    assert {k for k in ra if ra[k] != rb[k]} == {"AssumeRolePolicyDocument"}


def test_the_boundary_denies_nothing_a_bounded_role_is_granted(template) -> None:
    """A boundary Deny beats every Allow. Found live: a Deny with NotAction denied every action
    outside its three IAM actions, so Lambda refused the gateway's network interfaces."""
    import fnmatch

    boundary = template["Resources"]["LocationBoundary"]["Properties"]["PolicyDocument"]
    denies = [s for s in boundary["Statement"] if s["Effect"] == "Deny"]
    assert all("NotAction" not in s for s in denies)

    def listed(v):  # noqa: ANN001, ANN202
        return v if isinstance(v, list) else [v]

    granted: set[tuple[str, str]] = set()
    for name, res in template["Resources"].items():
        if res["Type"] == "AWS::IAM::Role":
            for policy in res["Properties"].get("Policies", []):
                for st in policy["PolicyDocument"]["Statement"]:
                    granted |= {(name, a) for a in listed(st["Action"])}
        if res["Type"] == "AWS::IAM::Policy":
            for st in res["Properties"]["PolicyDocument"]["Statement"]:
                for role in res["Properties"]["Roles"]:
                    granted |= {(role["Ref"], a) for a in listed(st["Action"])}
    unconditional = [
        a
        for s in denies
        if "Condition" not in s and s["Resource"] == "*"
        for a in listed(s["Action"])
    ]
    blocked = sorted(
        (role, action)
        for role, action in granted
        if any(fnmatch.fnmatchcase(action, d) for d in unconditional)
    )
    assert blocked == [], blocked
    for action in ("ec2:CreateNetworkInterface", "s3:GetObject", "kms:Sign", "dynamodb:PutItem"):
        assert not any(fnmatch.fnmatchcase(action, d) for d in unconditional), action


def test_location_code_must_be_in_the_satellite_artifact_bucket_under_the_code_prefix() -> None:
    assert "CodeBucket" not in build_foundation_template(replace(INPUTS, code=CODE))["Resources"]
    for code in (
        replace(CODE, bucket="ml-dev-modelctl-code-x"),
        replace(CODE, agent_key="layers/shared-utilities/latest.zip"),
    ):
        with pytest.raises(StateError):
            build_foundation_template(replace(INPUTS, code=code))


def test_with_the_runtime_layer_the_agent_has_the_driver_settings() -> None:
    from models.runtime.drivers.sagemaker_async.settings import ENV as DRIVER_ENV

    t = build_foundation_template(replace(INPUTS, code=CODE))
    agent = t["Resources"]["AgentFunction"]["Properties"]
    assert agent["Architectures"] == ["arm64"]
    assert agent["Layers"][1] == {"Ref": "RuntimeLayer"}
    assert "AWSLambdaPowertoolsPythonV3-python313-arm64" in agent["Layers"][0]
    env = agent["Environment"]["Variables"]
    for name in (
        DRIVER_ENV.EXEC_ROLE_ARN,
        DRIVER_ENV.SUBNET_IDS,
        DRIVER_ENV.SECURITY_GROUP_ID,
        DRIVER_ENV.SUCCESS_TOPIC_ARN,
        DRIVER_ENV.FAILURE_TOPIC_ARN,
        DRIVER_ENV.RESOURCE_PREFIX,
        DRIVER_ENV.ENVIRONMENT,
        DRIVER_ENV.IO_BUCKET,
        DRIVER_ENV.KMS_KEY_ARN,
    ):
        assert name in env, name
    assert env["MODELS_RUNTIME_TABLE_NAME"] == {"Ref": "RegistryTable"}
    layer = t["Resources"]["RuntimeLayer"]["Properties"]
    assert layer["Content"]["S3Key"] == CODE.runtime_key
    exec_policy = t["Resources"]["SageMakerExecRole"]["Properties"]["Policies"][0]
    sids = {st["Sid"] for st in exec_policy["PolicyDocument"]["Statement"]}
    assert {"PublishAsyncTopics", "VpcHostingEnis"} <= sids


def test_the_runtime_roles_may_list_model_bundles(template) -> None:
    role = template["Resources"]["SageMakerExecRole"]["Properties"]["Policies"][0]
    (st,) = [s for s in role["PolicyDocument"]["Statement"] if s["Sid"] == "ListArtifacts"]
    assert st["Action"] == "s3:ListBucket" and not st["Resource"].endswith("/*")
    assert st["Condition"] == {"StringLike": {"s3:prefix": "models/*"}}
    policy = template["Resources"]["ArtifactBucketPolicy"]["Properties"]["PolicyDocument"]
    assert any(s.get("Sid") == "RuntimeList" for s in policy["Statement"])


def test_the_gateway_may_list_its_io_prefix(template) -> None:
    role = template["Resources"]["GatewayRole"]["Properties"]["Policies"][0]
    (st,) = [s for s in role["PolicyDocument"]["Statement"] if s["Sid"] == "IoList"]
    assert st["Action"] == "s3:ListBucket"
    assert st["Condition"] == {"StringLike": {"s3:prefix": "models-io/*"}}


def test_the_agent_may_delete_interfaces_only_in_its_own_subnets() -> None:
    t = build_foundation_template(replace(INPUTS, code=CODE))
    role = t["Resources"]["AgentRole"]["Properties"]["Policies"][0]["PolicyDocument"]
    (st,) = [s for s in role["Statement"] if s["Sid"] == "ReleaseEndpointInterfaces"]
    assert st["Action"] == "ec2:DeleteNetworkInterface"
    assert len(st["Condition"]["ArnEquals"]["ec2:Subnet"]) == 2


def test_the_agent_reads_alarm_tags_like_homes_deploy_worker() -> None:
    """The SageMaker driver reads an existing alarm's tags before it updates it; home's
    deploy worker has the grant, and the agent lacked it (found in a gate-run canary upgrade)."""
    t = build_foundation_template(replace(INPUTS, code=CODE))
    role = t["Resources"]["AgentRole"]["Properties"]["Policies"][0]["PolicyDocument"]
    (st,) = [s for s in role["Statement"] if s["Sid"] == "DriverReads"]
    assert "cloudwatch:ListTagsForResource" in st["Action"]
    assert "servicequotas:ListServiceQuotas" in st["Action"]  # quotaCheck


def test_the_broker_writes_tagged_inputs_and_reads_outputs_only(template) -> None:
    """Job input/ writes carry the TTL tag; output/ reads; nothing else."""
    broker = f"arn:aws:iam::{HOME}:role/ml-dev-models-transfer-broker"
    io = template["Resources"]["IoBucketPolicy"]["Properties"]["PolicyDocument"]["Statement"]
    mine = [st for st in io if json.dumps(st.get("Principal")) == json.dumps({"AWS": broker})]
    assert {st["Sid"] for st in mine} == {"BrokerWritesInputs", "BrokerReadsOutputs"}
    (write,) = [st for st in mine if st["Sid"] == "BrokerWritesInputs"]
    assert write["Action"] == ["s3:PutObject", "s3:PutObjectTagging"]
    assert write["Resource"].endswith("/models-io/*/input/*")
    assert write["Condition"] == {"StringEquals": {"s3:RequestObjectTag/medialake:ttl": "7d"}}
    (read,) = [st for st in mine if st["Sid"] == "BrokerReadsOutputs"]
    assert read["Action"] == ["s3:GetObject"] and read["Resource"].endswith(
        "/models-io/*/async-output/results/*"
    )
    key = template["Resources"]["IoKey"]["Properties"]["KeyPolicy"]["Statement"]
    grants = {st["Sid"]: st for st in key if broker in json.dumps(st.get("Principal"))}
    assert set(grants) == {"BrokerEncryptsInputs", "BrokerDecryptsOutputs"}
    ctx = grants["BrokerEncryptsInputs"]["Condition"]["StringLike"]
    assert ctx["kms:EncryptionContext:aws:s3:arn"].endswith("/models-io/*/input/*")
    # Decrypt matches the objects the bucket grant reads, not a prefix SageMaker never writes.
    out = grants["BrokerDecryptsOutputs"]["Condition"]["StringLike"]
    assert out["kms:EncryptionContext:aws:s3:arn"].endswith("/models-io/*/async-output/results/*")
    # The broker is in no other bucket, key or role policy.
    others = json.dumps(
        {k: v for k, v in template["Resources"].items() if k not in ("IoBucketPolicy", "IoKey")}
    )
    assert broker not in others
