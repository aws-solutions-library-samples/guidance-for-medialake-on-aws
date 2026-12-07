"""Cursor key rotation: a full rotation keeps old cursors valid for one more cycle."""

from __future__ import annotations

import importlib

import boto3
import pytest
from moto import mock_aws


@pytest.fixture()
def secret(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "test")
    with mock_aws():
        client = boto3.client("secretsmanager", region_name="us-east-1")
        arn = client.create_secret(Name="cursor", SecretString="key-one")["ARN"]
        yield client, arn


def _rotate(client, arn, token):
    """The create and finish steps (set/test are no-ops for this key).

    Called directly rather than through ``handler``: moto cannot register a rotation
    token without a value, which is the state the real service hands the function.
    """
    from workers.cursor_key_rotation import handler

    handler._create(client, arn, token)
    handler._create(client, arn, token)  # a retried step is a no-op
    handler._finish(client, arn, token)
    handler._finish(client, arn, token)


class _Ctx:
    function_name = "rotation"
    memory_limit_in_mb = 128
    invoked_function_arn = "arn:aws:lambda:us-east-1:000000000000:function:rotation"
    aws_request_id = "r"


def test_rotation_promotes_a_new_key_and_keeps_the_old_one_previous(secret):
    client, arn = secret
    token = "11111111-1111-1111-1111-111111111111"
    _rotate(client, arn, token)
    current = client.get_secret_value(SecretId=arn, VersionStage="AWSCURRENT")["SecretString"]
    previous = client.get_secret_value(SecretId=arn, VersionStage="AWSPREVIOUS")["SecretString"]
    assert previous == "key-one"
    assert current not in ("key-one", "placeholder") and len(current) == 64


def test_promoted_version_carries_only_awscurrent(secret):
    """finishSecret leaves exactly AWSCURRENT on the new version and AWSPREVIOUS on the old.

    Moving AWSCURRENT does not take AWSPENDING off the promoted version; left there, the
    next rotation finds a version that is both current and pending.
    """
    client, arn = secret
    token = "33333333-3333-3333-3333-333333333333"
    _rotate(client, arn, token)
    stages = client.describe_secret(SecretId=arn)["VersionIdsToStages"]
    assert stages[token] == ["AWSCURRENT"]
    assert [v for v, s in stages.items() if "AWSPENDING" in s] == []
    assert [s for v, s in stages.items() if v != token] == [["AWSPREVIOUS"]]


def test_finish_clears_a_pending_label_left_on_the_current_version(secret):
    """A retried finishSecret (version already current) still removes a stale AWSPENDING."""
    from workers.cursor_key_rotation import handler

    client, arn = secret
    token = "44444444-4444-4444-4444-444444444444"
    handler._create(client, arn, token)
    current = next(
        v
        for v, s in client.describe_secret(SecretId=arn)["VersionIdsToStages"].items()
        if "AWSCURRENT" in s
    )
    client.update_secret_version_stage(
        SecretId=arn, VersionStage="AWSCURRENT", MoveToVersionId=token, RemoveFromVersionId=current
    )
    handler._finish(client, arn, token)
    assert client.describe_secret(SecretId=arn)["VersionIdsToStages"][token] == ["AWSCURRENT"]


def test_cursors_survive_one_rotation(secret, monkeypatch):
    import infra.cursors as cursors

    cursors = importlib.reload(cursors)
    client, arn = secret
    monkeypatch.setenv("ENTITY_CURSOR_SECRET_ARN", arn)
    cursor = cursors.encode_cursor(["x"], binding={"r": "t"})
    token = "22222222-2222-2222-2222-222222222222"
    _rotate(client, arn, token)
    cursors._cache.clear()
    assert cursors.decode_cursor(cursor, binding={"r": "t"}) == ["x"]


def test_unknown_token_is_refused(secret):
    from workers.cursor_key_rotation import handler

    client, arn = secret
    with pytest.raises(ValueError):
        handler.handler(
            {"SecretId": arn, "ClientRequestToken": "nope", "Step": "createSecret"}, _Ctx()
        )
