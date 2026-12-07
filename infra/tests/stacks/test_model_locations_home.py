"""Home side of runtime-model locations in ``ModelRuntimeStack``."""

from __future__ import annotations

import json
from typing import Any

import pytest
from aws_cdk.assertions import Template

from .test_model_runtime_stack import ACCOUNT, PREFIX, _of_type, _stack

LOCATION_ACCOUNTS = ("777788889999", ACCOUNT)


@pytest.fixture(scope="module")
def template() -> dict[str, Any]:
    return Template.from_stack(_stack(location_accounts=LOCATION_ACCOUNTS)).to_json()


@pytest.fixture(scope="module")
def bare() -> dict[str, Any]:
    return Template.from_stack(_stack()).to_json()


def _role(template: dict[str, Any], suffix: str) -> tuple[str, dict[str, Any]]:
    (found,) = [
        (k, v)
        for k, v in _of_type(template, "AWS::IAM::Role").items()
        if json.dumps(v["Properties"].get("RoleName", "")).endswith(f'-modelctl-{suffix}"')
    ]
    return found


def _policies_of(template: dict[str, Any], role_id: str) -> list[dict[str, Any]]:
    return [
        st
        for p in _of_type(template, "AWS::IAM::Policy").values()
        if {"Ref": role_id} in p["Properties"]["Roles"]
        for st in p["Properties"]["PolicyDocument"]["Statement"]
    ]


def test_the_location_manager_trusts_only_the_worker_with_a_source_identity(template) -> None:
    worker_id, _ = _role(template, "locations-worker")
    _, manager = _role(template, "location-manager")
    statements = manager["Properties"]["AssumeRolePolicyDocument"]["Statement"]
    principals = {json.dumps(s["Principal"], sort_keys=True) for s in statements}
    assert principals == {json.dumps({"AWS": {"Fn::GetAtt": [worker_id, "Arn"]}}, sort_keys=True)}
    (source,) = [s for s in statements if s["Action"] == "sts:SetSourceIdentity"]
    assert source["Condition"] == {"StringLike": {"sts:SourceIdentity": "system.*"}}


def test_the_location_manager_enters_only_registered_accounts(template) -> None:
    manager_id, _ = _role(template, "location-manager")
    statements = {s["Sid"]: s for s in _policies_of(template, manager_id)}
    assume = statements["AssumeModelLocationRoles"]
    assert assume["Action"] == ["sts:AssumeRole", "sts:TagSession", "sts:SetSourceIdentity"]
    assert assume["Resource"]["Fn::Join"][1][-1].endswith(f":role/{PREFIX}-dev-modelctl-*-location")
    assert assume["Condition"] == {
        "StringEquals": {"aws:ResourceAccount": sorted(LOCATION_ACCOUNTS)}
    }
    assert statements["ReadSigningPublicKeys"]["Condition"] == assume["Condition"]


def test_with_no_registered_account_the_manager_can_assume_nothing(bare) -> None:
    manager_id, _ = _role(bare, "location-manager")
    assert _policies_of(bare, manager_id) == []


def test_the_status_bus_has_no_cdk_policy_and_feeds_the_verifier(template) -> None:
    (bus_id, bus) = [
        (k, v)
        for k, v in _of_type(template, "AWS::Events::EventBus").items()
        if v["Properties"]["Name"].endswith("-modelctl-status")
    ][0]
    assert "Policy" not in bus["Properties"]
    assert not _of_type(template, "AWS::Events::EventBusPolicy")
    (rule,) = [
        r
        for r in _of_type(template, "AWS::Events::Rule").values()
        if r["Properties"].get("EventBusName") == {"Ref": bus_id}
    ]
    assert rule["Properties"]["EventPattern"]["source"] == ["media-lake.modelctl"]
    assert len(rule["Properties"]["EventPattern"]["detail-type"]) == 4


def test_the_location_home_boundary_denies_iam(template) -> None:
    (boundary,) = [
        v
        for v in _of_type(template, "AWS::IAM::ManagedPolicy").values()
        if v["Properties"]["ManagedPolicyName"].endswith("-modelctl-location-home-boundary")
    ]
    (deny,) = [
        s for s in boundary["Properties"]["PolicyDocument"]["Statement"] if s["Effect"] == "Deny"
    ]
    assert deny["Action"] == "iam:*"


def test_only_the_worker_writes_the_status_bus_policy(template) -> None:
    writers = []
    for role_id in _of_type(template, "AWS::IAM::Role"):
        for st in _policies_of(template, role_id):
            actions = st["Action"] if isinstance(st["Action"], list) else [st["Action"]]
            if "events:PutPermission" in actions:
                writers.append(role_id)
    worker_id, _ = _role(template, "locations-worker")
    assert writers == [worker_id]


def test_the_status_refused_alarm_exists(template) -> None:
    names = [
        a["Properties"]["AlarmName"] for a in _of_type(template, "AWS::CloudWatch::Alarm").values()
    ]
    assert f"{PREFIX}-dev-modelctl-status-refused" in names
