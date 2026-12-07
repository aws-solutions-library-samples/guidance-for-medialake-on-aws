"""Location trust and sessions.

The documents are checked here; STS's enforcement of every condition (wrong external ID, missing
tag, extra tag key, bad source identity) is checked live in a gate run.
"""

from __future__ import annotations

import json

import boto3
import pytest
from moto import mock_aws

from models.runtime.errors import ErrorCode, StateError
from models.runtime.infra.location_session import assume_location_session
from models.runtime.state.location_trust import (
    LOCATION_MANAGER_OPERATIONS,
    location_manager_policy,
    location_role_trust_policy,
    session_request,
    source_identity,
)

HOME, LOC_ACCOUNT = "555566667777", "210987654321"
EXT_ID = "a" * 64
ROLE = f"arn:aws:iam::{LOC_ACCOUNT}:role/ml-dev-modelctl-eu-central-1-location"
SAT = {"account_id": LOC_ACCOUNT, "region": "eu-central-1", "external_id": "satellite-own-id"}
EXTENSION = {"location_id": "loc-eu-central-1-a", "external_id": EXT_ID, "location_role_arn": ROLE}


def _request(**over):
    args = {
        "extension": EXTENSION,
        "satellite": SAT,
        "location_id": "loc-eu-central-1-a",
        "operation": "probe",
        "identity": "system.reconcile",
        "prefix": "ml",
        "environment": "dev",
    }
    args.update(over)
    return session_request(**args)


def test_the_trust_policy_admits_only_the_location_manager_with_every_condition() -> None:
    doc = location_role_trust_policy(
        home_account=HOME,
        prefix="ml",
        environment="dev",
        location_id="loc-eu-central-1-a",
        external_id=EXT_ID,
    )
    # One statement per STS action: a chained AssumeRole authorizes each with its own context.
    by_action = {st["Action"]: st for st in doc["Statement"]}
    assert set(by_action) == {"sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"}
    manager = {"AWS": f"arn:aws:iam::{HOME}:role/ml-dev-modelctl-location-manager"}
    assert all(st["Principal"] == manager for st in doc["Statement"])
    assert "replicate-image" not in json.dumps(doc)
    c = by_action["sts:AssumeRole"]["Condition"]
    assert c["StringEquals"]["sts:ExternalId"] == EXT_ID
    assert c["StringEquals"]["aws:RequestTag/medialake:deployment"] == "ml-dev"
    assert c["StringEquals"]["aws:RequestTag/medialake:location"] == "loc-eu-central-1-a"
    assert c["StringEquals"]["aws:RequestTag/medialake:operation"] == list(
        LOCATION_MANAGER_OPERATIONS
    )
    tags = by_action["sts:TagSession"]["Condition"]
    assert tags["ForAllValues:StringEquals"]["aws:TagKeys"] == [
        "medialake:deployment",
        "medialake:location",
        "medialake:operation",
    ]
    assert tags["Null"]["aws:TagKeys"] == "false"
    for cond in (c, by_action["sts:SetSourceIdentity"]["Condition"]):
        assert cond["Null"]["sts:SourceIdentity"] == "false"
        assert cond["StringLike"] == {"sts:SourceIdentity": ["user.*", "system.*"]}
    # Only AssumeRole carries the external ID: STS omits it from the other actions' context.
    assert "sts:ExternalId" not in json.dumps(by_action["sts:TagSession"])


def test_with_the_replicator_the_trust_fits_iam_and_pins_replicate_image() -> None:
    replicator = "arn:aws:iam::555566667777:role/medialake-production-modelctl-replicator-build"
    doc = location_role_trust_policy(
        home_account=HOME,
        prefix="medialake",
        environment="production",
        location_id="loc-eu-central-1-abcdefgh",
        external_id=EXT_ID,
        epoch=99,
        replicator_role_arn=replicator,
    )
    # IAM's default trust policy limit (ACLSizePerRole), whitespace excluded.
    assert len(json.dumps(doc, separators=(",", ":"))) < 2048
    assumes = [st for st in doc["Statement"] if st["Action"] == "sts:AssumeRole"]
    (repl,) = [st for st in assumes if st["Principal"] == {"AWS": replicator}]
    eq = repl["Condition"]["StringEquals"]
    assert eq["aws:RequestTag/medialake:operation"] == "replicate-image"
    assert eq["sts:SourceIdentity"] == "system.replicator" and eq["sts:ExternalId"] == EXT_ID
    (manager,) = [st for st in assumes if st is not repl]
    assert "replicate-image" not in json.dumps(manager)


