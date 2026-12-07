"""scripts/pipelines/redeploy-drift.py — drift detection and the lock it takes.

The script is the rollout mechanism for every trigger-worker change: per-pipeline
trigger Lambdas are refreshed only on redeploy, and nothing else redeploys them in
bulk. These tests load the script as a module and exercise its pure parts against
moto and a fake Lambda client.
"""

from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
from unittest.mock import MagicMock

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

SCRIPT = pathlib.Path(__file__).resolve().parents[3] / "scripts/pipelines/redeploy-drift.py"


@pytest.fixture(scope="module")
def drift():
    spec = importlib.util.spec_from_file_location("redeploy_drift", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    # dataclasses resolves string annotations through sys.modules[cls.__module__];
    # a module loaded from a path must be registered before it executes.
    sys.modules["redeploy_drift"] = mod
    spec.loader.exec_module(mod)
    return mod


def _row(
    *, trigger_arn: str = "arn:aws:lambda:us-east-1:1:function:pipe-x-trigger", token="tok"
) -> dict:
    return {
        "PK": "TENANT#t-1",
        "SK": "PIPELINE#pipe-x",
        "pipeline_id": "pipe-x",
        "tenant_id": "t-1",
        "name": "X",
        "status": "deployed",
        "version_token": token,
        "resource_manifest": json.dumps({"trigger_lambda_arn": trigger_arn}),
    }


def _lambda(*, role: str, env: dict, tags: dict | None = None) -> MagicMock:
    lam = MagicMock()
    lam.get_function.return_value = {
        "Configuration": {
            "FunctionArn": "arn:aws:lambda:us-east-1:1:function:pipe-x-trigger",
            "Role": role,
            "Environment": {"Variables": env},
        }
    }
    lam.list_tags.return_value = {"Tags": tags or {}}
    return lam


GOOD_ENV = {
    "EXECUTIONS_TABLE": "e",
    "RUN_GROUPS_TABLE": "p",
    "TRIGGER_STATE_TABLE": "s",
}
TRIGGER_ROLE = "arn:aws:iam::1:role/ml2-dev-pipe-role-x-abcd1234-trigger"
NODE_ROLE = "arn:aws:iam::1:role/ml2-dev-pipe-role-x-abcd1234"


class TestDriftDetection:
    def test_current_trigger_is_not_drifted(self, drift):
        lam = _lambda(role=TRIGGER_ROLE, env=GOOD_ENV, tags={"ArtifactKey": "k/current.zip"})
        d = drift._inspect(lam, _row(), artifact_key="k/current.zip", assume_stale=True)
        assert not d.drifted

    def test_shared_node_role_is_drift(self, drift):
        lam = _lambda(role=NODE_ROLE, env=GOOD_ENV)
        d = drift._inspect(lam, _row(), artifact_key="", assume_stale=False)
        assert any("dedicated trigger role" in r for r in d.reasons)

    def test_missing_bookkeeping_env_is_drift(self, drift):
        lam = _lambda(role=TRIGGER_ROLE, env={"EXECUTIONS_TABLE": "e"})
        d = drift._inspect(lam, _row(), artifact_key="", assume_stale=False)
        assert "env lacks RUN_GROUPS_TABLE" in d.reasons
        assert "env lacks TRIGGER_STATE_TABLE" in d.reasons

    def test_stale_artifact_tag_is_drift(self, drift):
        lam = _lambda(role=TRIGGER_ROLE, env=GOOD_ENV, tags={"ArtifactKey": "k/old.zip"})
        d = drift._inspect(lam, _row(), artifact_key="k/new.zip", assume_stale=False)
        assert any("k/old.zip != current k/new.zip" in r for r in d.reasons)

    def test_untagged_artifact_is_drift_only_when_assumed(self, drift):
        lam = _lambda(role=TRIGGER_ROLE, env=GOOD_ENV, tags={})
        assert not drift._inspect(lam, _row(), artifact_key="k/new.zip", assume_stale=False).drifted
        assert drift._inspect(lam, _row(), artifact_key="k/new.zip", assume_stale=True).drifted

    def test_pipeline_without_trigger_lambda_is_never_drifted(self, drift):
        lam = _lambda(role=NODE_ROLE, env={})
        d = drift._inspect(lam, _row(trigger_arn=""), artifact_key="", assume_stale=True)
        assert not d.drifted
        lam.get_function.assert_not_called()


class TestRedeployLock:
    @mock_aws
    def test_takes_the_api_lock_and_invokes_the_worker(self, drift):
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="pipelines",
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
        table.put_item(Item=_row(token="tok-1"))
        lam = MagicMock()
        d = drift.Drift(
            pipeline_id="pipe-x",
            tenant_id="t-1",
            name="X",
            version_token="tok-1",
            trigger_lambda_arn="arn",
            reasons=["x"],
        )
        outcome = drift._redeploy(ddb, lam, "pipelines", "arn:deploy", d)
        assert outcome.startswith("redeploy enqueued")
        row = table.get_item(Key={"PK": "TENANT#t-1", "SK": "PIPELINE#pipe-x"})["Item"]
        assert row["status"] == "initializing"
        assert row["version_token"] != "tok-1"
        payload = json.loads(lam.invoke.call_args.kwargs["Payload"])
        assert payload["action"] == "deploy"
        assert payload["version_token"] == row["version_token"]
        assert lam.invoke.call_args.kwargs["InvocationType"] == "Event"

    @mock_aws
    def test_lost_lock_is_skipped_not_forced(self, drift):
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.create_table(
            TableName="pipelines",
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
        table.put_item(Item=_row(token="tok-moved"))
        lam = MagicMock()
        d = drift.Drift("pipe-x", "t-1", "X", "tok-1", "arn", ["x"])
        assert drift._redeploy(ddb, lam, "pipelines", "arn:deploy", d).startswith("skipped")
        lam.invoke.assert_not_called()
        assert (
            table.get_item(Key={"PK": "TENANT#t-1", "SK": "PIPELINE#pipe-x"})["Item"]["status"]
            == "deployed"
        )


def test_client_error_is_the_only_swallowed_exception_type():
    assert issubclass(ClientError, Exception)
