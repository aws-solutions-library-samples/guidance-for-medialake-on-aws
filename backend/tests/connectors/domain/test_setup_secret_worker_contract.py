"""The two halves of "make a new setup key" meet (design A.10).

The worker's side (``shared_utilities.copy_worker.setup_secret``) and the API's side
(``connectors.domain.setup_secret`` and ``connectors.infra.worker_dispatch``) were built
apart, each against a fake of the other. This file runs the worker's real code against a
fake Secrets Manager and gives its real envelope to the API's real readers, so a change of
shape on either side fails here.

The third half, the endpoint that checks a delivery's key, reads the same secret document:
``webhooks.infra.aws_adapters`` takes ``value`` and ``previousValidUntil`` from the current
version. The worker's write is checked against that shape too.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from connectors.domain.setup_secret import parse_setup_secret
from connectors.infra.worker_dispatch import WorkerCallFailed, parse_envelope
from shared_utilities.copy_worker import setup_secret as worker_side
from shared_utilities.copy_worker.errors import WorkerError

ARN = "arn:aws:secretsmanager:us-east-1:123456789012:secret:ml-dev/t/connector/c/webhook-key-AbCdEf"
NOW = datetime(2026, 12, 19, 6, 0, 0, tzinfo=UTC)
OLD_KEY = "o" * 64
NEW_KEY = "n" * 64


class FakeSecretsManager:
    """One secret with a current document; records every write."""

    def __init__(self, document: dict) -> None:
        self.current = json.dumps(document)
        self.writes: list[str] = []

    def get_secret_value(self, *, SecretId: str, VersionStage: str) -> dict:  # noqa: N803
        assert SecretId == ARN
        assert VersionStage == "AWSCURRENT"
        return {"SecretString": self.current}

    def get_random_password(self, *, PasswordLength: int, ExcludePunctuation: bool) -> dict:  # noqa: N803
        assert PasswordLength == 64
        assert ExcludePunctuation is True
        return {"RandomPassword": NEW_KEY}

    def put_secret_value(self, *, SecretId: str, SecretString: str) -> dict:  # noqa: N803
        assert SecretId == ARN
        self.writes.append(SecretString)
        self.current = SecretString
        return {"VersionId": "v2"}


def _worker_envelope(client: FakeSecretsManager, *, arn: str = ARN, name: str = "eventKey") -> str:
    """What the worker's Lambda returns: the copy worker core's own envelope, as JSON."""
    try:
        result = worker_side.run(arn=arn, name=name, secrets=lambda: client, now=lambda: NOW)
    except WorkerError as refused:
        return json.dumps({"ok": False, "error": refused.as_error()})
    return json.dumps({"ok": True, "result": result})


def test_the_api_reads_the_key_the_worker_made():
    client = FakeSecretsManager({"value": OLD_KEY})

    answer = parse_envelope(_worker_envelope(client))
    secret = parse_setup_secret(answer, expected_name="eventKey")

    assert secret.value == NEW_KEY
    assert secret.as_wire() == {
        "name": "eventKey",
        "value": NEW_KEY,
        # 24 hours after the request, ISO 8601 UTC with a Z.
        "previousValidUntil": "2026-12-20T06:00:00Z",
    }


def test_the_worker_writes_the_document_the_endpoint_reads():
    from webhooks.infra.aws_adapters import _grace_document

    client = FakeSecretsManager({"value": OLD_KEY})

    parse_envelope(_worker_envelope(client))

    assert len(client.writes) == 1
    value, valid_until = _grace_document(client.writes[0])
    assert value == NEW_KEY
    assert valid_until == int(NOW.timestamp()) + 86_400


def test_a_key_made_under_a_minute_ago_reaches_the_api_as_409_busy():
    made_30_seconds_ago = int(NOW.timestamp()) - 30 + 86_400
    client = FakeSecretsManager({"value": OLD_KEY, "previousValidUntil": made_30_seconds_ago})

    with pytest.raises(WorkerCallFailed) as refused:
        parse_envelope(_worker_envelope(client))

    assert (refused.value.status, refused.value.code) == (409, "SETUP_SECRET_BUSY")
    assert client.writes == []


def test_a_worker_with_no_key_secret_reaches_the_api_as_409_not_supported():
    client = FakeSecretsManager({"value": OLD_KEY})

    with pytest.raises(WorkerCallFailed) as refused:
        parse_envelope(_worker_envelope(client, arn=""))

    assert (refused.value.status, refused.value.code) == (409, "SETUP_NOT_SUPPORTED")
    assert client.writes == []


def test_no_refusal_carries_a_key():
    busy = int(NOW.timestamp()) - 1 + 86_400
    client = FakeSecretsManager({"value": OLD_KEY, "previousValidUntil": busy})

    envelope = _worker_envelope(client)

    assert OLD_KEY not in envelope
    assert NEW_KEY not in envelope
