"""Signed cursors: key loading from Secrets Manager and rotation overlap."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws


@pytest.fixture()
def real_keys(monkeypatch):
    """Undo the suite's fixed key and load from a moto secret instead."""
    import importlib

    import infra.cursors as cursors

    # The suite's autouse fixture replaced ``_keys``; a reload restores the real one.
    importlib.reload(cursors)
    with mock_aws():
        client = boto3.client("secretsmanager", region_name="us-east-1")
        arn = client.create_secret(Name="cursor", SecretString="key-one")["ARN"]
        monkeypatch.setenv("ENTITY_CURSOR_SECRET_ARN", arn)
        cursors._cache.clear()
        yield client, arn
        cursors._cache.clear()


B = {"r": "activity", "t": "t1"}


def test_a_cursor_survives_one_rotation_and_not_two(real_keys):
    from infra import cursors

    client, arn = real_keys
    first = cursors.encode_cursor(["a", 1], binding=B)
    client.put_secret_value(SecretId=arn, SecretString="key-two")
    cursors._cache.clear()
    assert cursors.decode_cursor(first, binding=B) == ["a", 1]  # signed with AWSPREVIOUS
    client.put_secret_value(SecretId=arn, SecretString="key-three")
    cursors._cache.clear()
    with pytest.raises(cursors.CursorError):
        cursors.decode_cursor(first, binding=B)


def test_missing_secret_configuration_fails_loudly(monkeypatch):
    import importlib

    import infra.cursors as module

    module = importlib.reload(module)
    monkeypatch.delenv("ENTITY_CURSOR_SECRET_ARN", raising=False)
    with pytest.raises(RuntimeError):
        module.encode_cursor(["a"], binding=B)
