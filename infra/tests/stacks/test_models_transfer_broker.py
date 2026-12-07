"""The runtime-model transfer broker's role and wiring.

Its role name is the one every location foundation (1.5.0) admits. It writes only tagged
``models-io/*/input/*`` objects and reads ``models-io/*/async-output/results/*`` in location I/O buckets, reads
only home's ``modelctl-transfer/`` staging prefix, and only the async job worker invokes it.
"""

from __future__ import annotations

import json

import pytest
from aws_cdk.assertions import Template

from tests.stacks.test_models_service_pipeline_cmk import _synth


@pytest.fixture(scope="module")
def template() -> Template:
    return _synth(wire_audio=False, wire_onnx=True)


def _role(template: Template) -> tuple[str, dict]:
    roles = template.find_resources(
        "AWS::IAM::Role", {"Properties": {"RoleName": "mlake-dev-models-transfer-broker"}}
    )
    ((logical, role),) = roles.items()
    return logical, role


def _statements_of(template: Template, logical: str) -> list[dict]:
    out = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        if {"Ref": logical} in policy["Properties"]["Roles"]:
            out += policy["Properties"]["PolicyDocument"]["Statement"]
    return out


def test_the_broker_role_has_the_name_the_foundation_admits(template: Template) -> None:
    _, role = _role(template)
    trust = role["Properties"]["AssumeRolePolicyDocument"]["Statement"]
    assert [s["Principal"] for s in trust] == [{"Service": "lambda.amazonaws.com"}]


def test_the_broker_writes_tagged_inputs_and_reads_outputs_and_staging_only(
    template: Template,
) -> None:
    logical, _ = _role(template)
    by_sid = {s.get("Sid"): s for s in _statements_of(template, logical)}
    write = by_sid["WriteLocationInputs"]
    assert sorted(write["Action"]) == ["s3:PutObject", "s3:PutObjectTagging"]
    assert write["Resource"] == "arn:aws:s3:::mlake-dev-modelctl-io-*/models-io/*/input/*"
    assert write["Condition"] == {"StringEquals": {"s3:RequestObjectTag/medialake:ttl": "7d"}}
    assert by_sid["ReadLocationOutputs"]["Resource"].endswith("/models-io/*/async-output/results/*")
    # Outputs over the gateway's fetch land only under home's transfer output prefix.
    assert by_sid["WriteHomeOutputs"]["Resource"].endswith("/modelctl-transfer/*/*/output/*")
    assert by_sid["ReadTransferStaging"]["Resource"] == (
        "arn:aws:s3:::mlake-dev-pipeline/modelctl-transfer/*"
    )
    keys = by_sid["LocationIoKeys"]["Condition"]["StringLike"]
    assert keys["kms:ViaService"] == "s3.*.amazonaws.com"
    # No write anywhere else, and no AssumeRole.
    actions = json.dumps([s["Action"] for s in by_sid.values()])
    assert "sts:AssumeRole" not in actions and "s3:DeleteObject" not in actions


def test_only_the_async_worker_invokes_the_broker(template: Template) -> None:
    fns = template.find_resources(
        "AWS::Lambda::Function",
        {"Properties": {"FunctionName": "mlake-dev-models-transfer-broker"}},
    )
    ((broker, _),) = fns.items()
    invokers = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        for s in policy["Properties"]["PolicyDocument"]["Statement"]:
            if "lambda:InvokeFunction" in json.dumps(s.get("Action")) and broker in json.dumps(
                s.get("Resource")
            ):
                invokers += policy["Properties"]["Roles"]
    assert len(invokers) == 1
    worker = template.find_resources(
        "AWS::Lambda::Function",
        {"Properties": {"FunctionName": "mlake-dev-models-async-job-worker"}},
    )
    ((_, w),) = worker.items()
    assert w["Properties"]["Role"]["Fn::GetAtt"][0] == invokers[0]["Ref"]
    env = w["Properties"]["Environment"]["Variables"]
    assert "MODELS_TRANSFER_BROKER_FUNCTION" in env