def test_the_manager_policy_names_only_the_model_role_in_registered_accounts() -> None:
    assert location_manager_policy(prefix="ml", environment="dev")["Statement"] == []
    (st,) = location_manager_policy(
        prefix="ml", environment="dev", accounts=[LOC_ACCOUNT, HOME, LOC_ACCOUNT]
    )["Statement"]
    assert st["Resource"] == "arn:aws:iam::*:role/ml-dev-modelctl-*-location"
    assert st["Condition"] == {"StringEquals": {"aws:ResourceAccount": sorted([HOME, LOC_ACCOUNT])}}
    (org,) = location_manager_policy(prefix="ml", environment="dev", organization_id="o-abc123")[
        "Statement"
    ]
    assert org["Condition"] == {"StringEquals": {"aws:ResourceOrgID": "o-abc123"}}


def test_a_session_carries_the_model_external_id_tags_identity_and_an_agent_only_policy() -> None:
    req = _request()
    kw = req.as_kwargs()
    assert (
        kw["RoleArn"] == ROLE
        and kw["ExternalId"] == EXT_ID
        and kw["ExternalId"] != SAT["external_id"]
    )
    assert kw["SourceIdentity"] == "system.reconcile" and kw["DurationSeconds"] == 900
    assert kw["Tags"] == [
        {"Key": "medialake:deployment", "Value": "ml-dev"},
        {"Key": "medialake:location", "Value": "loc-eu-central-1-a"},
        {"Key": "medialake:operation", "Value": "probe"},
    ]
    policy = json.loads(kw["Policy"])
    (st,) = policy["Statement"]
    assert st["Action"] == "lambda:InvokeFunction"
    assert (
        st["Resource"]
        == f"arn:aws:lambda:eu-central-1:{LOC_ACCOUNT}:function:ml-dev-modelctl-agent"
    )


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"operation": "replicate-image"}, ErrorCode.OPERATION_NOT_ALLOWED),
        ({"identity": "admin"}, ErrorCode.SOURCE_IDENTITY_INVALID),
        ({"identity": "user."}, ErrorCode.SOURCE_IDENTITY_INVALID),
        ({"location_id": "loc-other"}, ErrorCode.STATE_CONFLICT),
        ({"extension": {**EXTENSION, "location_role_arn": None}}, ErrorCode.LOCATION_NOT_READY),
        (
            {
                "extension": {
                    **EXTENSION,
                    "location_role_arn": f"arn:aws:iam::{HOME}:role/ml-dev-modelctl-eu-central-1-location",
                }
            },
            ErrorCode.STATE_CONFLICT,
        ),
        (
            {
                "extension": {
                    **EXTENSION,
                    "location_role_arn": f"arn:aws:iam::{LOC_ACCOUNT}:role/ml-dev-other",
                }
            },
            ErrorCode.STATE_CONFLICT,
        ),
    ],
)
def test_a_session_request_is_refused_before_sts(over, code) -> None:
    with pytest.raises(StateError) as exc:
        _request(**over)
    assert exc.value.code == code


@pytest.mark.parametrize("value", ["", "a" * 57, "has space", "semi;colon"])
def test_source_identity_is_validated_home_side(value) -> None:
    with pytest.raises(StateError):
        source_identity("user", value)
    with pytest.raises(StateError):
        source_identity("tenant", "ok")
    assert source_identity("user", "u-123@example.com") == "user.u-123@example.com"


def test_the_helper_sends_the_request_to_sts_unchanged(monkeypatch) -> None:
    monkeypatch.setenv("AWS_DEFAULT_REGION", "eu-west-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    sent = {}

    class Sts:
        def assume_role(self, **kw):
            sent.update(kw)
            return {
                "Credentials": {"AccessKeyId": "AK", "SecretAccessKey": "SK", "SessionToken": "T"}
            }

    creds = assume_location_session(_request(), sts=Sts())
    assert creds == {
        "aws_access_key_id": "AK",
        "aws_secret_access_key": "SK",
        "aws_session_token": "T",
    }
    assert sent == _request().as_kwargs()
    with mock_aws():  # STS accepts the shape (moto does not evaluate the trust conditions)
        iam = boto3.client("iam")
        doc = location_role_trust_policy(
            home_account="123456789012",
            prefix="ml",
            environment="dev",
            location_id="loc-eu-central-1-a",
            external_id=EXT_ID,
        )
        role = iam.create_role(
            RoleName="ml-dev-modelctl-eu-west-1-location",
            AssumeRolePolicyDocument=json.dumps(doc),
        )
        req = session_request(
            extension={**EXTENSION, "location_role_arn": role["Role"]["Arn"]},
            satellite={"account_id": "123456789012", "region": "eu-west-1"},
            location_id="loc-eu-central-1-a",
            operation="apply",
            identity="user.admin-1",
            prefix="ml",
            environment="dev",
        )
        assert assume_location_session(req)["aws_session_token"]
