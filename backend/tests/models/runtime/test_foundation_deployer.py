"""The foundation deployer role.

CloudFormation deploys the foundation as this role, so its policy must cover every resource the
template creates, by name, and nothing a model would use. The template's KMS keys must name it as
their administrator.
"""

from __future__ import annotations

import fnmatch
import json
from typing import Any

import pytest

from models.runtime.foundation import deployer as deployer_module
from models.runtime.foundation.deployer import (
    deployer_policy,
    deployer_role_name,
    deployer_trust_policy,
    foundation_stack_name,
    provisioner_statements,
)
from models.runtime.foundation.template import (
    IAM_SUFFIXES,
    ROLE_NAME_LIMIT,
    FoundationCode,
    build_foundation_template,
    foundation_names,
)

from .test_foundation_template import INPUTS

PREFIX, ENV, ACCT = INPUTS.prefix, INPUTS.environment, INPUTS.location_account

#: Resource type → (an ARN for the resource, the actions CloudFormation needs to create it).
_CREATE = {
    "AWS::IAM::Role": ("arn:aws:iam::{a}:role/{n}", ["iam:CreateRole", "iam:PutRolePolicy"]),
    "AWS::IAM::ManagedPolicy": ("arn:aws:iam::{a}:policy/{n}", ["iam:CreatePolicy"]),
    "AWS::S3::Bucket": ("arn:aws:s3:::{n}", ["s3:CreateBucket", "s3:PutBucketPolicy"]),
    "AWS::ECR::Repository": ("arn:aws:ecr:{r}:{a}:repository/{n}", ["ecr:CreateRepository"]),
    "AWS::DynamoDB::Table": ("arn:aws:dynamodb:{r}:{a}:table/{n}", ["dynamodb:CreateTable"]),
    "AWS::Events::EventBus": ("arn:aws:events:{r}:{a}:event-bus/{n}", ["events:CreateEventBus"]),
    "AWS::Lambda::Function": ("arn:aws:lambda:{r}:{a}:function:{n}", ["lambda:CreateFunction"]),
    "AWS::Lambda::LayerVersion": (
        "arn:aws:lambda:{r}:{a}:layer:{n}",
        ["lambda:PublishLayerVersion"],
    ),
    "AWS::SNS::Topic": ("arn:aws:sns:{r}:{a}:{n}", ["sns:CreateTopic", "sns:TagResource"]),
}
_NAME = {
    "AWS::IAM::Role": "RoleName",
    "AWS::IAM::ManagedPolicy": "ManagedPolicyName",
    "AWS::S3::Bucket": "BucketName",
    "AWS::ECR::Repository": "RepositoryName",
    "AWS::DynamoDB::Table": "TableName",
    "AWS::Events::EventBus": "Name",
    "AWS::Lambda::Function": "FunctionName",
    "AWS::Lambda::LayerVersion": "LayerName",
    "AWS::SNS::Topic": "TopicName",
}


def _allowed(policy: dict[str, Any], action: str, resource: str) -> bool:
    def matches(st: dict[str, Any]) -> bool:
        actions = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
        resources = st["Resource"] if isinstance(st["Resource"], list) else [st["Resource"]]
        return any(fnmatch.fnmatchcase(action, a) for a in actions) and any(
            fnmatch.fnmatchcase(resource, r) for r in resources
        )

    statements = policy["Statement"]
    unconditional_deny = any(
        st["Effect"] == "Deny" and "Condition" not in st and matches(st) for st in statements
    )
    return not unconditional_deny and any(
        st["Effect"] == "Allow" and matches(st) for st in statements
    )


@pytest.fixture(params=["storage", "with-code"])
def template(request) -> dict[str, Any]:
    code = None
    if request.param == "with-code":
        code = FoundationCode(
            bucket=f"{PREFIX}-{ENV}-connector-artifacts-{INPUTS.location_account}-"
            f"{INPUTS.location_region}",
            agent_key="modelctl/location-code/agent/" + "a" * 64 + ".zip",
            gateway_key="modelctl/location-code/gateway/" + "b" * 64 + ".zip",
            runtime_key="modelctl/location-code/runtime/" + "c" * 64 + ".zip",
        )
    inputs = INPUTS.__class__(**{**INPUTS.__dict__, "code": code})
    return build_foundation_template(inputs)


def test_the_deployer_may_create_every_named_resource(template) -> None:
    policy = deployer_policy(PREFIX, ENV, ACCT)
    checked = 0
    for logical, res in template["Resources"].items():
        kind = res["Type"]
        if kind not in _CREATE:
            continue
        name = res["Properties"][_NAME[kind]]
        arn_shape, actions = _CREATE[kind]
        arn = arn_shape.format(a=ACCT, r=INPUTS.location_region, n=name)
        for action in actions:
            assert _allowed(policy, action, arn), (logical, action, arn)
        checked += 1
    assert checked >= 12


def test_the_deployer_administers_the_keys(template) -> None:
    deployer = f"arn:aws:iam::{ACCT}:role/{deployer_role_name(PREFIX, ENV)}"
    assert INPUTS.deployer_role_arn == deployer
    keys = [r for r in template["Resources"].values() if r["Type"] == "AWS::KMS::Key"]
    assert keys
    for key in keys:
        admin = [
            s for s in key["Properties"]["KeyPolicy"]["Statement"] if s.get("Sid") == "Administer"
        ]
        assert admin and admin[0]["Principal"] == {"AWS": deployer}


def test_the_deployer_cannot_touch_model_resources_or_urls() -> None:
    policy = deployer_policy(PREFIX, ENV, ACCT)
    for action, resource in [
        ("iam:CreateRole", f"arn:aws:iam::{ACCT}:role/{PREFIX}-{ENV}-model-abc"),
        (
            "lambda:CreateFunction",
            f"arn:aws:lambda:eu-central-1:{ACCT}:function:{PREFIX}-{ENV}-model-x",
        ),
        (
            "lambda:CreateFunctionUrlConfig",
            f"arn:aws:lambda:eu-central-1:{ACCT}:function:{PREFIX}-{ENV}-modelctl-gateway",
        ),
        ("iam:CreateRole", f"arn:aws:iam::{ACCT}:role/{PREFIX}-{ENV}-satellite-x"),
        ("s3:CreateBucket", f"arn:aws:s3:::{PREFIX}-{ENV}-pipeline-io"),
    ]:
        assert not _allowed(policy, action, resource), (action, resource)


def test_new_roles_must_carry_the_location_boundary() -> None:
    (deny,) = [
        s
        for s in deployer_policy(PREFIX, ENV, ACCT)["Statement"]
        if s["Sid"] == "CreateRolesOnlyWithTheBoundary"
    ]
    pattern = deny["Condition"]["StringNotLike"]["iam:PermissionsBoundary"]
    boundary = f"arn:aws:iam::{ACCT}:policy/{PREFIX}-{ENV}-modelctl-eu-central-1-location-boundary"
    assert fnmatch.fnmatchcase(boundary, pattern)
    home = f"arn:aws:iam::{ACCT}:policy/{PREFIX}-{ENV}-modelctl-runtime-boundary"
    assert not fnmatch.fnmatchcase(home, pattern)


def test_trust_is_cloudformation_in_the_location_account_only() -> None:
    (st,) = deployer_trust_policy(ACCT)["Statement"]
    assert st["Principal"] == {"Service": "cloudformation.amazonaws.com"}
    assert st["Condition"] == {"StringEquals": {"aws:SourceAccount": ACCT}}


def test_the_provisioner_may_run_only_the_foundation_stack_as_the_deployer() -> None:
    by_sid = {s["Sid"]: s for s in provisioner_statements(PREFIX, ENV, ACCT)}
    assert by_sid["ModelFoundationStack"]["Resource"].endswith(
        f"stack/{foundation_stack_name(PREFIX, ENV)}/*"
    )
    passrole = by_sid["PassModelFoundationDeployer"]
    assert passrole["Resource"].endswith(f":role/{deployer_role_name(PREFIX, ENV)}")
    assert (
        passrole["Condition"]["StringEquals"]["iam:PassedToService"]
        == "cloudformation.amazonaws.com"
    )


def test_the_deployer_policy_fits_an_inline_policy() -> None:
    assert len(json.dumps(deployer_policy(PREFIX, ENV, ACCT), separators=(",", ":"))) < 10_240


def test_role_suffixes_match_the_template() -> None:
    template_roles = tuple(v for k, v in IAM_SUFFIXES.items() if k != "boundary")
    assert template_roles == deployer_module._ROLE_SUFFIXES


def test_two_regions_in_one_account_share_no_iam_name() -> None:
    """item 4: two locations in one account (or one in home's) never collide."""
    keys = [*IAM_SUFFIXES]
    a = foundation_names(PREFIX, ENV, ACCT, "eu-central-1")
    b = foundation_names(PREFIX, ENV, ACCT, "eu-south-2")
    assert not {a[k] for k in keys} & {b[k] for k in keys}
    home = {
        f"{PREFIX}-{ENV}-modelctl-{s}"
        for s in ("sagemaker-async-exec", "lambda-container-exec", "location-manager", "api")
    }
    assert not {a[k] for k in keys} & home


def test_deployer_patterns_never_match_home_roles() -> None:
    policy = deployer_policy(PREFIX, ENV, ACCT)
    for name in (
        "sagemaker-async-exec",
        "lambda-container-exec",
        "location-manager",
        "runtime-boundary",
        "build-abc",
    ):
        arn = f"arn:aws:iam::{ACCT}:role/{PREFIX}-{ENV}-modelctl-{name}"
        assert not _allowed(policy, "iam:CreateRole", arn), arn
        assert not _allowed(policy, "iam:PassRole", arn), arn


@pytest.mark.parametrize("region", ["eu-central-1", "ap-southeast-5", "us-gov-west-1"])
def test_the_longest_role_names_fit(region) -> None:
    names = foundation_names("medialake", "production", ACCT, region)
    for key in IAM_SUFFIXES:
        if key != "boundary":
            assert len(names[key]) <= ROLE_NAME_LIMIT, names[key]
        arn = f"arn:aws:iam::{ACCT}:role/{names[key]}"
        assert _allowed(
            deployer_policy("medialake", "production", ACCT),
            "iam:CreateRole" if key != "boundary" else "iam:CreatePolicy",
            arn if key != "boundary" else arn.replace(":role/", ":policy/"),
        ), names[key]


def test_in_home_account_the_deployer_cannot_act_in_home_region() -> None:
    (deny,) = [
        s
        for s in deployer_policy(PREFIX, ENV, ACCT, home_region="eu-west-1")["Statement"]
        if s["Sid"] == "NeverHomeRegion"
    ]
    assert deny["Condition"] == {"StringEquals": {"aws:RequestedRegion": "eu-west-1"}}
    assert "NeverHomeRegion" not in {
        s["Sid"] for s in deployer_policy(PREFIX, ENV, ACCT)["Statement"]
    }


def test_the_deployer_reads_only_location_code_from_the_satellite_artifact_bucket() -> None:
    from fnmatch import fnmatchcase

    policy = deployer_policy(PREFIX, ENV, ACCT)
    (code,) = [s for s in policy["Statement"] if s.get("Sid") == "FunctionCode"]
    bucket = f"{PREFIX}-{ENV}-connector-artifacts-{ACCT}-eu-central-1"
    assert fnmatchcase(
        f"arn:aws:s3:::{bucket}/modelctl/location-code/agent/x.zip", code["Resource"]
    )
    for other in ("layers/shared-utilities/latest.zip", "connectors/c.zip", "nodes/n.zip"):
        assert not fnmatchcase(f"arn:aws:s3:::{bucket}/{other}", code["Resource"])
